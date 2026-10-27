"""Sparse n-gram regex index (the approach behind Cursor's Instant Grep).

Every adjacent byte pair gets a deterministic weight. A *sparse gram* is a
substring whose two edge pair-weights are strictly greater than every weight
inside it, so every trigram qualifies and longer grams form around "peaks". At
index time all sparse grams of a blob (up to ``MAX_GRAM_LEN`` bytes) are
recorded. At query time only the maximal ("covering") grams of each required
literal are looked up. Whether a substring is a sparse gram depends only on
the bytes inside it, so any sparse gram of a query literal is also a gram of
every file that contains the literal: the lookup can only over-select, and a
real regex engine verifies the candidates.

Weights here are CRC32 of the pair (reproducing the published examples).
Cursor uses a pair-frequency table so grams end on rare pairs; switching to
one only changes ``pair_weight`` and requires bumping ``GRAM_VERSION``.

Bytes are ASCII case-folded before indexing so one index serves both
case-sensitive and case-insensitive queries; verification restores exactness.
"""

from __future__ import annotations

import hashlib
import re
import zlib
from functools import lru_cache
from typing import Iterator, Sequence

try:  # Python 3.11+
    from re import _constants as _sre_constants
    from re import _parser as _sre_parser
except ImportError:  # pragma: no cover - older interpreters
    import sre_constants as _sre_constants  # type: ignore[no-redef]
    import sre_parse as _sre_parser  # type: ignore[no-redef]


GRAM_VERSION = "3"
# Measured on this repo: capping grams at 8 bytes keeps the same query
# selectivity as 32 bytes with half as many distinct grams (149k vs 293k).
MAX_GRAM_LEN = 8
MIN_GRAM_LEN = 3
_MAX_SET = 32
_MAX_CLASS = 8

ANY = ("any",)
Query = tuple

_ASCII_FOLD = bytes.maketrans(
    bytes(range(ord("A"), ord("Z") + 1)), bytes(range(ord("a"), ord("z") + 1))
)


@lru_cache(maxsize=1)
def _pair_weight_table() -> tuple[int, ...]:
    return tuple(zlib.crc32(bytes((a, b))) for a in range(256) for b in range(256))


def crc32_weights(data: bytes) -> list[int]:
    table = _pair_weight_table()
    return [table[(data[k] << 8) | data[k + 1]] for k in range(len(data) - 1)]


def sparse_gram_spans(weights: Sequence[int], max_len: int = MAX_GRAM_LEN) -> Iterator[tuple[int, int]]:
    """Byte spans ``(start, end)`` of all sparse grams, via a monotonic stack.

    ``weights[k]`` is the weight of the pair at bytes ``k, k+1``. Runs in
    O(n) and yields fewer than two spans per byte in practice.
    """
    stack: list[int] = []  # pair positions with strictly decreasing weights
    for k, weight in enumerate(weights):
        while stack and weights[stack[-1]] < weight:
            j = stack.pop()
            if k - j + 2 <= max_len:
                yield (j, k + 2)
        if stack:
            j = stack[-1]
            if k - j + 2 <= max_len:
                yield (j, k + 2)
            if weights[j] == weight:
                stack.pop()  # an equal edge can't bound any longer gram
        stack.append(k)


def gram_spans(data: bytes) -> Iterator[tuple[int, int]]:
    if len(data) < MIN_GRAM_LEN:
        return iter(())
    return sparse_gram_spans(crc32_weights(data), MAX_GRAM_LEN)


_GRAM_HASH_BITS = 47  # non-negative and < 2**47, so SQLite stores each key in 6 bytes


def gram_hash(gram: bytes) -> int:
    """Hash used as the posting-list key. Collisions only widen results."""
    digest = int.from_bytes(hashlib.blake2b(gram, digest_size=6).digest(), "little")
    return digest & ((1 << _GRAM_HASH_BITS) - 1)


def index_grams(content: bytes) -> set[int]:
    folded = content.translate(_ASCII_FOLD)
    return {gram_hash(folded[a:b]) for a, b in gram_spans(folded)}


def covering_spans(query: bytes) -> list[tuple[int, int]]:
    """The maximal sparse grams of ``query``: few lookups that cover every byte."""
    spans = set(gram_spans(query))
    return sorted(
        span
        for span in spans
        if not any(
            other != span and other[0] <= span[0] and span[1] <= other[1] for other in spans
        )
    )


# --- query algebra -------------------------------------------------------


def AND(*parts: Query) -> Query:
    flat: list[Query] = []
    for part in parts:
        if part == ANY:
            continue
        if part[0] == "and":
            flat.extend(part[1])
        else:
            flat.append(part)
    unique = tuple(dict.fromkeys(flat))
    if not unique:
        return ANY
    return unique[0] if len(unique) == 1 else ("and", unique)


def OR(*parts: Query) -> Query:
    if not parts or ANY in parts:
        return ANY
    flat: list[Query] = []
    for part in parts:
        flat.extend(part[1] if part[0] == "or" else (part,))
    unique = tuple(dict.fromkeys(flat))
    return unique[0] if len(unique) == 1 else ("or", unique)


def grams_of(literal: bytes) -> Query:
    folded = literal.translate(_ASCII_FOLD)
    if len(folded) < MIN_GRAM_LEN:
        return ANY
    return AND(*(("gram", gram_hash(folded[a:b])) for a, b in covering_spans(folded)))


def set_grams(strings: set[bytes] | None) -> Query:
    if not strings:
        return ANY
    return OR(*(grams_of(s) for s in sorted(strings)))


# --- regex analysis (Russ Cox's trigram method, with sparse grams) -------


class _Info:
    __slots__ = ("emptyable", "exact", "prefix", "suffix", "match")

    def __init__(self, emptyable, exact, prefix, suffix, match=ANY):
        self.emptyable = emptyable
        self.exact = exact  # set[bytes] | None (None = unknown)
        self.prefix = prefix
        self.suffix = suffix
        self.match = match

    def query(self) -> Query:
        if self.exact is not None:
            return AND(self.match, set_grams(self.exact))
        return AND(self.match, set_grams(self.prefix), set_grams(self.suffix))


def _empty() -> _Info:
    return _Info(True, {b""}, {b""}, {b""})


def _unknown(emptyable: bool = True) -> _Info:
    return _Info(emptyable, None, {b""}, {b""})


def _literal_set(strings: set[bytes]) -> _Info:
    return _Info(False, set(strings), set(strings), set(strings))


def _cross(left: set[bytes], right: set[bytes]) -> set[bytes]:
    return {a + b for a in left for b in right}


def _trim(strings: set[bytes], *, keep_prefix: bool) -> set[bytes]:
    """Shorten a prefix/suffix set until it's small; shortening stays sound."""
    if len(strings) <= _MAX_SET:
        return strings
    length = max((len(s) for s in strings), default=0)
    while length > 0:
        trimmed = {s[:length] if keep_prefix else s[-length:] for s in strings}
        if len(trimmed) <= _MAX_SET:
            return trimmed
        length -= 1
    return {b""}


def _simplify(info: _Info) -> _Info:
    if info.exact is not None and len(info.exact) > _MAX_SET:
        info.match = AND(info.match, set_grams(info.exact))
        info.prefix, info.suffix, info.exact = set(info.exact), set(info.exact), None
    info.prefix = _trim(info.prefix, keep_prefix=True)
    info.suffix = _trim(info.suffix, keep_prefix=False)
    return info


def _concat(x: _Info, y: _Info) -> _Info:
    exact = _cross(x.exact, y.exact) if x.exact is not None and y.exact is not None else None
    if x.exact is not None:
        prefix = _cross(x.exact, y.prefix)
    else:
        prefix = set(x.prefix) | (set(y.prefix) if x.emptyable else set())
    if y.exact is not None:
        suffix = _cross(x.suffix, y.exact)
    else:
        suffix = set(y.suffix) | (set(x.suffix) if y.emptyable else set())
    match = AND(x.match, y.match)
    if exact is None:
        # Keep what each side knew before its exact set is forgotten.
        match = AND(match, x.query(), y.query())
    return _simplify(_Info(x.emptyable and y.emptyable, exact, prefix, suffix, match))


def _alternate(x: _Info, y: _Info) -> _Info:
    exact = (x.exact | y.exact) if x.exact is not None and y.exact is not None else None
    return _simplify(
        _Info(
            x.emptyable or y.emptyable,
            exact,
            x.prefix | y.prefix,
            x.suffix | y.suffix,
            ANY if exact is not None else OR(x.query(), y.query()),
        )
    )


@lru_cache(maxsize=1)
def _ascii_with_unicode_case_twins() -> frozenset[str]:
    """ASCII letters that re.IGNORECASE also matches against non-ASCII text (e.g. K/U+212A)."""
    twins: set[str] = set()
    for code in range(128, 0x20000):
        char = chr(code)
        for mapped in (char.lower(), char.upper()):
            if len(mapped) == 1 and ord(mapped) < 128 and mapped.isalpha():
                twins.add(mapped.lower())
    try:
        from re import _casefix

        for code, equivalents in _casefix._EXTRA_CASES.items():
            group = (code, *equivalents)
            if any(c < 128 for c in group) and any(c >= 128 for c in group):
                twins.update(chr(c).lower() for c in group if c < 128)
    except (ImportError, AttributeError):
        pass
    return frozenset(twins)


def _char_info(code: int, ignorecase: bool) -> _Info:
    char = chr(code)
    if ignorecase and (code >= 128 or char.lower() in _ascii_with_unicode_case_twins()):
        return _unknown(emptyable=False)
    return _literal_set({char.encode("utf-8")})


def _class_info(items, ignorecase: bool) -> _Info:
    members: set[int] = set()
    for op, value in items:
        if op == _sre_constants.LITERAL:
            members.add(value)
        elif op == _sre_constants.RANGE:
            low, high = value
            if high - low + 1 > _MAX_CLASS:
                return _unknown(emptyable=False)
            members.update(range(low, high + 1))
        else:  # NEGATE, CATEGORY, ...
            return _unknown(emptyable=False)
        if len(members) > _MAX_CLASS:
            return _unknown(emptyable=False)
    infos = [_char_info(code, ignorecase) for code in members]
    if not infos or any(info.exact is None for info in infos):
        return _unknown(emptyable=False)
    return _literal_set({s for info in infos for s in info.exact})


def _repeat(info: _Info, low: int, high: int) -> _Info:
    if low == 0:
        if high == 1:
            exact = (info.exact | {b""}) if info.exact is not None else None
            return _simplify(
                _Info(True, exact, info.prefix | {b""}, info.suffix | {b""}, ANY if exact is not None else ANY)
            )
        return _unknown(emptyable=True)
    if low == high and low <= 3 and info.exact is not None:
        result = info
        for _ in range(low - 1):
            result = _concat(result, info)
        return result
    # x{low,} with low >= 1 behaves like x+ for indexing purposes.
    return _simplify(_Info(info.emptyable, None, set(info.prefix), set(info.suffix), info.query()))


def _analyze(sequence, ignorecase: bool) -> _Info:
    result = _empty()
    for op, value in sequence:
        result = _concat(result, _analyze_node(op, value, ignorecase))
    return result


def _analyze_node(op, value, ignorecase: bool) -> _Info:
    c = _sre_constants
    if op == c.LITERAL:
        return _char_info(value, ignorecase)
    if op in (c.NOT_LITERAL, c.ANY):
        return _unknown(emptyable=False)
    if op == c.IN:
        return _class_info(value, ignorecase)
    if op == c.AT:
        return _empty()
    if op == c.SUBPATTERN:
        _group, add_flags, del_flags, pattern = value
        local_ignorecase = (ignorecase or bool(add_flags & c.SRE_FLAG_IGNORECASE)) and not (
            del_flags & c.SRE_FLAG_IGNORECASE
        )
        return _analyze(pattern, local_ignorecase)
    if op == getattr(c, "ATOMIC_GROUP", None):
        return _analyze(value, ignorecase)
    if op == c.BRANCH:
        _, branches = value
        infos = [_analyze(branch, ignorecase) for branch in branches]
        result = infos[0]
        for info in infos[1:]:
            result = _alternate(result, info)
        return result
    if op in (c.MAX_REPEAT, c.MIN_REPEAT) or op == getattr(c, "POSSESSIVE_REPEAT", None):
        low, high, pattern = value
        return _repeat(_analyze(pattern, ignorecase), low, high)
    # GROUPREF, GROUPREF_EXISTS, ASSERT, ASSERT_NOT, CATEGORY, unknown: be conservative.
    return _unknown(emptyable=True)


def plan_regex(pattern: str, flags: int = 0) -> Query:
    """A sound gram query for ``pattern``: every matching file satisfies it."""
    try:
        parsed = _sre_parser.parse(pattern, flags)
    except (re.error, OverflowError, RecursionError):
        return ANY
    ignorecase = bool(parsed.state.flags & _sre_constants.SRE_FLAG_IGNORECASE)
    try:
        return _analyze(parsed, ignorecase).query()
    except RecursionError:
        return ANY

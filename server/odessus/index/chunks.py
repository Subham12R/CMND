"""Syntactic chunking of blobs into content-addressed chunks.

Chunks cover every line of a text blob exactly once. Python is split along
definitions using the standard library parser; other languages are split on
blank-line blocks packed into bounded windows. A tree-sitter chunker can be
added later behind the same ``chunk_blob`` entry point by bumping
``CHUNKER_VERSION``, which changes every chunk id and so re-chunks cleanly.
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass
from pathlib import PurePosixPath


CHUNKER_VERSION = "2"
MAX_CHUNK_LINES = 60
# Spans shorter than this merge into the next span: one-line class headers and
# import blocks embed as generic noise that outranks real code.
MIN_CHUNK_LINES = 4
MAX_BLOB_BYTES = 1024 * 1024
_BINARY_SNIFF_BYTES = 8192

_LANGUAGES = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".swift": "swift",
    ".java": "java",
    ".kt": "kotlin",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".rb": "ruby",
    ".sh": "shell",
    ".md": "markdown",
    ".json": "json",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".sql": "sql",
}


@dataclass(frozen=True, slots=True)
class Chunk:
    chunk_id: str
    start_line: int  # 1-based, inclusive
    end_line: int  # 1-based, inclusive
    symbol: str | None
    kind: str  # function | class | method | module | window
    language: str
    chunker: str
    text: str


def language_for_path(path: str) -> str:
    return _LANGUAGES.get(PurePosixPath(path).suffix.lower(), "text")


def is_indexable(content: bytes) -> bool:
    return len(content) <= MAX_BLOB_BYTES and b"\0" not in content[:_BINARY_SNIFF_BYTES]


def chunk_blob(path: str, content: bytes) -> tuple[Chunk, ...]:
    if not is_indexable(content):
        return ()
    text = content.decode("utf-8", errors="replace")
    lines = text.splitlines(keepends=True)
    if not lines:
        return ()
    language = language_for_path(path)
    spans = _python_spans(text, len(lines)) if language == "python" else None
    if spans is None:
        spans = _window_spans(lines, 1, len(lines))
        chunker = f"window/{CHUNKER_VERSION}"
    else:
        chunker = f"py-ast/{CHUNKER_VERSION}"
    spans = _merge_small_spans(spans)
    return tuple(
        _make_chunk(lines, start, end, symbol, kind, language, chunker)
        for start, end, symbol, kind in spans
    )


def _make_chunk(
    lines: list[str],
    start: int,
    end: int,
    symbol: str | None,
    kind: str,
    language: str,
    chunker: str,
) -> Chunk:
    text = "".join(lines[start - 1 : end])
    chunk_id = hashlib.sha256(
        f"{chunker}\0{language}\0{text}".encode("utf-8", errors="surrogateescape")
    ).hexdigest()
    return Chunk(chunk_id, start, end, symbol, kind, language, chunker, text)


Span = tuple[int, int, "str | None", str]


def _definition_start(node: ast.stmt) -> int:
    decorators = getattr(node, "decorator_list", ())
    return min([node.lineno, *(decorator.lineno for decorator in decorators)])


def _python_spans(text: str, line_count: int) -> list[Span] | None:
    try:
        module = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    return _spans_for_body(module.body, 1, line_count, prefix="", in_class=False)


def _spans_for_body(
    body: list[ast.stmt],
    first_line: int,
    last_line: int,
    *,
    prefix: str,
    in_class: bool,
) -> list[Span]:
    """Partition lines first_line..last_line, starting a span at each definition."""
    definitions = [
        node
        for node in body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    starts = [_definition_start(node) for node in definitions]
    spans: list[Span] = []
    if not definitions or starts[0] > first_line:
        head_end = (starts[0] - 1) if definitions else last_line
        spans.extend(_window_spans_from_range(first_line, head_end, prefix or None))
    for index, node in enumerate(definitions):
        start = starts[index]
        end = (starts[index + 1] - 1) if index + 1 < len(definitions) else last_line
        name = f"{prefix}{node.name}"
        if isinstance(node, ast.ClassDef):
            kind = "class"
        else:
            kind = "method" if in_class else "function"
        if end - start + 1 <= MAX_CHUNK_LINES:
            spans.append((start, end, name, kind))
        elif isinstance(node, ast.ClassDef):
            spans.extend(_class_spans(node, start, end, name))
        else:
            spans.extend(
                (s, e, name, kind) for s, e, _, _ in _window_spans_from_range(start, end, name)
            )
    return spans


def _class_spans(node: ast.ClassDef, start: int, end: int, name: str) -> list[Span]:
    methods = [
        child
        for child in node.body
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    if not methods:
        return [(s, e, name, "class") for s, e, _, _ in _window_spans_from_range(start, end, name)]
    first_method = _definition_start(methods[0])
    spans: list[Span] = [
        (s, e, name, "class")
        for s, e, _, _ in _window_spans_from_range(start, first_method - 1, name)
    ]
    spans.extend(
        _spans_for_body(node.body, first_method, end, prefix=f"{name}.", in_class=True)
    )
    return spans


def _merge_small_spans(spans: list[Span]) -> list[Span]:
    """Fold spans under MIN_CHUNK_LINES into the following span when it fits."""
    merged: list[Span] = []
    pending: Span | None = None
    for span in spans:
        if pending is not None:
            start, _, small_symbol, small_kind = pending
            _, end, symbol, kind = span
            if end - start + 1 <= MAX_CHUNK_LINES:
                # A class header keeps its name when folded into its first member.
                if small_symbol and symbol and symbol.startswith(f"{small_symbol}."):
                    symbol, kind = small_symbol, small_kind
                span = (start, end, symbol, kind)
            else:
                merged.append(pending)
            pending = None
        if span[1] - span[0] + 1 < MIN_CHUNK_LINES and _is_foldable(span):
            pending = span
        else:
            merged.append(span)
    if pending is not None:
        if merged and pending[1] - merged[-1][0] + 1 <= MAX_CHUNK_LINES:
            start, _, symbol, kind = merged.pop()
            merged.append((start, pending[1], symbol, kind))
        else:
            merged.append(pending)
    return merged


def _is_foldable(span: Span) -> bool:
    """Preambles and class headers fold; real definitions stay addressable."""
    return span[3] in {"module", "class", "window"}


def _window_spans_from_range(first: int, last: int, symbol: str | None) -> list[Span]:
    if last < first:
        return []
    spans = []
    start = first
    while start <= last:
        end = min(start + MAX_CHUNK_LINES - 1, last)
        spans.append((start, end, symbol, "module" if symbol is None else "window"))
        start = end + 1
    return spans


def _window_spans(lines: list[str], first: int, last: int) -> list[Span]:
    """Pack blank-line-separated blocks into windows of at most MAX_CHUNK_LINES."""
    blocks: list[tuple[int, int]] = []
    block_start = first
    for number in range(first, last + 1):
        if not lines[number - 1].strip() and number > block_start:
            blocks.append((block_start, number))
            block_start = number + 1
    if block_start <= last:
        blocks.append((block_start, last))

    spans: list[Span] = []
    window_start: int | None = None
    window_end = 0
    for block_first, block_last in blocks:
        if window_start is None:
            window_start = block_first
        if block_last - window_start + 1 > MAX_CHUNK_LINES and window_end >= window_start:
            spans.append((window_start, window_end, None, "window"))
            window_start = block_first
        while block_last - window_start + 1 > MAX_CHUNK_LINES:
            spans.append((window_start, window_start + MAX_CHUNK_LINES - 1, None, "window"))
            window_start += MAX_CHUNK_LINES
        window_end = block_last
    if window_start is not None and window_end >= window_start:
        spans.append((window_start, window_end, None, "window"))
    return spans

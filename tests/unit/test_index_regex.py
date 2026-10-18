import random
import re
import tempfile
import unittest
from pathlib import Path

from odessus.index.merkle import build_view_from_worktree
from odessus.index.regex_index import (
    ANY,
    MAX_GRAM_LEN,
    covering_spans,
    crc32_weights,
    plan_regex,
    sparse_gram_spans,
)
from odessus.index.service import WorktreeIndexer
from odessus.index.store import IndexStore, worktree_reader

from test_index_merkle import make_repo, write


def brute_force_spans(weights, max_len):
    """O(n^2) oracle: pair positions j < k whose edge weights beat every interior weight."""
    spans = set()
    n = len(weights)
    for j in range(n):
        for k in range(j + 1, n):
            if k - j + 2 > max_len:
                break
            interior = weights[j + 1 : k]
            if all(weights[j] > w and weights[k] > w for w in interior):
                spans.add((j, k + 2))
    return spans


class SparseGramTests(unittest.TestCase):
    def test_stack_enumeration_matches_brute_force_including_ties(self):
        rng = random.Random(7)
        for trial in range(400):
            weights = [rng.randint(0, 4) for _ in range(rng.randint(1, 40))]
            max_len = rng.choice([3, 5, 8, 32])
            with self.subTest(trial=trial):
                self.assertEqual(
                    set(sparse_gram_spans(weights, max_len)),
                    brute_force_spans(weights, max_len),
                )

    def test_every_trigram_is_a_sparse_gram(self):
        text = b"function handleRequest(req) { return req.body; }"
        spans = set(sparse_gram_spans(crc32_weights(text), MAX_GRAM_LEN))
        for start in range(len(text) - 2):
            self.assertIn((start, start + 3), spans)

    def test_reproduces_cursors_published_example(self):
        # The fast-regex-search post's widget shows 17 sparse grams for this string
        # under CRC32 pair weights.
        text = b"MAX_FILE_SIZE"
        self.assertEqual(len(set(sparse_gram_spans(crc32_weights(text), 100))), 17)

    def test_grams_per_byte_stay_bounded(self):
        rng = random.Random(3)
        text = bytes(rng.choice(b"abcdefghijklmnop_(){};= \n") for _ in range(5000))
        count = sum(1 for _ in sparse_gram_spans(crc32_weights(text), MAX_GRAM_LEN))
        self.assertLess(count, 2 * len(text))

    def test_covering_grams_of_a_substring_are_indexed_grams_of_any_document(self):
        rng = random.Random(11)
        alphabet = b"abcdeXYZ_01 "
        for trial in range(300):
            doc = bytes(rng.choice(alphabet) for _ in range(rng.randint(10, 120)))
            start = rng.randrange(0, len(doc) - 3)
            query = doc[start : start + rng.randint(3, min(30, len(doc) - start))]
            doc_grams = {
                doc[a:b] for a, b in sparse_gram_spans(crc32_weights(doc), MAX_GRAM_LEN)
            }
            cover = covering_spans(query)
            with self.subTest(trial=trial):
                self.assertTrue({query[a:b] for a, b in cover} <= doc_grams)
                covered = set()
                for a, b in cover:
                    covered.update(range(a, b))
                self.assertEqual(covered, set(range(len(query))))


class PlannerTests(unittest.TestCase):
    def test_literal_becomes_and_of_grams(self):
        plan = plan_regex("handleRequest")
        self.assertEqual(plan[0], "and")

    def test_alternation_becomes_or(self):
        plan = plan_regex("handleRequest|parseResponse")
        self.assertEqual(plan[0], "or")

    def test_unselective_patterns_scan_everything(self):
        for pattern in (".*", "a|b", "[a-z]+", "\\w+\\s", "(?i)x"):
            with self.subTest(pattern=pattern):
                self.assertEqual(plan_regex(pattern), ANY)

    def test_unparseable_pattern_falls_back_to_full_scan(self):
        self.assertEqual(plan_regex("(unclosed"), ANY)
        # Backreferences are planned conservatively rather than rejected.
        self.assertEqual(plan_regex("(?P<x>ab)(?P=x)"), ANY)

    def test_required_literal_around_wildcards_is_kept(self):
        plan = plan_regex("def\\s+charge_card\\(")
        self.assertNotEqual(plan, ANY)


ORACLE_PATTERNS = [
    "charge_card",
    "def\\s+\\w+\\(",
    "return (gateway|verify)\\.",
    "Gateway",
    "(?i)gateway",
    "upper\\(\\)",
    "^import",
    "amount\\)$",
    "[Cc]harge",
    "x{2,}",
    "ret.rn",
    "refund_card|login_user",
    "nothing_matches_this_string",
    "#",
    "s\\.upper",
    "(charge|refund)_card\\(amount\\)",
]


class RegexSearchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.repo = make_repo(root)
        write(self.repo, "src/payments.py", "def charge_card(amount):\n    return gateway.charge(amount)\n")
        write(self.repo, "src/auth.py", "def login_user(password):\n    return verify(password)\n")
        write(self.repo, "src/Gateway.md", "# Gateway\nxx marks the spot\n")
        self.store = IndexStore(root / "index.sqlite")
        self.addCleanup(self.store.close)
        self.view = build_view_from_worktree(self.repo)
        self.reader = worktree_reader(self.repo)
        self.store.sync_view(self.view, self.reader)

    def brute_force(self, pattern):
        compiled = re.compile(pattern, re.MULTILINE)
        hits = []
        for path in sorted(self.view.leaves):
            text = (self.repo / path).read_text(encoding="utf-8")
            for number, line in enumerate(text.splitlines(), start=1):
                if compiled.search(line):
                    hits.append((path, number))
        return hits

    def test_results_equal_a_full_scan_for_every_pattern(self):
        for pattern in ORACLE_PATTERNS:
            with self.subTest(pattern=pattern):
                hits = self.store.search_regex(self.view.root, pattern)
                self.assertEqual([(hit.path, hit.line) for hit in hits], self.brute_force(pattern))

    def test_selective_patterns_prune_candidates(self):
        result = self.store.regex_candidates(self.view.root, "charge_card")
        self.assertIsNotNone(result)
        self.assertLess(len(result), len(self.view.leaves))
        self.assertIn("src/payments.py", result)

    def test_random_literals_from_the_repo_are_always_found(self):
        rng = random.Random(5)
        files = {path: (self.repo / path).read_text(encoding="utf-8") for path in self.view.leaves}
        for trial in range(60):
            path = rng.choice(sorted(files))
            line = rng.choice([l for l in files[path].splitlines() if len(l) >= 4] or ["####"])
            start = rng.randrange(0, max(1, len(line) - 3))
            needle = line[start : start + rng.randint(3, 12)]
            with self.subTest(trial=trial, needle=needle):
                hits = self.store.search_regex(self.view.root, re.escape(needle))
                self.assertIn(path, {hit.path for hit in hits})

    def test_edits_are_visible_after_refresh_and_views_stay_isolated(self):
        indexer = WorktreeIndexer(self.store, self.repo)
        first = indexer.refresh()
        indexer.pin(first.root)
        write(self.repo, "src/payments.py", "def charge_card(amount):\n    return stripe_v2.charge(amount)\n")
        second = indexer.refresh()

        def paths(root, pattern):
            return {hit.path for hit in self.store.search_regex(root, pattern)}

        self.assertEqual(paths(second.root, "stripe_v2"), {"src/payments.py"})
        # Verification reads each view's own blob text, never the current disk,
        # so the older view can't see the edit and still sees the old line.
        self.assertEqual(paths(first.root, "stripe_v2"), set())
        self.assertEqual(paths(first.root, "gateway\\.charge"), {"src/payments.py"})


if __name__ == "__main__":
    unittest.main()

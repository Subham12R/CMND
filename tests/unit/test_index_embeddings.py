import hashlib
import json
import math
import re
import tempfile
import unittest
from pathlib import Path

from odessus.index.embeddings import (
    EMBEDDINGGEMMA_2,
    EmbeddingUnavailable,
    OpenAICompatibleEmbeddings,
    truncate_and_normalize,
)
from odessus.index.merkle import build_view_from_worktree
from odessus.index.service import WorktreeIndexer
from odessus.index.store import IndexStore, worktree_reader

from test_index_merkle import make_repo, write


class HashingBackend:
    """Deterministic stand-in for EmbeddingGemma 2: bag of identifier tokens."""

    dimensions = 64

    def __init__(self):
        self.calls: list[list[str]] = []

    def embed(self, texts):
        self.calls.append(list(texts))
        vectors = []
        for text in texts:
            body = text.split("|", 1)[1] if "|" in text else text
            vector = [0.0] * self.dimensions
            for token in re.findall(r"[a-z]+", body.lower()):
                if token in {"query", "text", "title", "none", "def", "return"}:
                    continue
                bucket = int(hashlib.sha256(token.encode()).hexdigest(), 16) % self.dimensions
                vector[bucket] += 1.0
            vectors.append(vector)
        return vectors


class PromptAndVectorTests(unittest.TestCase):
    def test_embeddinggemma_2_prompts_follow_the_model_card(self):
        self.assertEqual(
            EMBEDDINGGEMMA_2.query_text("where is the cli parser"),
            "task: code retrieval | query: where is the cli parser",
        )
        # Documents use `title: none` so a chunk's vector depends only on its
        # content and can be cached by chunk id across paths and worktrees.
        self.assertEqual(
            EMBEDDINGGEMMA_2.document_text("def f():\n    pass\n"),
            "title: none | text: def f():\n    pass\n",
        )
        self.assertEqual(EMBEDDINGGEMMA_2.supported_dimensions, (128, 256, 512, 768))

    def test_truncation_renormalizes(self):
        vector = truncate_and_normalize([3.0, 4.0, 12.0], 2)
        self.assertEqual(len(vector), 2)
        self.assertAlmostEqual(math.hypot(*vector), 1.0)
        self.assertAlmostEqual(vector[0], 0.6)

    def test_truncation_rejects_bad_vectors(self):
        with self.assertRaises(ValueError):
            truncate_and_normalize([0.0, 0.0], 2)
        with self.assertRaises(ValueError):
            truncate_and_normalize([float("nan"), 1.0], 2)
        with self.assertRaises(ValueError):
            truncate_and_normalize([1.0], 2)


class OpenAICompatibleEmbeddingsTests(unittest.TestCase):
    def test_only_local_endpoints_are_allowed(self):
        with self.assertRaises(ValueError):
            OpenAICompatibleEmbeddings(base_url="https://api.example.com/v1", model="m")

    def test_request_shape_and_response_parsing(self):
        captured = {}

        def fake_request(url, payload, timeout):
            captured.update(url=url, payload=payload)
            return {"data": [{"index": 1, "embedding": [0.0, 1.0]}, {"index": 0, "embedding": [1.0, 0.0]}]}

        backend = OpenAICompatibleEmbeddings(
            base_url="http://127.0.0.1:1234/v1",
            model="text-embedding-embeddinggemma-2",
            request_json=fake_request,
        )
        vectors = backend.embed(["a", "b"])

        self.assertEqual(captured["url"], "http://127.0.0.1:1234/v1/embeddings")
        self.assertEqual(captured["payload"], {"model": "text-embedding-embeddinggemma-2", "input": ["a", "b"]})
        self.assertEqual(vectors, [[1.0, 0.0], [0.0, 1.0]])

    def test_malformed_responses_are_unavailable_not_crashes(self):
        for response in ({}, {"data": [{"index": 0}]}, {"data": [{"index": 0, "embedding": ["x"]}]}):
            with self.subTest(response=json.dumps(response)):
                backend = OpenAICompatibleEmbeddings(
                    base_url="http://localhost:1234/v1",
                    model="m",
                    request_json=lambda url, payload, timeout, r=response: r,
                )
                with self.assertRaises(EmbeddingUnavailable):
                    backend.embed(["a"])


class SemanticSearchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.repo = make_repo(root)
        write(self.repo, "src/payments.py", "def charge_card(amount):\n    return gateway.charge(amount)\n")
        write(self.repo, "src/auth.py", "def login_user(password):\n    return verify(password)\n")
        self.store = IndexStore(root / "index.sqlite")
        self.addCleanup(self.store.close)
        self.backend = HashingBackend()
        self.model = EMBEDDINGGEMMA_2.at(64, backend_name="fake")
        self.view = build_view_from_worktree(self.repo)
        self.store.sync_view(self.view, worktree_reader(self.repo))

    def test_embed_pending_then_semantic_search_ranks_the_relevant_chunk_first(self):
        embedded = self.store.embed_pending(self.model, self.backend)
        hits = self.store.search_semantic(self.view.root, "charge card gateway", self.model, self.backend, k=3)

        self.assertGreater(embedded, 0)
        self.assertEqual(hits[0].path, "src/payments.py")
        self.assertEqual((hits[0].start_line, hits[0].end_line), (1, 2))
        self.assertEqual(hits[0].symbol, "charge_card")
        self.assertGreaterEqual(hits[0].score, hits[-1].score)

    def test_embeddings_are_cached_by_chunk_and_never_recomputed(self):
        self.store.embed_pending(self.model, self.backend)
        calls_after_first = len(self.backend.calls)

        self.assertEqual(self.store.embed_pending(self.model, self.backend), 0)
        self.assertEqual(len(self.backend.calls), calls_after_first)

    def test_documents_are_sent_with_the_document_prompt(self):
        self.store.embed_pending(self.model, self.backend)
        sent = [text for call in self.backend.calls for text in call]
        self.assertTrue(all(text.startswith("title: none | text: ") for text in sent))

    def test_semantic_search_is_scoped_to_the_view(self):
        self.store.embed_pending(self.model, self.backend)
        write(self.repo, "src/refunds.py", "def refund_card(amount):\n    return gateway.refund(amount)\n")
        newer = build_view_from_worktree(self.repo)
        self.store.sync_view(newer, worktree_reader(self.repo))
        self.store.embed_pending(self.model, self.backend)

        old_paths = {hit.path for hit in self.store.search_semantic(self.view.root, "refund card", self.model, self.backend, k=10)}
        new_paths = {hit.path for hit in self.store.search_semantic(newer.root, "refund card", self.model, self.backend, k=10)}

        self.assertNotIn("src/refunds.py", old_paths)
        self.assertIn("src/refunds.py", new_paths)

    def test_readiness_reports_semantic_coverage(self):
        indexer = WorktreeIndexer(self.store, self.repo, embedding_model=self.model)
        indexer.refresh()
        self.assertEqual(indexer.readiness().label, "lexical-only")

        self.store.embed_pending(self.model, self.backend)
        readiness = indexer.readiness()
        self.assertEqual(readiness.semantic_fraction, 1.0)
        self.assertEqual(readiness.label, "ready")

    def test_python_fallback_matches_sqlite_vec_ranking(self):
        self.store.embed_pending(self.model, self.backend)
        query = "login user password"
        with_extension = self.store.search_semantic(self.view.root, query, self.model, self.backend, k=5)
        self.store.vector_extension = False
        fallback = self.store.search_semantic(self.view.root, query, self.model, self.backend, k=5)

        self.assertEqual([hit.path for hit in fallback], [hit.path for hit in with_extension])
        for left, right in zip(fallback, with_extension):
            self.assertAlmostEqual(left.score, right.score, places=5)

    def test_dimension_mismatch_is_rejected(self):
        wrong = EMBEDDINGGEMMA_2.at(128, backend_name="fake")
        with self.assertRaises(ValueError):
            self.store.embed_pending(wrong, self.backend)


if __name__ == "__main__":
    unittest.main()

import unittest

from odessus.index.chunks import (
    CHUNKER_VERSION,
    MAX_CHUNK_LINES,
    MIN_CHUNK_LINES,
    chunk_blob,
    language_for_path,
)


PYTHON = '''\
import os


def first(a):
    return a + 1


class Greeter:
    """Says hello."""

    def hello(self, name):
        return f"hi {name}"

    def bye(self):
        return "bye"


@decorator
def decorated():
    return 3
'''


class ChunkerTests(unittest.TestCase):
    def test_python_chunks_follow_definitions(self):
        chunks = chunk_blob("pkg/mod.py", PYTHON.encode())

        symbols = [(chunk.symbol, chunk.kind) for chunk in chunks]
        self.assertIn(("first", "function"), symbols)
        self.assertIn(("Greeter", "class"), symbols)
        self.assertIn(("decorated", "function"), symbols)

        decorated = next(chunk for chunk in chunks if chunk.symbol == "decorated")
        self.assertTrue(decorated.text.startswith("@decorator"))
        self.assertEqual(decorated.start_line, 18)
        self.assertEqual(decorated.end_line, 20)

    def test_chunks_cover_every_line_exactly_once(self):
        chunks = chunk_blob("pkg/mod.py", PYTHON.encode())
        covered = [
            line for chunk in chunks for line in range(chunk.start_line, chunk.end_line + 1)
        ]
        self.assertEqual(covered, list(range(1, PYTHON.count("\n") + 1)))

    def test_large_class_is_split_at_method_boundaries(self):
        methods = "".join(
            f"    def m{i}(self):\n" + "        x = 1\n" * 20 + "        return x\n\n"
            for i in range(12)
        )
        source = "class Big:\n" + methods
        chunks = chunk_blob("big.py", source.encode())

        self.assertTrue(all(chunk.end_line - chunk.start_line + 1 <= MAX_CHUNK_LINES for chunk in chunks))
        symbols = [chunk.symbol for chunk in chunks]
        # The one-line class header folds into its first method under the class name.
        self.assertEqual(symbols[0], "Big")
        self.assertIn("def m0", chunks[0].text)
        self.assertIn("Big.m11", symbols)

    def test_chunk_ids_are_content_addressed(self):
        first = chunk_blob("a.py", PYTHON.encode())
        moved = chunk_blob("elsewhere/b.py", PYTHON.encode())
        edited = chunk_blob("a.py", PYTHON.replace("return a + 1", "return a + 2").encode())

        self.assertEqual([c.chunk_id for c in first], [c.chunk_id for c in moved])
        changed = {c.chunk_id for c in first} ^ {c.chunk_id for c in edited}
        # Only the edited function's chunk differs.
        self.assertEqual(len(changed), 2)
        self.assertTrue(all(CHUNKER_VERSION in c.chunker for c in first))

    def test_tiny_spans_merge_into_their_neighbour(self):
        chunks = chunk_blob("pkg/mod.py", PYTHON.encode())

        preambles = [chunk for chunk in chunks if chunk.kind in {"module", "window"}]
        self.assertTrue(all(chunk.end_line - chunk.start_line + 1 >= MIN_CHUNK_LINES for chunk in preambles))
        # The 3-line import preamble folds into `first`; small definitions stay their own chunk.
        self.assertEqual(chunks[0].start_line, 1)
        self.assertEqual(chunks[0].symbol, "first")
        decorated = next(chunk for chunk in chunks if chunk.symbol == "decorated")
        self.assertEqual(decorated.end_line - decorated.start_line + 1, 3)

    def test_syntax_error_falls_back_to_line_windows(self):
        chunks = chunk_blob("broken.py", b"def oops(:\n    pass\n")
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].kind, "window")

    def test_other_languages_split_on_blank_line_blocks(self):
        source = "".join(
            f"function f{i}() {{\n  return 1;\n}}\n\n" for i in range(40)
        )
        chunks = chunk_blob("app.js", source.encode())

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(chunk.kind == "window" for chunk in chunks))
        self.assertTrue(all(chunk.end_line - chunk.start_line + 1 <= MAX_CHUNK_LINES for chunk in chunks))

    def test_binary_and_oversized_blobs_produce_no_chunks(self):
        self.assertEqual(chunk_blob("image.png", b"\x89PNG\r\n\x1a\n\x00\x00"), ())
        self.assertEqual(chunk_blob("huge.txt", b"a\n" * 600_000), ())

    def test_language_detection(self):
        self.assertEqual(language_for_path("x/y.py"), "python")
        self.assertEqual(language_for_path("x/y.swift"), "swift")
        self.assertEqual(language_for_path("Makefile"), "text")


if __name__ == "__main__":
    unittest.main()

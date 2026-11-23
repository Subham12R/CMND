import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from odessus.cli import EXIT_FAILED, EXIT_OK, main
from odessus.merkle import ErrorRecord, MerkleTree, TreeDiff
from odessus.session_memory import (
    ErrorProvenance,
    SessionMemory,
    StageRecord,
    load_tree_snapshot,
    save_tree_snapshot,
)


def run_cli(args):
    out = StringIO()
    err = StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(args)
    return code, out.getvalue(), err.getvalue()


class SessionMemoryTests(unittest.TestCase):
    def test_save_and_load_session_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            mem = SessionMemory(
                session_id="test-session-123",
                objective="Add auth module",
                merkle_root="abc1234",
                active_stage={"index": 1, "profile_name": "claude", "status": "running"},
                stage_history=[
                    StageRecord(
                        index=0,
                        profile_name="plan",
                        status="completed",
                        exit_code=0,
                        root_before="r0",
                        root_after="r1",
                        modified_paths=("auth.py",),
                    )
                ],
                cumulative_diff={"added": [], "modified": ["auth.py"], "removed": []},
                error_provenance=ErrorProvenance(
                    has_error=True,
                    failed_stage=0,
                    culprit_paths=("auth.py",),
                    culprit_chunk_hashes=("h1",),
                    error_excerpt="SyntaxError",
                    exit_code=1,
                ),
            )
            saved_path = mem.save(ws)
            self.assertTrue(saved_path.exists())
            self.assertEqual(saved_path, ws / ".odessus" / "session_memory.json")
            loaded = SessionMemory.load(ws)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.session_id, "test-session-123")
            self.assertEqual(loaded.merkle_root, "abc1234")
            self.assertTrue(loaded.error_provenance.has_error)
            self.assertEqual(loaded.error_provenance.failed_stage, 0)
            self.assertEqual(loaded.error_provenance.culprit_paths, ("auth.py",))
            self.assertEqual(loaded.error_provenance.culprit_chunk_hashes, ("h1",))
            self.assertEqual(len(loaded.stage_history), 1)
            self.assertEqual(loaded.stage_history[0].profile_name, "plan")

    def test_load_nonexistent_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            self.assertIsNone(SessionMemory.load(ws))

    def test_stage_record_serialization(self):
        rec = StageRecord(
            index=2,
            profile_name="codex",
            status="completed",
            exit_code=0,
            root_before="r_before",
            root_after="r_after",
            modified_paths=("a.py", "b.py"),
        )
        data = rec.to_dict()
        self.assertEqual(data["index"], 2)
        self.assertEqual(data["modified_paths"], ["a.py", "b.py"])
        reconstructed = StageRecord.from_dict(data)
        self.assertEqual(reconstructed.index, 2)
        self.assertEqual(reconstructed.modified_paths, ("a.py", "b.py"))

    def test_error_provenance_from_error_record(self):
        err_rec = ErrorRecord(
            failed_stage=1,
            culprit_paths=("lib/core.py",),
            culprit_chunks=("hash123",),
            error_excerpt="TypeError: bad operand",
            exit_code=2,
        )
        prov = ErrorProvenance.from_error_record(err_rec)
        self.assertTrue(prov.has_error)
        self.assertEqual(prov.failed_stage, 1)
        self.assertEqual(prov.culprit_paths, ("lib/core.py",))
        self.assertEqual(prov.culprit_chunk_hashes, ("hash123",))
        self.assertEqual(prov.error_excerpt, "TypeError: bad operand")
        self.assertEqual(prov.exit_code, 2)

    def test_session_memory_mutation_helpers(self):
        mem = SessionMemory(session_id="sess-456")
        self.assertFalse(mem.error_provenance.has_error)

        # Record error
        err_rec = ErrorRecord(
            failed_stage=3,
            culprit_paths=("bad.py",),
            culprit_chunks=("c1",),
            error_excerpt="AssertionError",
            exit_code=1,
        )
        mem.record_error(err_rec)
        self.assertTrue(mem.error_provenance.has_error)
        self.assertEqual(mem.error_provenance.failed_stage, 3)

        # Clear error
        mem.clear_error()
        self.assertFalse(mem.error_provenance.has_error)

    def test_odessus_directory_excluded_from_merkle_trees(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "app.py").write_text("print('hello')\n")
            tree1 = MerkleTree.build(ws)

            # Create session memory inside .odessus/
            mem = SessionMemory(session_id="sess-789", merkle_root=tree1.root_hash)
            mem.save(ws)

            # Verify .odessus exists on disk
            self.assertTrue((ws / ".odessus" / "session_memory.json").exists())

            # Re-index workspace and verify tree root is unchanged
            tree2 = MerkleTree.build(ws)
            self.assertEqual(tree1.root_hash, tree2.root_hash)
            diff = tree1.diff(tree2)
            self.assertTrue(diff.empty)

    def test_tree_snapshot_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "main.py").write_text("print('version 1')\n")
            initial_tree = MerkleTree.build(ws)

            save_tree_snapshot(ws, initial_tree)

            loaded_tree = load_tree_snapshot(ws, initial_tree.root_hash)
            self.assertIsNotNone(loaded_tree)
            self.assertEqual(loaded_tree.root_hash, initial_tree.root_hash)

            # Now modify workspace
            (ws / "main.py").write_text("print('version 2 with bug')\n")
            (ws / "added.py").write_text("temp = True\n")

            # Rollback via loaded tree
            loaded_tree.rollback(ws)
            self.assertEqual((ws / "main.py").read_text(), "print('version 1')\n")
            self.assertFalse((ws / "added.py").exists())


class CliTreeTests(unittest.TestCase):
    def test_cli_trace_error_when_error_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            mem = SessionMemory(
                session_id="trace-session-1",
                merkle_root="root-1",
                stage_history=[
                    StageRecord(
                        index=0,
                        profile_name="claude",
                        status="failed",
                        exit_code=1,
                        root_before="r0",
                        root_after="r1",
                        modified_paths=("src/auth.py",),
                    )
                ],
                error_provenance=ErrorProvenance(
                    has_error=True,
                    failed_stage=0,
                    culprit_paths=("src/auth.py",),
                    culprit_chunk_hashes=("chunk_a1",),
                    error_excerpt="SyntaxError: invalid syntax",
                    exit_code=1,
                ),
            )
            mem.save(ws)

            # Run in text mode
            code, out, _ = run_cli(["tree", "trace-error", "--workspace", str(ws)])
            self.assertEqual(code, EXIT_OK)
            self.assertIn("trace-session-1", out)
            self.assertIn("src/auth.py", out)
            self.assertIn("SyntaxError", out)
            self.assertIn("claude", out)

            # Run in json mode
            code, out_json, _ = run_cli(["tree", "trace-error", "--workspace", str(ws), "--json"])
            self.assertEqual(code, EXIT_OK)
            data = json.loads(out_json)
            self.assertTrue(data["has_error"])
            self.assertEqual(data["failed_stage"], 0)
            self.assertEqual(data["harness"], "claude")
            self.assertIn("src/auth.py", data["culprit_paths"])

    def test_cli_trace_error_when_no_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            mem = SessionMemory(session_id="clean-session")
            mem.save(ws)

            code, out, _ = run_cli(["tree", "trace-error", "--workspace", str(ws)])
            self.assertEqual(code, EXIT_OK)
            self.assertIn("No error provenance recorded", out)

            code, out_json, _ = run_cli(["tree", "trace-error", "--workspace", str(ws), "--json"])
            self.assertEqual(code, EXIT_OK)
            data = json.loads(out_json)
            self.assertFalse(data["has_error"])

    def test_cli_trace_error_missing_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            code, out, err = run_cli(["tree", "trace-error", "--workspace", str(ws)])
            self.assertEqual(code, EXIT_FAILED)

            code, out_json, _ = run_cli(["tree", "trace-error", "--workspace", str(ws), "--json"])
            self.assertEqual(code, EXIT_FAILED)
            data = json.loads(out_json)
            self.assertIn("error", data)

    def test_cli_rollback_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "file.py").write_text("v1\n")
            initial_tree = MerkleTree.build(ws)
            save_tree_snapshot(ws, initial_tree)

            mem = SessionMemory(
                session_id="rollback-session",
                merkle_root=initial_tree.root_hash,
            )
            mem.save(ws)

            # Modify file and add new file
            (ws / "file.py").write_text("v2\n")
            (ws / "new_file.py").write_text("extra\n")

            # Run CLI rollback
            code, out, _ = run_cli(
                ["tree", "rollback", initial_tree.root_hash, "--workspace", str(ws)]
            )
            self.assertEqual(code, EXIT_OK)
            self.assertIn("Rolled back workspace", out)
            self.assertEqual((ws / "file.py").read_text(), "v1\n")
            self.assertFalse((ws / "new_file.py").exists())

    def test_cli_rollback_scoped_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "a.py").write_text("a1\n")
            (ws / "b.py").write_text("b1\n")
            tree1 = MerkleTree.build(ws)
            save_tree_snapshot(ws, tree1)

            # Modify both files
            (ws / "a.py").write_text("a2\n")
            (ws / "b.py").write_text("b2\n")

            # Rollback only a.py
            code, out, _ = run_cli(
                ["tree", "rollback", tree1.root_hash, "a.py", "--workspace", str(ws)]
            )
            self.assertEqual(code, EXIT_OK)
            self.assertEqual((ws / "a.py").read_text(), "a1\n")
            self.assertEqual((ws / "b.py").read_text(), "b2\n")

    def test_cli_rollback_missing_tree_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            code, _, err = run_cli(
                ["tree", "rollback", "nonexistent-root", "--workspace", str(ws)]
            )
            self.assertEqual(code, EXIT_FAILED)

    def test_load_tree_snapshot_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            self.assertIsNone(load_tree_snapshot(ws, "../../etc/passwd"))
            self.assertIsNone(load_tree_snapshot(ws, "../secret"))

    def test_scoped_cli_rollback_updates_merkle_root_to_actual_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "a.py").write_text("a1\n")
            (ws / "b.py").write_text("b1\n")
            tree1 = MerkleTree.build(ws)
            save_tree_snapshot(ws, tree1)

            (ws / "a.py").write_text("a2\n")
            (ws / "b.py").write_text("b2\n")
            tree2 = MerkleTree.build(ws)
            mem = SessionMemory(
                session_id="scoped-sess",
                merkle_root=tree2.root_hash,
                error_provenance=ErrorProvenance(
                    has_error=True,
                    failed_stage=0,
                    culprit_paths=("a.py",),
                    error_excerpt="error in a",
                    exit_code=1,
                ),
            )
            mem.save(ws)

            code, out_json, _ = run_cli(
                ["tree", "rollback", tree1.root_hash, "a.py", "--workspace", str(ws), "--json"]
            )
            self.assertEqual(code, EXIT_OK)
            data = json.loads(out_json)
            expected_actual = MerkleTree.build(ws).root_hash
            self.assertNotEqual(expected_actual, tree1.root_hash)
            self.assertEqual(data["actual_root_hash"], expected_actual)
            reloaded = SessionMemory.load(ws)
            self.assertEqual(reloaded.merkle_root, expected_actual)
            self.assertFalse(reloaded.error_provenance.has_error)

    def test_cumulative_diff_handles_add_modify_and_remove(self):
        mem = SessionMemory(session_id="cum-sess")
        mem.record_stage_completion(
            StageRecord(index=0, profile_name="claude", status="completed"),
            "r1",
            TreeDiff(added=("new.py",), modified=("old.py",), removed=()),
        )
        # Modifying an added file in stage 1 keeps it only in added
        mem.record_stage_completion(
            StageRecord(index=1, profile_name="codex", status="completed"),
            "r2",
            TreeDiff(added=(), modified=("new.py",), removed=()),
        )
        self.assertEqual(mem.cumulative_diff["added"], ["new.py"])
        self.assertEqual(mem.cumulative_diff["modified"], ["old.py"])
        # Removing an added file cancels out completely
        mem.record_stage_completion(
            StageRecord(index=2, profile_name="codex", status="completed"),
            "r3",
            TreeDiff(added=(), modified=(), removed=("new.py",)),
        )
        self.assertEqual(mem.cumulative_diff["added"], [])
        self.assertEqual(mem.cumulative_diff["removed"], [])

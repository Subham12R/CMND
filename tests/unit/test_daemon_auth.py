import os
import socket
import tempfile
import unittest
import uuid
from pathlib import Path

from odessus.daemon.auth import (
    OPERATOR_KEY_NAME,
    AuthError,
    load_operator_key,
    load_or_create_operator_key,
    operator_proof,
    peer_pid,
    peer_uid,
    verify_operator_proof,
)


class DictStore:
    kind = "test"

    def __init__(self, keep_writes=True):
        self.values = {}
        self.keep_writes = keep_writes

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        if self.keep_writes:
            self.values[name] = value

    def delete(self, name):
        return self.values.pop(name, None) is not None


class OperatorKeyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = DictStore()
        self.legacy = Path(self._tmp.name) / "operator.key"

    def write_legacy(self, key, mode=0o600):
        self.legacy.write_text(key.hex())
        self.legacy.chmod(mode)

    def test_key_is_created_once_and_kept_in_the_store(self):
        first = load_or_create_operator_key(self.store)
        second = load_or_create_operator_key(self.store)

        self.assertEqual(first, second)
        self.assertEqual(len(first), 32)
        self.assertEqual(self.store.values[OPERATOR_KEY_NAME], first.hex())
        self.assertEqual(load_operator_key(self.store), first)

    def test_a_legacy_key_file_is_moved_into_the_store(self):
        key = bytes(range(32))
        self.write_legacy(key)

        self.assertEqual(load_or_create_operator_key(self.store, legacy_path=self.legacy), key)
        self.assertEqual(self.store.values[OPERATOR_KEY_NAME], key.hex())
        self.assertFalse(self.legacy.exists())

    def test_a_world_readable_legacy_key_is_refused_and_left_alone(self):
        self.write_legacy(bytes(range(32)), mode=0o644)
        with self.assertRaises(AuthError):
            load_or_create_operator_key(self.store, legacy_path=self.legacy)
        self.assertTrue(self.legacy.exists())
        self.assertEqual(self.store.values, {})

    def test_the_legacy_file_stays_if_the_store_does_not_keep_the_key(self):
        self.store = DictStore(keep_writes=False)
        self.write_legacy(bytes(range(32)))
        with self.assertRaises(AuthError):
            load_or_create_operator_key(self.store, legacy_path=self.legacy)
        self.assertTrue(self.legacy.exists())

    def test_clients_never_create_a_key(self):
        with self.assertRaises(AuthError):
            load_operator_key(self.store)
        self.assertEqual(self.store.values, {})

    def test_a_corrupt_stored_key_is_refused(self):
        for value in ("not-hex", "ab" * 8):
            with self.subTest(value=value):
                self.store.values[OPERATOR_KEY_NAME] = value
                with self.assertRaises(AuthError):
                    load_or_create_operator_key(self.store)


class OperatorProofTests(unittest.TestCase):
    key = bytes(range(32))

    def test_valid_proof_verifies(self):
        command_id = str(uuid.uuid4())
        params = {"plan_id": "p1"}
        proof = operator_proof(self.key, "plan.approve", command_id, params)
        self.assertTrue(verify_operator_proof(self.key, "plan.approve", command_id, {**params, "operator_proof": proof}, proof))

    def test_proof_is_bound_to_method_command_and_params(self):
        command_id = str(uuid.uuid4())
        proof = operator_proof(self.key, "plan.approve", command_id, {"plan_id": "p1"})

        self.assertFalse(verify_operator_proof(self.key, "land.decide", command_id, {"plan_id": "p1"}, proof))
        self.assertFalse(verify_operator_proof(self.key, "plan.approve", str(uuid.uuid4()), {"plan_id": "p1"}, proof))
        self.assertFalse(verify_operator_proof(self.key, "plan.approve", command_id, {"plan_id": "p2"}, proof))
        self.assertFalse(verify_operator_proof(bytes(32), "plan.approve", command_id, {"plan_id": "p1"}, proof))
        self.assertFalse(verify_operator_proof(self.key, "plan.approve", command_id, {"plan_id": "p1"}, None))


class PeerCredentialTests(unittest.TestCase):
    def test_peer_uid_and_pid_of_a_unix_socket(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(left.close)
        self.addCleanup(right.close)

        self.assertEqual(peer_uid(left), os.getuid())
        self.assertEqual(peer_pid(left), os.getpid())


if __name__ == "__main__":
    unittest.main()

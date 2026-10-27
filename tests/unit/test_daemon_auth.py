import os
import socket
import tempfile
import unittest
import uuid
from pathlib import Path

from odessus.daemon.auth import (
    AuthError,
    load_or_create_operator_key,
    operator_proof,
    peer_pid,
    peer_uid,
    verify_operator_proof,
)


class OperatorKeyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "odessus" / "operator.key"

    def test_key_is_created_once_with_owner_only_permissions(self):
        first = load_or_create_operator_key(self.path)
        second = load_or_create_operator_key(self.path)

        self.assertEqual(first, second)
        self.assertEqual(len(first), 32)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)

    def test_world_readable_key_is_refused(self):
        load_or_create_operator_key(self.path)
        self.path.chmod(0o644)
        with self.assertRaises(AuthError):
            load_or_create_operator_key(self.path)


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

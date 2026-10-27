import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from odessus.daemon.auth import OPERATOR_KEY_NAME, load_operator_key, load_or_create_operator_key
from odessus.daemon.secret_store import (
    KEYCHAIN_SERVICE,
    SECRET_STORE_ENV,
    FileSecretStore,
    KeychainSecretStore,
    SecretStoreError,
    default_secret_store,
)


class FakeSecurity:
    """Plays /usr/bin/security against an in-memory keychain and records every call."""

    def __init__(self, *, locked=False, drop_writes=False):
        self.items = {}
        self.calls = []
        self.locked = locked
        self.drop_writes = drop_writes

    def __call__(self, argv, *, input=None, **kwargs):
        self.calls.append((list(argv), input))
        if self.locked:
            return subprocess.CompletedProcess(argv, 36, "", "security: SecKeychainItemCopyContent: User interaction is not allowed.\n")
        if argv[1] == "-i":
            words = shlex.split(input)
            options = dict(zip(words[1::1], words[2::1]))
            if words[0] == "add-generic-password" and not self.drop_writes:
                self.items[(options["-s"], options["-a"])] = options["-w"]
            return subprocess.CompletedProcess(argv, 0, "", "")
        options = dict(zip(argv[2::1], argv[3::1]))
        key = (options["-s"], options["-a"])
        if argv[1] == "find-generic-password":
            if key not in self.items:
                return subprocess.CompletedProcess(argv, 44, "", "could not be found\n")
            return subprocess.CompletedProcess(argv, 0, self.items[key] + "\n", "")
        if argv[1] == "delete-generic-password":
            if self.items.pop(key, None) is None:
                return subprocess.CompletedProcess(argv, 44, "", "could not be found\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise AssertionError(argv)


class KeychainSecretStoreTests(unittest.TestCase):
    def setUp(self):
        self.security = FakeSecurity()
        self.store = KeychainSecretStore(Path("/tmp/state-a"), runner=self.security)

    def test_set_get_delete_round_trip(self):
        self.assertIsNone(self.store.get("github-token"))
        self.store.set("github-token", "ghp_abc123")
        self.assertEqual(self.store.get("github-token"), "ghp_abc123")
        self.store.set("github-token", "ghp_def456")  # -U updates in place
        self.assertEqual(self.store.get("github-token"), "ghp_def456")
        self.assertTrue(self.store.delete("github-token"))
        self.assertFalse(self.store.delete("github-token"))
        self.assertIsNone(self.store.get("github-token"))

    def test_values_never_appear_in_argv(self):
        self.store.set("github-token", "ghp_secretvalue")
        self.store.get("github-token")
        for argv, stdin in self.security.calls:
            with self.subTest(argv=argv[:2]):
                self.assertFalse(any("ghp_secretvalue" in argument for argument in argv))
        writes = [stdin for argv, stdin in self.security.calls if argv[1:] == ["-i"]]
        self.assertEqual(len(writes), 1)
        self.assertIn("ghp_secretvalue", writes[0])

    def test_items_use_the_odessus_service_and_a_per_state_dir_account(self):
        other = KeychainSecretStore(Path("/tmp/state-b"), runner=self.security)
        self.store.set("github-token", "a1")
        other.set("github-token", "b2")
        self.assertEqual(self.store.get("github-token"), "a1")
        self.assertEqual(other.get("github-token"), "b2")
        self.assertEqual({service for service, _ in self.security.items}, {KEYCHAIN_SERVICE})

    def test_a_locked_keychain_is_an_error_not_a_fallback(self):
        store = KeychainSecretStore(Path("/tmp/state-a"), runner=FakeSecurity(locked=True))
        with self.assertRaises(SecretStoreError) as caught:
            store.get("operator-key")
        self.assertIn("User interaction is not allowed", str(caught.exception))

    def test_a_write_the_keychain_did_not_keep_is_an_error(self):
        store = KeychainSecretStore(Path("/tmp/state-a"), runner=FakeSecurity(drop_writes=True))
        with self.assertRaises(SecretStoreError):
            store.set("github-token", "ghp_x")

    def test_names_and_values_are_validated_before_security_runs(self):
        for name in ("", "Upper", "a b", "../x", "x" * 65):
            with self.subTest(name=name), self.assertRaises(SecretStoreError):
                self.store.get(name)
        for value in ("", "has space", 'quo"te', "new\nline", "x" * 4097):
            with self.subTest(value=value[:10]), self.assertRaises(SecretStoreError):
                self.store.set("ok-name", value)
        self.assertEqual(self.security.calls, [])

    def test_operator_key_lives_in_the_keychain(self):
        key = load_or_create_operator_key(self.store)
        self.assertEqual(load_operator_key(self.store), key)
        self.assertEqual(self.store.get(OPERATOR_KEY_NAME), key.hex())


class FileSecretStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name) / "secrets"
        self.store = FileSecretStore(self.directory)

    def test_round_trip_with_owner_only_files(self):
        self.store.set("github-token", "ghp_x")
        self.assertEqual(self.store.get("github-token"), "ghp_x")
        self.assertEqual((self.directory / "github-token").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.assertTrue(self.store.delete("github-token"))
        self.assertIsNone(self.store.get("github-token"))

    def test_group_readable_secret_is_refused(self):
        self.store.set("github-token", "ghp_x")
        (self.directory / "github-token").chmod(0o640)
        with self.assertRaises(SecretStoreError):
            self.store.get("github-token")


class DefaultSecretStoreTests(unittest.TestCase):
    def test_keychain_is_the_default_on_macos(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(SECRET_STORE_ENV, None)
            store = default_secret_store(Path("/tmp/state"))
        self.assertEqual(store.kind, "keychain" if sys.platform == "darwin" else "file")

    def test_explicit_choice_and_environment_override(self):
        self.assertEqual(default_secret_store(Path("/tmp/state"), "file").kind, "file")
        with mock.patch.dict(os.environ, {SECRET_STORE_ENV: "file"}):
            self.assertEqual(default_secret_store(Path("/tmp/state")).kind, "file")
        with self.assertRaises(SecretStoreError):
            default_secret_store(Path("/tmp/state"), "plaintext")


class SecretCommandTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / "state"

    def odessus(self, *args, stdin=""):
        return subprocess.run(
            [sys.executable, "-m", "odessus", "daemon", "secret", *args,
             "--state-dir", str(self.state), "--secret-store", "file", "--json"],
            input=stdin, capture_output=True, text=True, timeout=30,
        )

    def test_set_reads_stdin_and_nothing_prints_the_value(self):
        stored = self.odessus("set", "github-token", stdin="ghp_fromstdin\n")
        self.assertEqual(stored.returncode, 0, stored.stderr)
        self.assertEqual(json.loads(stored.stdout)["status"], "stored")
        status = self.odessus("status", "github-token")
        self.assertEqual(json.loads(status.stdout)["status"], "present")
        for completed in (stored, status):
            self.assertNotIn("ghp_fromstdin", completed.stdout + completed.stderr)
        self.assertEqual(FileSecretStore(self.state / "secrets").get("github-token"), "ghp_fromstdin")
        deleted = self.odessus("delete", "github-token")
        self.assertEqual(json.loads(deleted.stdout)["status"], "deleted")

    def test_the_operator_key_cannot_be_overwritten_from_the_cli(self):
        completed = self.odessus("set", OPERATOR_KEY_NAME, stdin="00" * 32)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(json.loads(completed.stdout)["status"], "error")


@unittest.skipUnless(
    sys.platform == "darwin" and os.environ.get("ODESSUS_KEYCHAIN_TESTS") == "1",
    "set ODESSUS_KEYCHAIN_TESTS=1 to exercise the real login Keychain",
)
class LiveKeychainTests(unittest.TestCase):
    """Writes uniquely named items to the login Keychain and removes them again."""

    def setUp(self):
        self.store = KeychainSecretStore(Path(tempfile.gettempdir()) / f"odessus-live-{uuid.uuid4()}")
        for name in ("live-probe", OPERATOR_KEY_NAME):
            self.addCleanup(self.store.delete, name)

    def test_round_trip_through_security(self):
        self.assertIsNone(self.store.get("live-probe"))
        self.store.set("live-probe", "value-1")
        self.store.set("live-probe", "value-2")
        self.assertEqual(self.store.get("live-probe"), "value-2")
        self.assertTrue(self.store.delete("live-probe"))
        self.assertIsNone(self.store.get("live-probe"))

    def test_operator_key_round_trip(self):
        key = load_or_create_operator_key(self.store)
        self.assertEqual(load_operator_key(self.store), key)


if __name__ == "__main__":
    unittest.main()

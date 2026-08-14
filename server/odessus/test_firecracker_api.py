import json
import socket
import unittest
from pathlib import Path
from unittest.mock import patch

from odessus.firecracker_api import (
    FirecrackerApiClient,
    FirecrackerApiError,
)


class FakeUnixSocket:
    def __init__(self, response: bytes) -> None:
        self.connected_path: str | None = None
        self.sent = b""
        self.timeout_seconds: float | None = None
        self._response = bytearray(response)

    def __enter__(self) -> "FakeUnixSocket":
        return self

    def __exit__(self, *unused: object) -> None:
        return None

    def settimeout(self, timeout_seconds: float) -> None:
        self.timeout_seconds = timeout_seconds

    def connect(self, socket_path: str) -> None:
        self.connected_path = socket_path

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def recv(self, size: int) -> bytes:
        if not self._response:
            return b""

        chunk = bytes(self._response[:size])
        del self._response[:size]
        return chunk


class FirecrackerApiClientTests(unittest.TestCase):
    def test_put_sends_json_and_accepts_204(self):
        fake_socket = FakeUnixSocket(
            b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n"
        )

        with patch(
            "odessus.firecracker_api.socket.socket",
            return_value=fake_socket,
        ) as socket_factory:
            response = FirecrackerApiClient(
                Path("/tmp/firecracker.sock")
            ).put(
                "/actions",
                {"action_type": "InstanceStart"},
            )

        socket_factory.assert_called_once_with(
            socket.AF_UNIX,
            socket.SOCK_STREAM,
        )
        self.assertEqual(fake_socket.connected_path, "/tmp/firecracker.sock")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.body, "")

        headers, body = fake_socket.sent.split(b"\r\n\r\n", maxsplit=1)
        self.assertIn(b"PUT /actions HTTP/1.1", headers)
        self.assertEqual(
            json.loads(body),
            {"action_type": "InstanceStart"},
        )

    def test_put_raises_for_non_success_response(self):
        response_body = b'{"error":"invalid request"}'
        fake_socket = FakeUnixSocket(
            b"HTTP/1.1 400 Bad Request\r\n"
            + f"Content-Length: {len(response_body)}\r\n\r\n".encode()
            + response_body
        )

        with patch(
            "odessus.firecracker_api.socket.socket",
            return_value=fake_socket,
        ):
            with self.assertRaisesRegex(FirecrackerApiError, "400"):
                FirecrackerApiClient(
                    Path("/tmp/firecracker.sock")
                ).put(
                    "/actions",
                    {"action_type": "InstanceStart"},
                )


if __name__ == "__main__":
    unittest.main()

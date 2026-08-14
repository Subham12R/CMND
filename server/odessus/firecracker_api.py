from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


class FirecrackerApiError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class FirecrackerResponse:
    status_code: int
    body: str


class FirecrackerApiClient:
    def __init__(
        self,
        socket_path: Path,
        *,
        timeout_seconds: float = 2.0,
    ) -> None:
        self.socket_path = socket_path
        self.timeout_seconds = timeout_seconds

    def put(
        self,
        path: str,
        payload: Mapping[str, object],
    ) -> FirecrackerResponse:
        response = self.request("PUT", path, payload)

        if response.status_code not in {200, 204}:
            raise FirecrackerApiError(
                f"Firecracker returned {response.status_code}: "
                f"{response.body}"
            )

        return response

    def request(
        self,
        method: str,
        path: str,
        payload: Mapping[str, object] | None = None,
    ) -> FirecrackerResponse:
        body = b""

        if payload is not None:
            body = json.dumps(
                payload,
                separators=(",", ":"),
            ).encode("utf-8")

        request = (
            f"{method} {path} HTTP/1.1\r\n"
            "Host: localhost\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("utf-8") + body

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(self.timeout_seconds)
            client.connect(str(self.socket_path))
            client.sendall(request)
            return self._read_response(client)

    def _read_response(
        self,
        client: socket.socket,
    ) -> FirecrackerResponse:
        received = bytearray()

        while b"\r\n\r\n" not in received:
            chunk = client.recv(4_096)

            if not chunk:
                raise FirecrackerApiError(
                    "Firecracker closed the socket before a response"
                )

            received.extend(chunk)

        headers_raw, body = bytes(received).split(
            b"\r\n\r\n",
            maxsplit=1,
        )
        lines = headers_raw.decode("utf-8").split("\r\n")
        status_parts = lines[0].split(" ", maxsplit=2)

        if len(status_parts) < 2:
            raise FirecrackerApiError("invalid HTTP status line")

        status_code = int(status_parts[1])
        headers: dict[str, str] = {}

        for line in lines[1:]:
            name, value = line.split(":", maxsplit=1)
            headers[name.lower()] = value.strip()

        content_length = int(headers.get("content-length", "0"))

        while len(body) < content_length:
            chunk = client.recv(4_096)

            if not chunk:
                break

            body += chunk

        return FirecrackerResponse(
            status_code=status_code,
            body=body.decode("utf-8"),
        )


from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Iterable


_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class EgressAllowlistError(ValueError):
    """An egress destination is invalid or unsafe to represent."""


@dataclass(frozen=True, slots=True)
class EgressDestination:
    host: str
    port: int

    @classmethod
    def parse(cls, value: str) -> EgressDestination:
        if not isinstance(value, str):
            raise EgressAllowlistError("egress destination must be text")

        value = value.strip()
        if not value or any(character.isspace() for character in value):
            raise EgressAllowlistError(
                "egress destination must be a non-empty host:port"
            )
        if "://" in value or "/" in value or "*" in value:
            raise EgressAllowlistError(
                f"egress destination must be an exact host:port: {value!r}"
            )

        if value.startswith("["):
            closing = value.find("]")
            if closing <= 1 or value[closing + 1 : closing + 2] != ":":
                raise EgressAllowlistError(
                    f"IPv6 destinations require [address]:port: {value!r}"
                )
            host = value[1:closing]
            port_text = value[closing + 2 :]
        else:
            if value.count(":") != 1:
                raise EgressAllowlistError(
                    f"egress destination must be host:port: {value!r}"
                )
            host, port_text = value.rsplit(":", 1)

        if not host or not port_text.isdecimal():
            raise EgressAllowlistError(
                f"egress destination must include a numeric port: {value!r}"
            )

        port = int(port_text)
        if not 1 <= port <= 65535:
            raise EgressAllowlistError(
                f"egress port must be between 1 and 65535: {value!r}"
            )

        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            host = host.rstrip(".").lower()
            try:
                host.encode("ascii")
            except UnicodeEncodeError as error:
                raise EgressAllowlistError(
                    f"egress hostname must be ASCII: {value!r}"
                ) from error
            if len(host) > 253 or any(
                not _LABEL_RE.fullmatch(label) for label in host.split(".")
            ):
                raise EgressAllowlistError(
                    f"egress hostname is invalid: {value!r}"
                )
        else:
            host = ip.compressed

        return cls(host=host, port=port)

    @property
    def value(self) -> str:
        if ":" in self.host:
            return f"[{self.host}]:{self.port}"
        return f"{self.host}:{self.port}"


@dataclass(frozen=True, slots=True)
class EgressAllowlist:
    destinations: tuple[EgressDestination, ...] = ()

    def __post_init__(self) -> None:
        if any(
            not isinstance(destination, EgressDestination)
            for destination in self.destinations
        ):
            raise EgressAllowlistError(
                "allowlist destinations must be EgressDestination values"
            )
        unique = {
            destination.value: destination for destination in self.destinations
        }
        normalized = tuple(unique[key] for key in sorted(unique))
        object.__setattr__(self, "destinations", normalized)

    @classmethod
    def from_values(cls, values: Iterable[str]) -> EgressAllowlist:
        if isinstance(values, str):
            values = (values,)
        return cls(tuple(EgressDestination.parse(value) for value in values))

    @classmethod
    def from_csv(cls, value: str | None) -> EgressAllowlist:
        if value is None or not value.strip():
            return cls()
        return cls.from_values(value.split(","))

    @property
    def values(self) -> tuple[str, ...]:
        return tuple(destination.value for destination in self.destinations)

    def require_non_empty(self) -> None:
        if not self.destinations:
            raise EgressAllowlistError(
                "allowlisted network requires at least one host:port destination"
            )

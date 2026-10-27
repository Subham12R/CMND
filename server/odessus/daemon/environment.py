"""The environment an agent process gets: an allowlist, never ``os.environ.copy()``.

Agents keep their own sign-ins in the Keychain and their state directories,
so they need no secrets from the daemon's environment. Only keys that locate
the user's home, tools, locale, network settings and each CLI's own config
directory pass through. A key whose name looks like a credential is dropped
even if a list below names it.
"""

from __future__ import annotations

import os
import re
from typing import Iterable, Mapping


BASE_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TMPDIR",
        "LANG",
        "TZ",
        "TERM",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        # the user's own network settings and trust roots
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "all_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "NODE_EXTRA_CA_CERTS",
    }
)
BASE_PREFIXES = ("LC_",)
DRIVER_KEYS: Mapping[str, frozenset[str]] = {
    "claude": frozenset({"CLAUDE_CONFIG_DIR"}),
    "codex": frozenset({"CODEX_HOME"}),
}
CREDENTIAL_NAME = re.compile(r"(API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH)", re.IGNORECASE)


def agent_environment(
    driver: str,
    *,
    source: Mapping[str, str] | None = None,
    extra_keys: Iterable[str] = (),
) -> dict[str, str]:
    source = os.environ if source is None else source
    allowed = BASE_KEYS | DRIVER_KEYS.get(driver, frozenset()) | frozenset(extra_keys)
    return {
        key: value
        for key, value in source.items()
        if (key in allowed or key.startswith(BASE_PREFIXES)) and not CREDENTIAL_NAME.search(key)
    }

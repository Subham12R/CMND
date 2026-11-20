"""Read-only git and pull-request context for a session.

A session is bound to the commit it started from and the base it would merge
into, so a result can be reviewed as "changes against <base>" and a stacked
pull-request chain can be reasoned about without trusting the agent.

Hardening: repositories are untrusted input. Every git call disables
``core.fsmonitor`` and hooks (both can run repository-chosen commands during
read-only operations), never prompts, and never contacts a remote. Remote URLs
are never recorded because they can embed credentials. GitHub is only
contacted through ``fetch_pull_request``, which callers must invoke explicitly.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

GIT_TIMEOUT_SECONDS = 15.0
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@{}-]{0,199}$")
_SAFE_CONFIG = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    f"core.hooksPath={os.devnull}",
    "-c",
    "protocol.ext.allow=never",
)
Runner = Callable[[Sequence[str], Path, dict, float], "subprocess.CompletedProcess[str]"]


class GitContextError(ValueError):
    """A caller-supplied git value is unsafe or malformed."""


def _default_runner(argv, cwd, env, timeout):
    return subprocess.run(
        list(argv),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def _environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    env.update(extra or {})
    return env


def validate_ref(ref: str) -> str:
    if not isinstance(ref, str) or not _REF_RE.fullmatch(ref) or ".." in ref:
        raise GitContextError(f"unsafe or malformed git ref: {ref!r}")
    return ref


@dataclass(frozen=True, slots=True)
class GitContext:
    repo_root: Path
    head_commit: str | None
    head_branch: str | None
    base_ref: str | None
    base_commit: str | None
    merge_base: str | None
    dirty: bool

    def document(self) -> dict[str, object]:
        return {
            "repo_root": str(self.repo_root),
            "head_commit": self.head_commit,
            "head_branch": self.head_branch,
            "base_ref": self.base_ref,
            "base_commit": self.base_commit,
            "merge_base": self.merge_base,
            "dirty": self.dirty,
        }


def inspect_git(
    repository: Path,
    *,
    base_ref: str | None = None,
    runner: Runner | None = None,
) -> GitContext | None:
    """Return the git context for ``repository`` or ``None`` outside a repo."""
    if base_ref is not None:
        validate_ref(base_ref)
    run = runner or _default_runner
    env = _environment()

    def git(*args: str) -> str | None:
        try:
            result = run(["git", *_SAFE_CONFIG, *args], repository, env, GIT_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            return None
        if result.returncode != 0:
            return None
        return (result.stdout or "").strip()

    root = git("rev-parse", "--show-toplevel")
    if not root:
        return None

    head_commit = git("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    head_branch = git("symbolic-ref", "--short", "-q", "HEAD") or None

    resolved_base = base_ref
    if resolved_base is None:
        origin_head = git("symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD")
        candidates = [origin_head] if origin_head else []
        candidates += ["main", "master"]
        resolved_base = next(
            (
                ref
                for ref in candidates
                if ref and _REF_RE.fullmatch(ref)
                and git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
            ),
            None,
        )

    base_commit = merge_base = None
    if resolved_base is not None:
        base_commit = git("rev-parse", "--verify", "--quiet", f"{resolved_base}^{{commit}}")
        if base_commit and head_commit:
            merge_base = git("merge-base", "HEAD", base_commit)

    status = git("status", "--porcelain=v1", "--untracked-files=normal")
    return GitContext(
        repo_root=Path(root),
        head_commit=head_commit,
        head_branch=head_branch,
        base_ref=resolved_base if base_commit else base_ref,
        base_commit=base_commit,
        merge_base=merge_base,
        dirty=bool(status),
    )


@dataclass(frozen=True, slots=True)
class PullRequestRef:
    number: int
    url: str
    head_ref: str
    base_ref: str
    state: str
    is_draft: bool


@dataclass(frozen=True, slots=True)
class PullRequestStack:
    layers: tuple[PullRequestRef, ...]
    trunk: str

    def document(self) -> dict[str, object]:
        return {
            "trunk": self.trunk,
            "layers": [
                {"number": pr.number, "head": pr.head_ref, "base": pr.base_ref, "url": pr.url}
                for pr in self.layers
            ],
        }


def parse_pull_request(text: str) -> PullRequestRef | None:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    number, url = data.get("number"), data.get("url")
    head, base = data.get("headRefName"), data.get("baseRefName")
    state, draft = data.get("state"), data.get("isDraft", False)
    if (
        not isinstance(number, int)
        or isinstance(number, bool)
        or not isinstance(url, str)
        or not url.startswith("https://")
        or not isinstance(head, str)
        or not isinstance(base, str)
        or not isinstance(state, str)
        or not isinstance(draft, bool)
        or not _REF_RE.fullmatch(head)
        or not _REF_RE.fullmatch(base)
    ):
        return None
    return PullRequestRef(number, url, head, base, state, draft)


def resolve_stack(
    current: PullRequestRef, candidates: Sequence[PullRequestRef]
) -> PullRequestStack:
    """Order a stacked-PR chain bottom to top; stop on cycles."""
    by_head = {pr.head_ref: pr for pr in candidates}
    layers = [current]
    seen = {current.head_ref}
    base = current.base_ref
    while base in by_head and base not in seen:
        parent = by_head[base]
        layers.append(parent)
        seen.add(base)
        base = parent.base_ref
    return PullRequestStack(tuple(reversed(layers)), trunk=base)


def fetch_pull_request(
    repository: Path,
    *,
    runner: Runner | None = None,
) -> PullRequestRef | None:
    """Ask ``gh`` for the current branch's PR; ``None`` when unavailable.

    Explicit, outward-facing and read-only. Never called implicitly.
    """
    run = runner or _default_runner
    env = _environment({"GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"})
    argv = [
        "gh", "pr", "view", "--json",
        "number,url,headRefName,baseRefName,state,isDraft",
    ]
    try:
        result = run(argv, repository, env, GIT_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return parse_pull_request(result.stdout or "")

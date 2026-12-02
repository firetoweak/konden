"""Local branch heads, read from a repository on this machine."""
from __future__ import annotations

import subprocess

KINDS = ("branch_updated",)


def _git(repo: str, *arguments: str) -> str:
    return subprocess.run(("git", "-C", repo, *arguments), check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


def snapshot(repo: str, branch: str) -> dict[str, object]:
    return {"head": _git(repo, "rev-parse", f"refs/heads/{branch}")}


def changes(repo: str, branch: str, previous: dict, current: dict) -> list[dict[str, object]]:
    if previous["head"] == current["head"]:
        return []
    log = _git(repo, "log", "--oneline", "-20", f"{previous['head']}..{current['head']}")
    return [{"kind": "branch_updated", "repo": repo, "branch": branch, "head": current["head"],
             "previous_head": previous["head"], "commits": log.splitlines()}]


def event_id(change: dict) -> str:
    return f"git:{change['repo']}:{change['branch']}:{change['head']}"

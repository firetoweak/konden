"""GitHub pull request changes, polled mechanically with the gh CLI and diffed against the last snapshot."""
from __future__ import annotations

import json
import subprocess

FAILED = {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR"}
TITLE_CHARS = 80
KINDS = ("opened", "pushed", "checks_finished", "conflicting", "merged", "closed")


def _gh(*arguments: str) -> object:
    completed = subprocess.run(("gh", *arguments), check=True, capture_output=True, text=True, encoding="utf-8")
    return json.loads(completed.stdout)


def _checks(rollup: list[dict]) -> dict[str, object]:
    pending, failing = [], []
    for check in rollup:
        name = check.get("name") or check.get("context")
        if check.get("__typename") == "StatusContext":
            state = check.get("state")
            if state in ("PENDING", "EXPECTED"):
                pending.append(name)
            elif state in FAILED:
                failing.append(name)
        elif check.get("status") != "COMPLETED":
            pending.append(name)
        elif check.get("conclusion") in FAILED:
            failing.append(name)
    result = "pending" if pending else "failure" if failing else "success" if rollup else "none"
    return {"result": result, "failing": sorted(failing)}


def snapshot(repo: str) -> dict[str, object]:
    fields = "number,title,headRefOid,headRefName,mergeable,statusCheckRollup,url"
    open_prs = {
        str(pr["number"]): {
            "title": pr["title"][:TITLE_CHARS], "head": pr["headRefOid"], "branch": pr["headRefName"],
            "mergeable": pr["mergeable"], "checks": _checks(pr["statusCheckRollup"] or []), "url": pr["url"],
        }
        for pr in _gh("pr", "list", "-R", repo, "--state", "open", "--limit", "100", "--json", fields)
    }
    merged = {
        str(pr["number"]): {"title": pr["title"][:TITLE_CHARS], "head": pr["headRefOid"], "branch": pr["headRefName"]}
        for pr in _gh("pr", "list", "-R", repo, "--state", "merged", "--limit", "20",
                      "--json", "number,title,headRefOid,headRefName")
    }
    return {"open": open_prs, "merged": merged}


def changes(repo: str, previous: dict, current: dict) -> list[dict[str, object]]:
    found = []
    for number, pr in current["open"].items():
        old = previous["open"].get(number)
        base = {"repo": repo, "pr": int(number), "title": pr["title"], "head": pr["head"],
                "branch": pr["branch"], "url": pr["url"]}
        if old is None:
            found.append({"kind": "opened", **base})
        elif old["head"] != pr["head"]:
            found.append({"kind": "pushed", **base, "previous_head": old["head"]})
        finished = pr["checks"]["result"] in ("success", "failure")
        if finished and (old is None or old["head"] != pr["head"] or old["checks"]["result"] != pr["checks"]["result"]):
            found.append({"kind": "checks_finished", **base, "checks": pr["checks"]})
        if old is not None and pr["mergeable"] == "CONFLICTING" and old["mergeable"] != "CONFLICTING":
            found.append({"kind": "conflicting", **base})
    for number, pr in current["merged"].items():
        if number not in previous["merged"]:
            found.append({"kind": "merged", "repo": repo, "pr": int(number), "title": pr["title"],
                          "head": pr["head"], "branch": pr["branch"]})
    for number in previous["open"].keys() - current["open"].keys() - current["merged"].keys():
        old = previous["open"][number]
        found.append({"kind": "closed", "repo": repo, "pr": int(number), "title": old["title"],
                      "head": old["head"], "branch": old["branch"]})
    return found


def event_id(change: dict) -> str:
    marker = change.get("checks", {}).get("result", "") if change["kind"] == "checks_finished" else ""
    return f"github:{change['repo']}:pr{change['pr']}:{change['kind']}:{change['head']}:{marker}"

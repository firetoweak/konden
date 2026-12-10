"""Conditional GitHub observations through the locally authorized gh CLI."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import time
from urllib.parse import quote, urlsplit

from konden.execution.owned_process import start_owned_process

from .types import ExternalEvent, PollResult, SourceUnavailable

KINDS = ("opened", "pushed", "ready_for_review", "wrong_base", "checks_finished", "conflicting", "merged", "closed",
         "main_ci_failed", "main_ci_still_red", "main_ci_recovered")
_SUCCESS = {"success", "neutral", "skipped"}
_REPO = re.compile(r"github:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
_INSTALL = "请先安装 GitHub CLI，并在本机运行 gh auth login 完成授权。"
_AUTHORIZE = "GitHub 尚未授权或授权已失效，请在本机运行 gh auth login。"


def _protocol() -> SourceUnavailable:
    return SourceUnavailable("protocol", "GitHub 返回了无法识别的资料，请检查 GitHub CLI 与 API。", retry=False)


def _repo(source_key: str) -> str:
    match = _REPO.fullmatch(source_key)
    if match is None or any(part in {".", ".."} for part in match[1].split("/")):
        raise ValueError("GitHub source key must be github:owner/repo")
    return match[1]


def _when(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value)
    except (ValueError, TypeError) as error:
        raise _protocol() from error
    if result.tzinfo is None:
        raise _protocol()
    return result.astimezone(UTC)


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:32]


def _object(value) -> dict:
    if not isinstance(value, dict):
        raise _protocol()
    return value


def _array(value) -> list:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise _protocol()
    return value


def _select(value: dict, keys: tuple[str, ...]) -> dict:
    _object(value)
    try:
        return {key: value[key] for key in keys}
    except KeyError as error:
        raise _protocol() from error


def _pull(value: dict) -> dict:
    data = _select(value, ("number", "state", "title", "draft", "created_at", "updated_at", "closed_at", "html_url"))
    try:
        data.update(head=value["head"]["sha"], branch=value["head"]["ref"], base=value["base"]["ref"],
                    author=(value["user"] or {}).get("login", ""), merged=value["merged"], merged_at=value["merged_at"],
                    merge_commit=value["merge_commit_sha"], mergeable=value["mergeable_state"])
    except (KeyError, TypeError) as error:
        raise _protocol() from error
    if (type(data["number"]) is not int or data["state"] not in {"open", "closed"}
            or type(data["draft"]) is not bool or type(data["merged"]) is not bool
            or any(not isinstance(data[key], str) for key in
                   ("title", "head", "branch", "base", "author", "html_url", "created_at", "updated_at", "mergeable"))):
        raise _protocol()
    data["title"] = data["title"][:200]
    _when(data["created_at"])
    _when(data["updated_at"])
    for key in ("closed_at", "merged_at"):
        if data[key] is not None:
            _when(data[key])
    return data


def _pull_list(value) -> list:
    return [_select(item, ("number", "updated_at")) for item in _array(value)]


def _closed_list(value) -> list:
    return [_pull({**item, "merged": item.get("merged_at") is not None, "mergeable_state": "unknown"})
            for item in _array(value)]


def _commit(value) -> dict:
    value = _object(value)
    try:
        result = {"head": value["sha"], "title": value["commit"]["message"].splitlines()[0][:200],
                  "updated_at": value["commit"]["committer"]["date"], "html_url": value["html_url"],
                  "author": (value["author"] or {}).get("login", "")}
    except (KeyError, TypeError, AttributeError, IndexError) as error:
        raise _protocol() from error
    if any(not isinstance(item, str) for item in result.values()):
        raise _protocol()
    _when(result["updated_at"])
    return result


def _check_runs(value) -> list:
    value = _object(value)
    return [_select(item, ("id", "name", "status", "conclusion", "started_at", "completed_at", "details_url"))
            for item in _array(value.get("check_runs"))]


def _statuses(value) -> list:
    value = _object(value)
    return [_select(item, ("id", "context", "state", "created_at", "updated_at", "target_url"))
            for item in _array(value.get("statuses"))]


def _workflows(value) -> list:
    value = _object(value)
    return [_select(item, ("id", "workflow_id", "name", "event", "head_branch", "head_sha", "status", "conclusion",
                           "run_attempt", "run_number", "created_at", "updated_at", "html_url"))
            for item in _array(value.get("workflow_runs"))]


def _checks(runs: list, statuses: list, workflows: list) -> dict:
    # A new run of one workflow supersedes its older runs on the same SHA.
    latest = {}
    for item in workflows:
        key = (item["workflow_id"], item["event"], item["head_branch"])
        if key not in latest or (item["run_number"], item["run_attempt"]) > (latest[key]["run_number"], latest[key]["run_attempt"]):
            latest[key] = item
    records = [{"type": "check", **item, "url": item["details_url"],
                        "finished": item["status"] == "completed" and item["conclusion"] is not None,
                        "ok": item["conclusion"] in _SUCCESS, "time": item["completed_at"] or item["started_at"]} for item in runs]
    records.extend({"type": "status", **item, "name": item["context"], "url": item["target_url"],
                        "finished": item["state"] in {"success", "failure", "error"},
                        "ok": item["state"] == "success", "time": item["updated_at"]} for item in statuses)
    records.extend({"type": "workflow", **item, "url": item["html_url"],
                        "finished": item["status"] == "completed" and item["conclusion"] is not None,
                        "ok": item["conclusion"] in _SUCCESS, "time": item["updated_at"]} for item in latest.values())
    ordered = sorted(records, key=lambda item: (item["type"], item["id"]))
    for item in ordered:
        if not isinstance(item["name"], str) or (item["time"] is not None and not isinstance(item["time"], str)):
            raise _protocol()
    pending = sum(not item["finished"] for item in ordered)
    failing = sorted({item["name"] for item in ordered if item["finished"] and not item["ok"]})
    finished_at = max((_when(item["time"]) for item in ordered if item["finished"] and item["time"]), default=None)
    return {"result": "pending" if pending else "failure" if failing else "success" if ordered else "none",
            "total": len(ordered), "pending": pending, "failing": failing,
            "failing_urls": {item["name"]: item["url"] for item in ordered if item["finished"] and not item["ok"] and item["url"]},
            "fingerprint": _digest([[item["type"], item["id"], item.get("status", item.get("state")),
                                      item.get("conclusion"), item["time"], item.get("run_attempt")]
                                     for item in ordered]),
            "finished_at": finished_at.isoformat() if finished_at else None}


def _event(repo: str, kind: str, item: dict, marker, occurred_at: str, *, number: int | None = None, **extra) -> ExternalEvent:
    fields = {"repo": repo, "title": item["title"], "head": item["head"], "author": item["author"], "url": item["html_url"]}
    fields.update({key: item[key] for key in ("branch", "base", "draft") if key in item})
    if number is not None:
        fields["pr"] = number
    checks = item.get("checks")
    payload = {**extra}
    if checks is not None:
        payload.update(checks={key: checks[key] for key in ("result", "total", "pending", "failing")},
                       failing_urls=checks["failing_urls"])
    key = f"github:{repo}"
    identity = _digest([repo, number or "main", kind, marker])
    return ExternalEvent("github", key, f"{key}:{identity}", kind, _when(occurred_at), fields, payload)


def _changes(repo: str, previous: dict | None, current: dict) -> tuple[ExternalEvent, ...]:
    found = []
    before = previous["pulls"] if previous is not None else {}
    for number, item in current["pulls"].items():
        old = before.get(number)
        transitions = dict(old.get("transitions", {})) if old else {}
        item["transitions"] = transitions

        def transition(kind, when, *, item=item, number=number, **extra):
            counts = item["transitions"]
            counts[kind] = counts.get(kind, 0) + 1
            found.append(_event(repo, kind, item, [item["head"], item["base"], when, counts[kind]], when,
                                number=int(number), **extra))

        if item["state"] == "open":
            if old is None or old["state"] == "closed":
                transition("opened", item["updated_at"] if old else item["created_at"])
            elif old["head"] != item["head"]:
                transition("pushed", item["updated_at"], previous_head=old["head"])
            if old is not None and old["draft"] and not item["draft"]:
                transition("ready_for_review", item["updated_at"])
            if item["base"] != current["base"] and (old is None or old["base"] != item["base"] or previous["base"] != current["base"]):
                transition("wrong_base", item["updated_at"], expected_base=current["base"])
            last_mergeable = old.get("last_mergeable", old["mergeable"]) if old else None
            item["last_mergeable"] = last_mergeable if item["mergeable"] == "unknown" else item["mergeable"]
            if item["mergeable"] == "dirty" and last_mergeable != "dirty":
                transition("conflicting", item["conflict_at"], base_head=item["base_head"])
            checks = item["checks"]
            last_finished = old.get("last_finished") if old and old["head"] == item["head"] else None
            if checks["result"] in {"success", "failure"}:
                if checks["fingerprint"] != last_finished:
                    found.append(_event(repo, "checks_finished", item, [item["head"], checks["fingerprint"]],
                                        checks["finished_at"], number=int(number)))
                item["last_finished"] = checks["fingerprint"]
            else:
                item["last_finished"] = last_finished
        elif old is None or old["state"] != "closed" or old["merged"] != item["merged"]:
            kind = "merged" if item["merged"] else "closed"
            occurred = item["merged_at"] if item["merged"] else item["closed_at"]
            found.append(_event(repo, kind, item, [item["head"], occurred], occurred,
                                number=int(number), merge_commit=item["merge_commit"]))

    main = current["main"]
    old_main = previous["main"] if previous is not None else {}
    main["last_finished"] = old_main.get("last_finished")
    main["last_fingerprint"] = old_main.get("last_fingerprint")
    checks = main["checks"]
    if checks["result"] in {"success", "failure"}:
        marker = [main["head"], checks["fingerprint"]]
        if marker != old_main.get("last_fingerprint"):
            if checks["result"] == "failure":
                kind = "main_ci_still_red" if main["last_finished"] == "failure" else "main_ci_failed"
            else:
                kind = "main_ci_recovered" if main["last_finished"] == "failure" else None
            if kind is not None:
                found.append(_event(repo, kind, main, marker, checks["finished_at"], number=main.get("pr"), branch=current["base"]))
        main["last_finished"] = checks["result"]
        main["last_fingerprint"] = marker
    if previous is None:
        return ()
    return tuple(sorted(found, key=lambda event: (event.occurred_at, event.event_id)))


async def _close_process(running) -> None:
    cleanup = asyncio.create_task(asyncio.to_thread(running.close))
    try:
        await asyncio.shield(cleanup)
    except asyncio.CancelledError:
        await cleanup
        raise


async def _collect(*awaitables):
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(awaitable) for awaitable in awaitables]
    except ExceptionGroup as errors:
        if len(errors.exceptions) == 1 or all(isinstance(error, SourceUnavailable) for error in errors.exceptions):
            raise errors.exceptions[0] from None
        raise
    return [task.result() for task in tasks]


class GitHub:
    def __init__(self, state_root: Path):
        self.process_root = state_root / "event_ingress_processes"
        self.process_root.mkdir(parents=True, exist_ok=True)
        self._requests = asyncio.Semaphore(6)
        self._ready_lock = asyncio.Lock()
        self._ready = {}

    @staticmethod
    def _command() -> str:
        command = shutil.which("gh")
        if command is None:
            raise SourceUnavailable("not_installed", _INSTALL, retry=False)
        return command

    @asynccontextmanager
    async def _process(self, arguments):
        with TemporaryDirectory(prefix="github-", dir=self.process_root) as temporary:
            directory = Path(temporary)
            spawn = asyncio.create_task(asyncio.to_thread(
                start_owned_process, [self._command(), *arguments], Path.cwd(), dict(os.environ), directory,
            ))
            try:
                running = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                running = await spawn
                await _close_process(running)
                raise
            except FileNotFoundError as error:
                raise SourceUnavailable("not_installed", _INSTALL, retry=False) from error
            try:
                yield running, directory
            except BaseException as run_error:
                try:
                    await _close_process(running)
                except BaseException as close_error:
                    if close_error is not run_error:
                        raise BaseExceptionGroup("GitHub 运行失败且清理失败", [run_error, close_error]) from None
                    raise
                raise
            else:
                await _close_process(running)

    async def _run(self, *arguments: str) -> tuple[int, str]:
        async with self._requests, self._process(arguments) as (running, directory):
            try:
                async with asyncio.timeout(25):
                    while (code := await asyncio.to_thread(running.poll, leader_only=True)) is None:
                        await asyncio.sleep(.05)
            except TimeoutError as error:
                raise SourceUnavailable("connection", "GitHub 响应超时，稍后自动重连。", retry=True) from error
            try:
                output = (directory / "stdout.bin").read_text(encoding="utf-8")
            except UnicodeDecodeError as error:
                raise _protocol() from error
            return code, output

    async def _request(self, path: str, etag: str | None) -> tuple[int, dict, object]:
        args = ["api", "--include", "--hostname", "github.com", "--method", "GET", "-H", "Accept: application/vnd.github+json",
                "-H", "X-GitHub-Api-Version: 2022-11-28"]
        if etag:
            args += ["-H", f"If-None-Match: {etag}"]
        code, output = await self._run(*args, path)
        header, separator, raw_body = output.replace("\r\n", "\n").partition("\n\n")
        lines = header.splitlines()
        match = re.match(r"HTTP/[\d.]+ (\d{3})(?: |$)", lines[0]) if lines else None
        if match is None or not separator:
            if code == 4:
                raise SourceUnavailable("unauthorized", _AUTHORIZE, retry=False)
            if code == 1:
                raise SourceUnavailable("connection", "GitHub 连接失败，稍后自动重连。", retry=True)
            raise _protocol()
        status = int(match[1])
        headers = dict(line.split(":", 1) for line in lines[1:] if ":" in line)
        headers = {key.lower(): value.strip() for key, value in headers.items()}
        try:
            body = json.loads(raw_body) if raw_body.strip() else None
        except json.JSONDecodeError as error:
            if status < 400:
                raise _protocol() from error
            body = None
        if status in {200, 304}:
            return status, headers, body
        if status == 401:
            raise SourceUnavailable("unauthorized", _AUTHORIZE, retry=False)
        rate_limited = status == 429 or (status == 403 and (
            headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers
            or (isinstance(body, dict) and "rate limit" in str(body.get("message", "")).lower())))
        if rate_limited:
            delay = None
            value = headers.get("retry-after")
            reset = headers.get("x-ratelimit-reset")
            if value and value.isdecimal():
                delay = float(value)
            elif reset and reset.isdecimal():
                delay = max(1.0, float(reset) - time.time())
            raise SourceUnavailable("rate_limited", "GitHub 请求受到限流，稍后自动重试。", retry=True, retry_after=delay)
        if status == 404:
            raise SourceUnavailable("not_found", "GitHub 仓库或资源不存在，或当前账号无读取权限，稍后重试。", retry=True)
        if status >= 500:
            raise SourceUnavailable("connection", "GitHub 服务暂时不可用，稍后自动重试。", retry=True)
        raise SourceUnavailable("forbidden" if status == 403 else "api_error", f"GitHub 请求未成功（HTTP {status}）。", retry=False)

    async def readiness(self, source_key: str | None = None, *, refresh: bool = False) -> dict:
        async with self._ready_lock:
            previous = self._ready.get(source_key)
            if not refresh and previous and time.monotonic() - previous[0] < 60:
                return dict(previous[1])
            result = {"source": "github", "label": "GitHub", "ready": False, "address": None, "status": "error", "message": None}
            if source_key is not None:
                result["source_key"] = source_key
            try:
                code, _ = await self._run("auth", "status", "--hostname", "github.com")
                if code != 0:
                    raise SourceUnavailable("unauthorized", _AUTHORIZE, retry=False)
                if source_key is not None:
                    _, _, body = await self._request(f"repos/{_repo(source_key)}", None)
                    if not isinstance(_object(body).get("default_branch"), str):
                        raise _protocol()
                result.update(ready=True, status="ready")
            except SourceUnavailable as error:
                result.update(status=error.kind if error.kind in {"not_installed", "unauthorized"} else "error", message=str(error))
            self._ready[source_key] = time.monotonic(), result
            return dict(result)

    async def poll(self, source_key: str, cursor: dict | None) -> PollResult | None:
        repo = _repo(source_key)
        cached = cursor["responses"] if cursor is not None else {}
        responses = {}

        async def get(path: str, project: Callable):
            old = cached.get(path)
            status, headers, body = await self._request(path, old["etag"] if old else None)
            if status == 304:
                if old is None:
                    raise _protocol()
                responses[path] = old
                return deepcopy(old["body"]), old["next"]
            next_page = None
            for link in headers.get("link", "").split(","):
                match = re.search(r'<([^>]+)>;\s*rel="next"', link)
                if match:
                    url = urlsplit(match[1])
                    if url.scheme != "https" or url.netloc != "api.github.com":
                        raise _protocol()
                    next_page = url.path.lstrip("/") + (f"?{url.query}" if url.query else "")
            normalized = project(body)
            responses[path] = {"etag": headers.get("etag"), "body": normalized, "next": next_page}
            return deepcopy(normalized), next_page

        async def pages(path: str, project: Callable, *, watermark: str | None = None, first_page_only: bool = False):
            items, visited = [], set()
            while path:
                if path in visited:
                    raise _protocol()
                visited.add(path)
                batch, following = await get(path, project)
                items.extend(batch)
                if watermark and batch and min(item["updated_at"] for item in batch) < watermark:
                    break
                # The initial closed list is a baseline, not a scan of all history.
                if first_page_only or not following:
                    break
                path = following
            return items

        metadata, _ = await get(f"repos/{repo}", lambda body: _select(_object(body), ("default_branch",)))
        base = metadata["default_branch"]
        if not isinstance(base, str) or not base:
            raise _protocol()
        previous = cursor["snapshot"] if cursor is not None else None
        open_list, closed_list = await _collect(
            pages(f"repos/{repo}/pulls?state=open&per_page=100", _pull_list),
            pages(f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100", _closed_list,
                  watermark=previous["closed_watermark"] if previous is not None else None, first_page_only=previous is None),
        )
        numbers = {item["number"] for item in open_list}
        closed = {str(item["number"]): item for item in closed_list}
        if previous is not None:
            numbers.update(int(number) for number, item in previous["pulls"].items()
                           if item["state"] == "open" and number not in closed)

        async def checks(head: str):
            runs, statuses, workflows = await _collect(
                pages(f"repos/{repo}/commits/{head}/check-runs?filter=latest&per_page=100", _check_runs),
                pages(f"repos/{repo}/commits/{head}/status?per_page=100", _statuses),
                pages(f"repos/{repo}/actions/runs?head_sha={head}&per_page=100", _workflows),
            )
            return _checks(runs, statuses, workflows)

        async def pull(number):
            item, _ = await get(f"repos/{repo}/pulls/{number}", _pull)
            if item["state"] == "open":
                item["checks"] = await checks(item["head"])
            return str(number), item

        async def branch_tip(branch):
            item, _ = await get(f"repos/{repo}/commits/{quote(branch, safe='')}", _commit)
            return branch, item

        async def main_branch():
            _, item = await branch_tip(base)
            item["checks"] = await checks(item["head"])
            associations = await pages(f"repos/{repo}/commits/{item['head']}/pulls?per_page=100",
                                       lambda value: [_select(pr, ("number", "merged_at", "merge_commit_sha")) for pr in _array(value)])
            merged = [pr["number"] for pr in associations if pr["merged_at"] and pr["merge_commit_sha"] == item["head"]]
            if merged:
                item["pr"] = min(merged)
            return item

        # Structured concurrency cancels and reaps every CLI sibling on failure.
        *observed, main = await _collect(*(pull(number) for number in sorted(numbers)), main_branch())
        conflicts = [item for _, item in observed if item["state"] == "open" and item["mergeable"] == "dirty"]
        other_bases = sorted({item["base"] for item in conflicts} - {base})
        tips = {base: main, **dict(await _collect(*(branch_tip(branch) for branch in other_bases)))}
        for item in conflicts:
            # GitHub can leave the pull resource's base SHA pinned to an older commit.
            tip = tips[item["base"]]
            item["base_head"] = tip["head"]
            item["conflict_at"] = max(item["updated_at"], tip["updated_at"])
        pulls = {**closed, **dict(observed)}
        watermark = max([item["updated_at"] for item in closed_list] + [previous["closed_watermark"] if previous else ""])
        snapshot = {"base": base, "pulls": pulls, "closed_watermark": watermark, "main": main}
        events = _changes(repo, previous, snapshot)
        result = {"responses": responses, "snapshot": snapshot}
        return None if result == cursor else PollResult(events, result)

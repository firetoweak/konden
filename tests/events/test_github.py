"""GitHub polling protects event identity, conditional reads and external boundaries."""
import asyncio
from copy import deepcopy
from datetime import UTC, datetime
import hashlib
import json
import threading
from unittest.mock import AsyncMock, patch

import pytest

from konden.events.github import GitHub
from konden.events.types import SourceUnavailable

REPO = "owner/repo"
KEY = f"github:{REPO}"
T0 = "2026-12-10T00:00:00Z"
T1 = "2026-12-10T01:00:00Z"
T2 = "2026-12-10T02:00:00Z"


def pr(number=1, **overrides):
    return {"number": number, "state": "open", "title": "External title", "draft": False,
            "created_at": T0, "updated_at": T1, "closed_at": None,
            "html_url": f"https://github.com/{REPO}/pull/{number}", "head": {"sha": f"pr{number}", "ref": "feature"},
            "base": {"ref": "trunk", "sha": "main"}, "user": {"login": "author"}, "merged": False,
            "merged_at": None, "merge_commit_sha": None, "mergeable_state": "clean", "body": "DO NOT STORE ME", **overrides}


def commit(head="main", at=T0):
    return {"sha": head, "commit": {"message": "A commit", "committer": {"date": at}},
            "html_url": f"https://github.com/{REPO}/commit/{head}", "author": {"login": "author"}, "files": ["huge patch"]}


def check(identity=1, *, conclusion="success", at=T1, status="completed"):
    return {"id": identity, "name": "CI", "status": status, "conclusion": conclusion, "started_at": T0,
            "completed_at": at if status == "completed" else None, "details_url": f"https://github.com/{REPO}/checks/{identity}"}


def workflow(identity=1, *, attempt=1, conclusion="failure", at=T1):
    return {"id": identity, "workflow_id": 10, "name": "CI", "event": "push", "head_branch": "trunk", "head_sha": "main",
            "status": "completed", "conclusion": conclusion, "run_attempt": attempt, "run_number": identity,
            "created_at": T0, "updated_at": at, "html_url": f"https://github.com/{REPO}/actions/runs/{identity}"}


class API:
    def __init__(self):
        self.routes = {f"repos/{REPO}": {"default_branch": "trunk"},
                       f"repos/{REPO}/pulls?state=open&per_page=100": [pr()],
                       f"repos/{REPO}/pulls?state=closed&sort=updated&direction=desc&per_page=100": [],
                       f"repos/{REPO}/pulls/1": pr(), f"repos/{REPO}/commits/trunk": commit(),
                       f"repos/{REPO}/commits/main": commit(), f"repos/{REPO}/commits/main/pulls?per_page=100": []}
        self.checks = {"main": [], "pr1": []}
        self.statuses = {}
        self.workflows = {}
        self.links = {}
        self.calls = []

    async def request(self, path, etag):
        self.calls.append((path, etag))
        prefix = f"repos/{REPO}/commits/"
        if path.startswith(prefix) and "/check-runs?" in path:
            body = {"check_runs": self.checks.get(path.removeprefix(prefix).split("/")[0], [])}
        elif path.startswith(prefix) and "/status?" in path:
            body = {"statuses": self.statuses.get(path.removeprefix(prefix).split("/")[0], [])}
        elif path.startswith(f"repos/{REPO}/actions/runs?"):
            head = path.split("head_sha=")[1].split("&")[0]
            body = {"workflow_runs": self.workflows.get(head, [])}
        else:
            body = self.routes[path]
        tag = 'W/"' + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest() + '"'
        return (304, {}, None) if etag == tag else (200, {"etag": tag, **self.links.get(path, {})}, deepcopy(body))

    def adapter(self, path):
        adapter = GitHub(path)
        adapter._request = self.request
        return adapter

    def update(self, **fields):
        self.routes[f"repos/{REPO}/pulls/1"].update(fields)


def test_baseline_and_conditional_reads_still_observe_checks_after_pulls_304(tmp_path):
    async def scenario():
        api = API()
        adapter = api.adapter(tmp_path)
        first = await adapter.poll(KEY, None)
        assert first.events == ()
        encoded = json.dumps(first.cursor)
        assert "DO NOT STORE ME" not in encoded and "huge patch" not in encoded
        assert await adapter.poll(KEY, first.cursor) is None
        api.calls.clear()
        api.checks["pr1"] = [check()]
        result = await adapter.poll(KEY, first.cursor)
        assert [event.kind for event in result.events] == ["checks_finished"]
        assert result.events[0].occurred_at == datetime(2026, 12, 10, 1, tzinfo=UTC)
        assert result.events[0].fields["author"] == "author"
        assert all(etag is not None for _, etag in api.calls)
        assert any("/check-runs?" in path for path, _ in api.calls)
        assert await adapter.poll(KEY, result.cursor) is None
        api.checks["pr1"][0]["name"] = "Renamed CI"
        api.checks["pr1"][0]["details_url"] += "?view=updated"
        metadata_change = await adapter.poll(KEY, result.cursor)
        assert metadata_change.events == ()  # Renaming a finished check is not another run.
        assert json.dumps(first.cursor) == encoded  # Diffing never mutates the durable input.
    asyncio.run(scenario())


def test_same_head_failed_reruns_have_distinct_identity_and_wait_for_all_checks(tmp_path):
    async def scenario():
        api = API()
        adapter = api.adapter(tmp_path)
        first = await adapter.poll(KEY, None)
        api.checks["pr1"] = [check(conclusion="cancelled"), check(2, status="in_progress", conclusion=None)]
        pending = await adapter.poll(KEY, first.cursor)
        assert pending.events == ()
        api.checks["pr1"][1] = check(2)
        finished = await adapter.poll(KEY, pending.cursor)
        event = finished.events[0]
        assert event.payload["checks"]["result"] == "failure"
        assert event.payload["failing_urls"] == {"CI": f"https://github.com/{REPO}/checks/1"}
        api.checks["pr1"] = [check(3, conclusion="cancelled", at=T2)]
        rerun = await adapter.poll(KEY, finished.cursor)
        assert rerun.events[0].event_id != event.event_id
        api.workflows["pr1"] = [workflow(1), workflow(2, conclusion="success", at=T2)]
        api.checks["pr1"] = [check(4, at=T2)]
        success = await adapter.poll(KEY, rerun.cursor)
        assert success.events[0].payload["checks"]["result"] == "success"
        api.workflows["pr1"][1]["run_attempt"] = 2
        second_attempt = await adapter.poll(KEY, success.cursor)
        assert second_attempt.events[0].event_id != success.events[0].event_id
    asyncio.run(scenario())


def test_main_red_memory_survives_new_head_pending_and_same_head_reruns(tmp_path):
    async def scenario():
        api = API()
        api.checks["main"] = [check()]
        adapter = api.adapter(tmp_path)
        cursor = (await adapter.poll(KEY, None)).cursor
        api.checks["main"] = [check(2, conclusion="failure")]
        failure = await adapter.poll(KEY, cursor)
        assert [event.kind for event in failure.events] == ["main_ci_failed"]
        api.routes[f"repos/{REPO}/commits/trunk"] = commit("new", T2)
        api.routes[f"repos/{REPO}/commits/new/pulls?per_page=100"] = [{"number": 9, "merged_at": T2, "merge_commit_sha": "new"}]
        api.checks["new"] = [check(3, status="in_progress", conclusion=None)]
        pending = await adapter.poll(KEY, failure.cursor)
        assert pending.events == ()
        assert pending.cursor["snapshot"]["main"]["last_finished"] == "failure"
        api.checks["new"] = [check(3, conclusion="failure", at=T2)]
        still_red = await adapter.poll(KEY, pending.cursor)
        assert still_red.events[0].kind == "main_ci_still_red"
        assert still_red.events[0].fields["pr"] == 9
        api.checks["new"] = [check(4, status="in_progress", conclusion=None)]
        pending = await adapter.poll(KEY, still_red.cursor)
        api.checks["new"] = [check(4, at=T2)]
        green = await adapter.poll(KEY, pending.cursor)
        assert green.events[0].kind == "main_ci_recovered"
        assert green.events[0].occurred_at.isoformat() == "2026-12-10T02:00:00+00:00"
    asyncio.run(scenario())


def test_lifecycle_wrong_target_conflict_recurrence_and_explicit_close(tmp_path):
    async def scenario():
        api = API()
        api.update(draft=True)
        adapter = api.adapter(tmp_path)
        cursor = (await adapter.poll(KEY, None)).cursor
        api.update(draft=False, base={"ref": "other", "sha": "main"}, mergeable_state="dirty")
        api.routes[f"repos/{REPO}/commits/other"] = commit("advanced-base", at=T2)
        result = await adapter.poll(KEY, cursor)
        assert {event.kind for event in result.events} == {"ready_for_review", "wrong_base", "conflicting"}
        first_conflict = next(event for event in result.events if event.kind == "conflicting")
        assert first_conflict.occurred_at == datetime(2026, 12, 10, 2, tzinfo=UTC)
        assert first_conflict.payload["base_head"] == "advanced-base"
        api.update(mergeable_state="unknown")
        unknown = await adapter.poll(KEY, result.cursor)
        api.update(mergeable_state="dirty")
        observed_again = await adapter.poll(KEY, unknown.cursor)
        assert observed_again.events == ()
        api.update(mergeable_state="clean")
        resolved = await adapter.poll(KEY, observed_again.cursor)
        api.update(mergeable_state="dirty")
        recurrence = await adapter.poll(KEY, resolved.cursor)
        assert recurrence.events[0].event_id != first_conflict.event_id
        api.routes[f"repos/{REPO}/pulls?state=open&per_page=100"] = []
        absent = await adapter.poll(KEY, recurrence.cursor)
        assert absent.events == ()  # A missing list entry is not proof of closure.
        api.update(state="closed", closed_at=T2)
        closed = await adapter.poll(KEY, absent.cursor)
        assert [event.kind for event in closed.events] == ["closed"]
        assert len({event.event_id for event in result.events}) == len(result.events)
    asyncio.run(scenario())


def test_pagination_keeps_all_open_prs_and_catches_closed_between_polls(tmp_path):
    async def scenario():
        api = API()
        first_page = f"repos/{REPO}/pulls?state=open&per_page=100"
        next_page = f"repos/{REPO}/pulls?state=open&per_page=100&page=2"
        api.links[first_page] = {"link": f'<https://api.github.com/{next_page}>; rel="next"'}
        api.routes[next_page] = [pr(2)]
        api.routes[f"repos/{REPO}/pulls/2"] = pr(2)
        adapter = api.adapter(tmp_path)
        baseline = await adapter.poll(KEY, None)
        assert set(baseline.cursor["snapshot"]["pulls"]) == {"1", "2"}
        closed_page = f"repos/{REPO}/pulls?state=closed&sort=updated&direction=desc&per_page=100"
        api.routes[closed_page] = [pr(3, state="closed", merged_at=T2, closed_at=T2, updated_at=T2, merge_commit_sha="main")]
        closed_next = closed_page + "&page=2"
        api.links[closed_page] = {"link": f'<https://api.github.com/{closed_next}>; rel="next"'}
        api.routes[closed_next] = [pr(4, state="closed", closed_at=T2, updated_at=T2)]
        result = await adapter.poll(KEY, baseline.cursor)
        assert {(event.kind, event.fields["pr"]) for event in result.events} == {("merged", 3), ("closed", 4)}
        assert result.events[0].occurred_at == datetime(2026, 12, 10, 2, tzinfo=UTC)
        assert await adapter.poll(KEY, result.cursor) is None
    asyncio.run(scenario())


@pytest.mark.parametrize(("status", "headers", "kind", "retry"), [
    (401, "", "unauthorized", False), (403, "", "forbidden", False),
    (404, "", "not_found", True), (429, "Retry-After: 123\n", "rate_limited", True),
    (403, "X-RateLimit-Remaining: 0\n", "rate_limited", True), (503, "", "connection", True),
])
def test_http_errors_are_precise_and_do_not_expose_provider_text(tmp_path, status, headers, kind, retry):
    async def scenario():
        adapter = GitHub(tmp_path)
        adapter._run = AsyncMock(return_value=(1, f'HTTP/2.0 {status} Problem\n{headers}\n{{"message":"Bearer secret"}}'))
        with pytest.raises(SourceUnavailable) as caught:
            await adapter._request("repos/owner/repo", None)
        assert (caught.value.kind, caught.value.retry) == (kind, retry)
        assert "secret" not in str(caught.value)
        if status == 429:
            assert caught.value.retry_after == 123
    asyncio.run(scenario())


def test_weak_etag_case_is_preserved_and_304_takes_priority_over_cli_exit(tmp_path):
    async def scenario():
        adapter = GitHub(tmp_path)
        adapter._run = AsyncMock(return_value=(0, 'HTTP/2.0 200 OK\nEtag: W/"AbC"\n\n{}'))
        _, headers, _ = await adapter._request("repos/owner/repo", None)
        assert headers["etag"] == 'W/"AbC"'
        adapter._run.return_value = (1, 'HTTP/2.0 304 Not Modified\n\n')
        assert (await adapter._request("repos/owner/repo", headers["etag"]))[0] == 304
        assert 'If-None-Match: W/"AbC"' in adapter._run.call_args.args
    asyncio.run(scenario())


def test_readiness_refresh_and_internal_failures_are_not_silently_downgraded(tmp_path):
    async def scenario():
        adapter = GitHub(tmp_path)
        adapter._run = AsyncMock(return_value=(1, "secret output"))
        assert (await adapter.readiness())["status"] == "unauthorized"
        adapter._run.return_value = (0, "")
        assert not (await adapter.readiness())["ready"]
        assert (await adapter.readiness(refresh=True))["ready"]
        adapter._request = AsyncMock(side_effect=RuntimeError("internal invariant"))
        with pytest.raises(RuntimeError, match="internal invariant"):
            await adapter.readiness(KEY, refresh=True)
        adapter._request = API().request
        with pytest.raises(ValueError, match="source key"):
            await adapter.poll("github:../..", None)
    asyncio.run(scenario())


def test_cancelling_during_process_spawn_waits_and_closes_the_owned_tree(tmp_path):
    started, release, closed = threading.Event(), threading.Event(), threading.Event()

    class Running:
        def close(self):
            closed.set()

    def spawn(*args):
        started.set()
        release.wait(5)
        return Running()

    async def scenario():
        adapter = GitHub(tmp_path)
        with patch("konden.events.github.start_owned_process", side_effect=spawn), patch.object(adapter, "_command", return_value="gh"):
            task = asyncio.create_task(adapter._run("api", "test"))
            assert await asyncio.to_thread(started.wait, 5)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert closed.is_set()
        assert not list(adapter.process_root.iterdir())
    asyncio.run(scenario())

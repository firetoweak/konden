"""Mail boundaries protect routing, context size, authorization and restart recovery."""
import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from konden.events.mail_agently import (
    BODY_LIMIT,
    SOURCE_KEY,
    AgentlyMail,
    _exit_error,
    message_event,
)
from konden.events.types import SourceUnavailable


def mail(identity="msg_one", *, at="2026-12-10T10:00:01Z", folder="inbox", body="邮件正文"):
    return {"message_id": identity, "dir": {"dir_id": 1, "dir_name": folder}, "from": {"email": "sender@example.test"},
            "created_at": at, "body": body, "subject": "测试通知"}


def test_mail_event_ignores_outgoing_and_bounds_external_content():
    assert message_event({**mail(), "dir": "inbox"}).kind == "mail_received"
    assert message_event(mail(folder="sent")) is None
    assert message_event(mail(folder="trash")) is None
    message = {**mail(body="x" * (BODY_LIMIT + 10)), "token": "not-for-model", "attachments": ["large-data"]}
    event = message_event(message)
    assert event.event_id == f"{SOURCE_KEY}:msg_one"
    assert event.occurred_at == datetime(2026, 12, 10, 10, 0, 1, tzinfo=UTC)
    assert event.fields == {"sender": "sender@example.test", "subject": "测试通知", "message_id": "msg_one"}
    assert event.payload == {"body": "x" * BODY_LIMIT, "body_truncated": True,
                             "read_more": "agently-cli message +read --id msg_one"}
    with pytest.raises(SourceUnavailable, match="时区"):
        message_event(mail(at="2026-12-10T10:00:01"))
    with pytest.raises(SourceUnavailable, match="标识"):
        message_event(mail(identity="msg_one; malicious"))
    with pytest.raises(SourceUnavailable, match="收件箱"):
        message_event({**mail(), "dir": {"dir_id": 1}})


def test_readiness_guides_missing_installation_and_authorization_without_leaking_errors(tmp_path):
    async def scenario():
        adapter = AgentlyMail(tmp_path)
        with patch("konden.events.mail_agently.shutil.which", return_value=None):
            result = await adapter.readiness()
        assert result["status"] == "not_installed"
        assert "npm install" in result["message"]
        assert "agently-cli auth login" in result["message"]
        adapter._run = AsyncMock(return_value={"ok": True, "data": {"logged_in": False}})
        result = await adapter.readiness()
        assert result["status"] == "unauthorized"
        assert not result["ready"]
        assert result["address"] is None
        adapter._run.assert_awaited_once_with("auth", "status")
    asyncio.run(scenario())


def test_readiness_reads_current_alias_and_caches_only_remote_lookup(tmp_path):
    async def scenario():
        adapter, calls = AgentlyMail(tmp_path), []
        current = "first@example.test"
        async def run(*args):
            calls.append(args)
            if args == ("auth", "status"):
                return {"ok": True, "data": {"logged_in": True}}
            return {"ok": True, "data": {"aliases": [{"email": current, "is_primary": True}]}}
        adapter._run = run
        assert (await adapter.readiness())["address"] == current
        current = "changed@example.test"
        assert (await adapter.readiness())["address"] == "first@example.test"
        assert calls.count(("+me",)) == 1
        assert (await adapter.readiness(refresh=True))["address"] == current
        assert calls.count(("+me",)) == 2
    asyncio.run(scenario())


def test_catch_up_uses_overlap_all_pages_and_utc_order_without_reading_known_mail(tmp_path):
    async def scenario():
        adapter, calls = AgentlyMail(tmp_path), []
        async def run(*args):
            calls.append(args)
            if "--cursor" not in args:
                return {"ok": True, "data": {"data": [mail("msg_known"), mail("msg_later", at="2026-12-10T12:00:02+02:00")],
                                               "pagination": {"has_more": True, "next_cursor": "page2"}}}
            return {"ok": True, "data": {"data": [{**mail("msg_earlier", at="2026-12-10T10:00:01Z"), "snippet": "预览"}],
                                           "pagination": {"has_more": False}}}
        adapter._run = run
        cursor = {"last_created_at": "2026-12-10T10:00:00+00:00", "message_ids": {f"{SOURCE_KEY}:msg_known": "2026-12-10T10:00:01Z"}}
        events = [event async for event in adapter.catch_up(cursor)]
        assert [event.fields["message_id"] for event in events] == ["msg_earlier", "msg_later"]
        assert events[0].payload["body"] == "预览"
        assert all(event.payload["body_truncated"] for event in events)
        assert len(calls) == 2
        assert all(args[:2] == ("message", "+list") for args in calls)
        assert "2026-12-10T09:59:00+00:00" in calls[0]
        assert calls[1][-2:] == ("--cursor", "page2")
    asyncio.run(scenario())


@pytest.mark.parametrize(("code", "kind", "retry"), [(1, "connection", True), (4, "connection", True),
    (7, "rate_limited", True), (3, "unauthorized", False), (2, "cli_error", False)])
def test_exit_codes_distinguish_retry_from_reauthorization(code, kind, retry):
    error = _exit_error(code)
    assert (error.kind, error.retry) == (kind, retry)
    if code == 3:
        assert "agently-cli auth login" in str(error)


def test_fetch_error_is_retryable_without_exposing_provider_text():
    with pytest.raises(SourceUnavailable) as caught:
        AgentlyMail._watch_record(b'{"fetch_error":{"message":"Bearer secret-value"}}')
    assert caught.value.kind == "fetch_error"
    assert caught.value.retry
    assert "secret-value" not in str(caught.value)

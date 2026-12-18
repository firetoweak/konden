"""Registration is local. A subscription can select events, never a command."""
import asyncio
from contextlib import suppress
import json
import sys
import time
from unittest.mock import AsyncMock

import pytest

from konden.cli.models import CliRecord, CliSourceRef
from konden.cli.registry import CliRegistry
from konden.events.ingress import EventIngress, SessionInfo
from konden.events.streams import FEISHU
from konden.events.types import DeliveryUnavailable, SourceUnavailable


def message(**change):
    data = {"sender_type": "user", "chat_type": "p2p", "sender_id": "ou_test", "message_type": "text",
            "event_id": "delivery", "message_id": "om_test", "content": "正文", "token": "private",
            "create_time": str(int(time.time() * 1000) + 1000)}
    return FEISHU.parse("feishu", json.dumps({**data, **change}).encode())


def test_bot_echo_and_private_fields_do_not_reach_the_model():
    assert message(sender_type="bot") is None
    event = message(content="字" * 6001)
    assert event.payload == {"content": "字" * 6000, "truncated": True}
    assert "private" not in str(event)
    for change in ({"message_id": ""}, {"create_time": "-1"}, {"content": {}}, {"sender_id": 2}):
        with pytest.raises(SourceUnavailable, match="格式"):
            message(**change)


async def install(home):
    await CliRegistry(home / "clis").add(CliRecord(
        "lark-cli", "test", CliSourceRef("manifest", "test"), "1", sys.executable, None,
    ))


def ingress(home, deliver):
    return EventIngress(home / "state", deliver, AsyncMock(return_value=SessionInfo("main", False)))


def test_stream_replay_after_restart_preserves_matching_reasons_and_original_payload(tmp_path):
    async def run():
        unavailable = AsyncMock(side_effect=DeliveryUnavailable())
        first = ingress(tmp_path, unavailable)
        assert not (await first.subscribe("missing", "main", {"source": "feishu"}))["ok"]
        await install(tmp_path)
        for extra in ({"args": ["send"]}, {"match": {"token": "private"}}, {"match": {"chat_id": 1}}):
            assert not (await first.subscribe("bad", "main", {"source": "feishu", **extra}))["ok"]
        for reason, filters in [("all", {}), ("chat", {"chat_type": "p2p"}), ("other", {"sender_id": "other"})]:
            assert (await first.subscribe(reason, "main", {"source": "feishu", "match": filters, "note": reason}))["ok"]
        await first.accept(message())
        await first.deliver_pending()
        send = AsyncMock()
        second = ingress(tmp_path, send)
        await second.deliver_pending()
        await second.accept(message(event_id="redelivered", content="changed"))
        await second.deliver_pending()
        send.assert_awaited_once_with(*unavailable.await_args.args)
        target, fact = send.await_args.args
        assert target == "main" and fact["requests_decision"]
        assert fact["data"]["payload"]["content"] == "正文"
        assert {s["note"] for s in fact["data"]["subscriptions"]} == {"all", "chat"}
        assert len(second.store.recent("main")) == 1
    asyncio.run(run())


@pytest.mark.process
def test_registered_program_wakes_once_and_releases_listener_on_pause(tmp_path):
    async def run():
        await install(tmp_path)
        record = {"key": "one", "time": str(int(time.time() * 1000) + 30000), "body": "hello", "room": "abc"}
        script = tmp_path / "watch.py"
        heartbeat = tmp_path / "alive"
        script.write_text("import time, pathlib, sys\n"
                          f"data = {json.dumps(record).encode()!r}\n"
                          "sys.stdout.buffer.write(data[:8]);sys.stdout.buffer.flush();time.sleep(.15)\n"
                          "sys.stdout.buffer.write(data[8:]+b'\\n'+data+b'\\n');sys.stdout.buffer.flush()\n"
                          f"while True:pathlib.Path({str(heartbeat)!r}).write_text(str(time.time()));time.sleep(.04)\n",
                          encoding="utf8")
        (tmp_path / "event-sources.json").write_text(json.dumps({"demo": {
            "cli": "lark-cli", "label": "Demo", "args": ["-u", str(script)], "id_field": "key",
            "time_ms_field": "time", "fields": ["room"], "content_field": "body", "kind": "post",
        }}), encoding="utf8")
        send = AsyncMock()
        host = ingress(tmp_path, send)
        assert any(s["source"] == "demo" and s["ready"] for s in (await host.list("main"))["data"]["sources"])
        result = await host.subscribe("subscribe", "main", {"source": "demo", "match": {"room": "abc"}})
        task = asyncio.create_task(host.run())
        try:
            async with asyncio.timeout(12):
                while not send.await_count or not heartbeat.exists():
                    await asyncio.sleep(.05)
            await host.set_state_by_user("main", result["data"]["subscription_id"], "pause")
            last = heartbeat.read_text()
            await asyncio.sleep(.25)
            assert heartbeat.read_text() == last
            send.assert_awaited_once()
            assert send.await_args.args[1]["data"]["payload"]["content"] == "hello"
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    asyncio.run(run())

def test_invalid_stream_stops_only_its_listener_and_resume_restarts_it(tmp_path):
    async def run():
        await install(tmp_path)
        host = ingress(tmp_path, AsyncMock())
        result = await host.subscribe("one", "main", {"source": "feishu"})
        identity = result["data"]["subscription_id"]
        starts = 0

        async def events(name):
            nonlocal starts
            starts += 1
            if starts == 1:
                yield message(content=[])
            yield message()
            await asyncio.Future()

        host.streams.events = events
        task = asyncio.create_task(host.run())
        try:
            async with asyncio.timeout(5):
                while not host.store.source_state("stream:feishu").get("last_error"):
                    await asyncio.sleep(.02)
                assert not task.done() and not host.deliver.await_count
                await host.set_state_by_user("main", identity, "pause")
                await host.set_state_by_user("main", identity, "resume")
                while not host.deliver.await_count:
                    await asyncio.sleep(.02)
            assert not host.store.source_state("stream:feishu")["last_error"]
            assert starts == 2
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    asyncio.run(run())

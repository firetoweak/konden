"""The mail adapter must release its entire process tree when a watcher is cancelled."""
import asyncio
from contextlib import suppress
import json
import sys
from unittest.mock import patch

import pytest

from konden.events.ingress import EventIngress, SessionInfo
from konden.events.mail_agently import AgentlyMail
from konden.events.types import SourceUnavailable

pytestmark = [pytest.mark.process, pytest.mark.skipif(sys.platform not in {"win32", "linux", "darwin"}, reason="owned process platforms")]


@pytest.mark.parametrize("action", ["pause", "cancel", "expire", "shutdown"])
def test_ingress_lifecycle_releases_real_watcher_before_returning(tmp_path, action):
    async def scenario():
        heartbeat = tmp_path / "heartbeat"
        script = tmp_path / "watch.py"
        script.write_text("import time\nfrom pathlib import Path\np=Path(" + repr(str(heartbeat))
                          + ")\nwhile True:p.write_text(str(time.time()));time.sleep(.05)\n", encoding="utf-8")
        adapter = AgentlyMail(tmp_path / "state")
        async def ready(**kwargs):
            return {"ready": True}
        adapter.readiness = ready
        async def describe(session):
            return SessionInfo("bot", False)
        async def deliver(session, fact):
            raise AssertionError("there is no mail")
        ingress = EventIngress(tmp_path / "state", deliver, describe, adapter=adapter)
        identity = (await ingress.subscribe("create", "bot", {"source": "mail"}))["data"]["subscription_id"]
        with patch.object(adapter, "_command", return_value=[sys.executable, "-u", str(script)]):
            task = asyncio.create_task(ingress.run())
            try:
                async with asyncio.timeout(10):
                    while not heartbeat.exists():
                        await asyncio.sleep(.02)
                if action == "shutdown":
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                elif action == "expire":
                    await ingress.expire_session("bot")
                else:
                    await ingress.set_state_by_user("bot", identity, action)
                value = heartbeat.read_text()
                await asyncio.sleep(.2)
                assert heartbeat.read_text() == value
                assert list(adapter.process_root.iterdir()) == []
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
    asyncio.run(scenario())


def test_watch_cancel_closes_listener_and_descendant(tmp_path):
    async def scenario():
        heartbeat = tmp_path / "heartbeat"
        script = tmp_path / "watch.py"
        message = {"message": {"message_id": "msg_process", "dir": "inbox", "from": {"email": "sender@example.test"},
                                "subject": "process", "created_at": "2026-12-10T10:00:01Z", "body": "hello"}}
        child = "import time;from pathlib import Path;p=Path(" + repr(str(heartbeat)) + ");\nwhile True:p.write_text(str(time.time()));time.sleep(.05)"
        script.write_text("import subprocess,sys,time\n" +
                          "subprocess.Popen([sys.executable,'-u','-c'," + repr(child) + "])\n" +
                          "print(" + repr(json.dumps(message)) + ",flush=True)\ntime.sleep(60)\n", encoding="utf-8")
        adapter = AgentlyMail(tmp_path / "state")
        observed = asyncio.Event()
        async def consume():
            async for event in adapter.events({"last_created_at": "2026-12-10T10:00:00Z", "message_ids": {}}, catch_up=False):
                assert event.fields["message_id"] == "msg_process"
                observed.set()
        with patch.object(adapter, "_command", return_value=[sys.executable, "-u", str(script)]):
            task = asyncio.create_task(consume())
            try:
                async with asyncio.timeout(15):
                    await observed.wait()
                    while not heartbeat.exists():
                        await asyncio.sleep(.02)
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        value = heartbeat.read_text()
        await asyncio.sleep(.2)
        assert heartbeat.read_text() == value
        assert list(adapter.process_root.iterdir()) == []
    asyncio.run(scenario())


def test_ndjson_split_lines_and_final_record_are_delivered_before_exit(tmp_path):
    async def scenario():
        script = tmp_path / "watch.py"
        record = {"message": {"message_id": "msg_final", "dir": "inbox", "from": {"email": "sender@example.test"},
                               "subject": "final", "created_at": "2026-12-10T10:00:01Z", "body": "正文"}}
        raw = json.dumps(record, ensure_ascii=False).encode()
        script.write_text("import sys,time\n" + "data=" + repr(raw) + "\n" +
                          "sys.stdout.buffer.write(b'\\n'+data[:30]);sys.stdout.buffer.flush();time.sleep(.15)\n" +
                          "sys.stdout.buffer.write(data[30:]);sys.stdout.buffer.flush();sys.exit(4)\n", encoding="utf-8")
        adapter, events = AgentlyMail(tmp_path / "state"), []
        with patch.object(adapter, "_command", return_value=[sys.executable, "-u", str(script)]):
            stream = adapter.events({"last_created_at": "2026-12-10T10:00:00Z", "message_ids": {}}, catch_up=False)
            events.append(await anext(stream))
            with pytest.raises(SourceUnavailable) as caught:
                await anext(stream)
        assert [event.fields["message_id"] for event in events] == ["msg_final"]
        assert events[0].payload["body"] == "正文"
        assert caught.value.retry
        assert list(adapter.process_root.iterdir()) == []
    asyncio.run(scenario())

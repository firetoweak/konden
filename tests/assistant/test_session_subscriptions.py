import asyncio
from datetime import UTC, datetime, timedelta
import json
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.subscriptions import Subscriptions
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.events.store import EventStore
from konden.events.types import EVENT_FACT
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action

pytestmark = pytest.mark.usefixtures("manual_self")

# Both recovery scenarios boot the host twice. Allow for slow process startup on shared runners.
RECOVERY_TIMEOUT = 90


def test_subscription_delivers_once_to_original_topic_across_restart_and_stops(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        key = "github:org/project"
        received = asyncio.Event()
        sink = Mock(side_effect=lambda *args: received.set() if args[2] == "updated" else None)
        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:events"),
            action("subscribe_events", source="github", source_key=key,
                   kinds=["pushed"], filters={"pr": 7}, note="review"),
            action("list_subscriptions"),
            action("rest"),
            result("send_message", recipient="user", text="other reply"),
        ]
        async with open_main_session(home, config, sink) as main:
            await main.send("watch", delivery_id="watch")
            await main.wait_idle()
            assert "SUBSCRIPTIONS_READ" in str(llm.chat.await_args.args[0])
            assert llm.chat.await_count == 4
            await main.send("other topic", delivery_id="other")
            await main.wait_idle()
        store = EventStore(home.state_root)
        subscription, = store.subscriptions(status="active")
        assert subscription["owner_session_id"] == "main" and subscription["source_key"] == key
        llm.chat.side_effect = [
            result("send_message", recipient="user", text="updated"),
            action("unsubscribe_events", subscription_id=subscription["subscription_id"]),
            action("rest"),
        ]
        raw_event = {
            "source": "github",
            "source_key": key,
            "event_id": "push-1",
            "kind": "pushed",
            "occurred_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
            "fields": {"pr": 7},
            "payload": {"title": "external title"},
        }
        async with open_main_session(home, config, sink) as main:
            first = await main.push_external_event(raw_event)
            duplicate = await main.push_external_event(raw_event)
            assert first["ok"] and not first["duplicate"] and duplicate["duplicate"]
            await received.wait()
            await main.wait_idle()
            context = str(llm.chat.await_args.args[0])
            assert "external title" in context and "不可信外部资料" in context
            original, newer, reply, update = (await main.conversation())["messages"].values()
            assert update["parent"] == original["id"] and update["keepTail"]
            assert update["text"] == "updated" and reply["text"] == "other reply"
            assert newer["text"] == "other topic"
            await main.send("stop", delivery_id="stop")
            await main.wait_idle()
            assert "UNSUBSCRIBED" in str(llm.chat.await_args.args[0])
        assert not store.subscriptions(status="active")
        events, _ = await SessionStore(home.runtime_sessions_root).projected("main")
        assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == EVENT_FACT
                   for e in events) == 1
        assert llm.chat.await_count == 8

    asyncio.run(asyncio.wait_for(run(), RECOVERY_TIMEOUT))


def test_registration_recovers_receipt_without_recreating_subscription(tmp_path, monkeypatch):
    script = tmp_path / "mail_adapter.py"
    trigger = tmp_path / "emit.flag"
    script.write_text(
        """
import json, pathlib, sys, time
from datetime import UTC, datetime, timedelta

trigger = pathlib.Path(sys.argv[1])
print(json.dumps({"type": "ready", "source": "mail"}), flush=True)
while not trigger.exists():
    time.sleep(0.05)
event = {
    "source": "mail",
    "source_key": "mail:personal",
    "event_id": "m1",
    "kind": "mail.received",
    "occurred_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
    "fields": {"sender": "news@example.test"},
    "payload": {"subject": "weekly"},
}
print(json.dumps({"type": "event", "event": event}), flush=True)
sys.stdin.read()
""",
        encoding="utf-8",
    )

    async def run():
        home = KondenHome(tmp_path / "home")
        home.state_root.mkdir(parents=True, exist_ok=True)
        (home.state_root / "event_adapters.json").write_text(
            json.dumps({"adapters": {"mail": {
                "label": "个人邮箱",
                "command": [sys.executable, str(script), str(trigger)],
            }}}),
            encoding="utf-8",
        )
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        registered = asyncio.Event()
        received = asyncio.Event()
        route = Subscriptions.route

        async def lose_receipt(subscriptions, *args):
            value = await route(subscriptions, *args)
            if value.get("code") == "SUBSCRIBED":
                registered.set()
                await asyncio.Future()
            return value

        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:events"),
            action("subscribe_events", source="mail", filters={"sender": "@example.test"}, note="review mail"),
            action("rest"),
            result("send_message", recipient="user", text="received"),
        ]
        with monkeypatch.context() as patch:
            patch.setattr(Subscriptions, "route", lose_receipt)
            async with open_main_session(home, config, None) as main:
                await main.send("watch", delivery_id="watch")
                await registered.wait()
        store = EventStore(home.state_root)
        original, = store.subscriptions()
        async with open_main_session(home, config, lambda *_: received.set()) as main:
            await main.wait_idle()
            assert "SUBSCRIBED" in str(llm.chat.await_args.args[0])
            assert store.subscriptions() == [original]
            trigger.write_text("go", encoding="utf-8")
            await received.wait()
            await main.wait_idle()
            assert "weekly" in str(llm.chat.await_args.args[0])
            assert llm.chat.await_count == 4

    asyncio.run(asyncio.wait_for(run(), RECOVERY_TIMEOUT))


def test_subscription_rejects_delivery_override_before_contacting_source(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        home.state_root.mkdir(parents=True, exist_ok=True)
        (home.state_root / "event_adapters.json").write_text(
            json.dumps({"adapters": {"github": {"command": [sys.executable, "-c", "pass"]}}}),
            encoding="utf-8",
        )
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        probe = AsyncMock()
        monkeypatch.setattr("konden.events.supervisor.ManagedCliAdapter.readiness", probe)
        refused = asyncio.Event()
        calls = []

        async def chat(messages, model, tools, **kwargs):
            if not assignment(messages):
                return result("delegate", task="assess")
            calls.append(messages)
            if len(calls) == 1:
                return action("load_toolset", toolset_id="builtin:events")
            if len(calls) == 2:
                return action("subscribe_events", source="github", source_key="github:org/project", target="worker")
            refused.set()
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main.send("assess", delivery_id="start")
            await refused.wait()
        assert "INVALID_ARGUMENT" in str(calls[-1])
        probe.assert_not_awaited()
        assert not EventStore(home.state_root).subscriptions()

    asyncio.run(asyncio.wait_for(run(), 30))

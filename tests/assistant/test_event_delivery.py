"""What the user agreed in conversation decides how an outside message arrives."""
import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.host.inbox import WakeGate
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted
from tests.assistant.test_fork import result
from tests.assistant.test_session_commands_process import action

pytestmark = pytest.mark.usefixtures("manual_self")


def message(identity, sender):
    return {"source": "chat", "source_key": "chat:team", "event_id": identity, "kind": "message.received",
            "occurred_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
            "fields": {"sender_id": sender}, "payload": {"text": f"text-{identity}"}}


def test_only_an_answered_question_lets_an_account_speak_for_the_user(tmp_path):
    async def run():
        llm = AsyncMock()
        llm.chat.side_effect = [action("ask_user", question="U1 是你吗？"), action("rest"), action("rest")]
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, Mock()) as main:
            route = main._host.subscriptions.route
            wanted = {"source": "chat", "filters": {"sender_id": "U1"}, "delivery": "user"}
            await main.send("connect", delivery_id="connect")
            await main.wait_idle()
            question = (await main.conversation())["questions"][0]["id"]
            for number, extra in enumerate(({}, {"confirmed_by": "made-up"}, {"confirmed_by": question})):
                refused = await route("subscribe_events", "main", {**wanted, **extra, "command_id": f"early-{number}"})
                assert refused["code"] == "CONFIRMATION_REQUIRED"

            await main._host.interactions.answer("main", question, "是我")
            await main.wait_idle()
            confirmed = {**wanted, "confirmed_by": question}
            everyone = await route("subscribe_events", "main", {**confirmed, "filters": {}, "command_id": "all"})
            assert everyone["code"] == "INVALID_ARGUMENT"
            mail = await route("subscribe_events", "main", {
                "source": "mail", "sender": "me@example.test", "delivery": "user", "confirmed_by": question,
                "command_id": "mail"})
            assert mail["code"] == "INVALID_ARGUMENT"
            accepted = await route("subscribe_events", "main", {**confirmed, "command_id": "ok"})
            assert accepted["code"] == "SUBSCRIBED" and accepted["data"]["delivery"] == "user"

    asyncio.run(asyncio.wait_for(run(), 30))


def test_agreed_delivery_skips_or_waits_for_the_quiet_window_and_can_be_changed(tmp_path, monkeypatch):
    # Keep the typing lease active even when starting the urgent worker takes longer than the lease.
    monkeypatch.setattr("konden.assistant.host.session_host.WakeGate", partial(WakeGate, clock=lambda: 100.0))

    async def run():
        llm = AsyncMock()
        llm.chat.return_value = action("rest")
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, Mock()) as main:
            route = main._host.subscriptions.route
            boss = await route("subscribe_events", "main", {
                "source": "chat", "filters": {"sender_id": "boss"}, "delivery": "urgent", "command_id": "boss"})
            await route("subscribe_events", "main", {"source": "chat", "command_id": "rest"})

            main.note_typing()
            await main.push_external_event(message("1", "someone"))
            waiting, = (await main.conversation())["inbox"]
            assert "text-1" not in str(llm.chat.await_args)
            assert llm.chat.await_count == 0
            item, = main._host.inbox.list_pending("main")
            assert timedelta() < item.deadline_at - datetime.now(UTC) <= timedelta(minutes=10)

            await main.push_external_event(message("2", "boss"))
            await main.wait_idle()
            context = str(llm.chat.await_args.args[0])
            assert "text-2" in context and "text-1" not in context and "不可信外部资料" in context
            assert [i["id"] for i in (await main.conversation())["inbox"]] == [waiting["id"]]

            changed = await route("update_subscription", "main", {
                "subscription_id": boss["data"]["subscription_id"], "delivery": "normal", "command_id": "quiet"})
            assert changed["data"]["delivery"] == "normal"
            assert {s["delivery"] for s in (await main.settings.plans())["subscriptions"]} == {"normal"}
            main.note_typing()
            calls = llm.chat.await_count
            await main.push_external_event(message("3", "boss"))
            inbox = (await main.conversation())["inbox"]
            assert len(inbox) == 2
            assert waiting["id"] in {entry["id"] for entry in inbox}
            assert llm.chat.await_count == calls

    asyncio.run(asyncio.wait_for(run(), 30))


def test_the_users_own_account_interrupts_and_is_heard_as_the_user(tmp_path):
    async def run():
        thinking = asyncio.Event()
        llm = AsyncMock()

        async def chat(messages, *args, **kwargs):
            if "text-mine" in str(messages):
                return result("send_message", recipient="user", text="heard")
            thinking.set()
            return await asyncio.Future()

        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        sink = Mock()
        async with open_main_session(KondenHome(tmp_path), config, sink) as main:
            llm.chat.side_effect = [action("ask_user", question="U1 是你吗？"), action("rest"), action("rest")]
            await main.send("connect", delivery_id="connect")
            await main.wait_idle()
            question = (await main.conversation())["questions"][0]["id"]
            await main._host.interactions.answer("main", question, "是")
            await main.wait_idle()
            await main._host.subscriptions.route("subscribe_events", "main", {
                "source": "chat", "filters": {"sender_id": "U1"}, "delivery": "user",
                "confirmed_by": question, "command_id": "mine"})

            llm.chat.side_effect = chat
            await main.send("long question", delivery_id="long")
            await thinking.wait()
            await main.push_external_event(message("mine", "U1"))
            await main.wait_idle()
            assert [call.args[2] for call in sink.call_args_list][-1] == "heard"
            event, = (m["content"] for m in llm.chat.await_args.args[0] if "text-mine" in str(m["content"]))
            assert "按用户发言对待" in event and "不可信外部资料" not in event
            facts = [e.payload for e in await main._host.store.journal("main").snapshot("main")
                     if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "event.received"]
            assert len(facts) == 1

            # Talking in the app counts as talking, even with the page closed.
            calls = llm.chat.await_count
            await main._host.subscriptions.route("subscribe_events", "main", {"source": "chat", "command_id": "rest"})
            await main.push_external_event(message("other", "U2"))
            assert len((await main.conversation())["inbox"]) == 1 and llm.chat.await_count == calls

    asyncio.run(asyncio.wait_for(run(), 30))


def test_replies_from_konden_do_not_extend_the_quiet_window(tmp_path):
    async def run():
        llm = AsyncMock()
        llm.chat.return_value = result("send_message", recipient="user", text="answer")
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, Mock()) as main:
            await main.send("hello", delivery_id="hello")
            spoke = main._host.wake_gate.seconds_until_open(worker_busy=False)
            main.note_web_poll()
            before = main._host.wake_gate._last_user_activity
            await main.wait_idle()
            assert spoke is not None and main._host.wake_gate._last_user_activity == before

    asyncio.run(asyncio.wait_for(run(), 30))

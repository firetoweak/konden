"""What the user agreed in conversation decides how an outside message arrives."""
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.host.inbox import INBOX_BATCH_FACT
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
            # urgent 投递档已移除，订阅校验必须拒绝。
            legacy = await route("subscribe_events", "main", {
                "source": "chat", "filters": {"sender_id": "boss"}, "delivery": "urgent", "command_id": "boss"})
            assert legacy["code"] == "INVALID_ARGUMENT"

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
            legacy_sender = await route("subscribe_events", "main", {
                "source": "mail", "sender": "me@example.test", "delivery": "user", "confirmed_by": question,
                "command_id": "mail"})
            assert legacy_sender["code"] == "INVALID_ARGUMENT"
            accepted = await route("subscribe_events", "main", {**confirmed, "command_id": "ok"})
            assert accepted["code"] == "SUBSCRIBED" and accepted["data"]["delivery"] == "user"

    asyncio.run(asyncio.wait_for(run(), 30))


def test_normal_external_events_deliver_immediately_when_idle_and_fold_while_busy(tmp_path):
    async def run():
        thinking = asyncio.Event()
        release = asyncio.Event()
        batch_seen = asyncio.Event()
        llm = AsyncMock()

        async def chat(messages, *args, **kwargs):
            text = str(messages)
            if "先忙一下" in text and not release.is_set():
                thinking.set()
                await release.wait()
            if INBOX_BATCH_FACT in text:
                batch_seen.set()
            return action("rest")

        llm.chat.side_effect = chat
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, Mock()) as main:
            route = main._host.subscriptions.route
            sub = await route("subscribe_events", "main", {"source": "chat", "command_id": "rest"})
            assert sub["data"]["delivery"] == "normal"

            # 主线空闲时，普通外部事件无静默窗延迟，立刻送达。
            await main.push_external_event(message("idle-1", "someone"))
            await main.wait_idle()
            context = str(llm.chat.await_args.args[0])
            assert "text-idle-1" in context and "不可信外部资料" in context
            assert main._host.inbox.list_pending("main") == []

            # 主线忙碌时，多条普通外部事件不抢占当前步，在收件箱内折叠并于空闲后一次性送达。
            await main.send("先忙一下", delivery_id="busy")
            await thinking.wait()
            await main.push_external_event(message("busy-1", "someone"))
            await main.push_external_event(message("busy-2", "someone"))
            assert len(main._host.inbox.list_pending("main")) == 2
            release.set()
            await batch_seen.wait()
            await main.wait_idle()
            assert main._host.inbox.list_pending("main") == []
            events = await main._host.store.journal("main").snapshot("main")
            assert any(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == INBOX_BATCH_FACT
                       for e in events)
            last_context = str(llm.chat.await_args.args[0])
            assert "text-busy-1" in last_context and "text-busy-2" in last_context

    asyncio.run(asyncio.wait_for(run(), 30))


def test_the_users_own_account_interrupts_and_is_heard_as_the_user(tmp_path):
    async def run():
        thinking = asyncio.Event()
        llm = AsyncMock()

        async def chat(messages, *args, **kwargs):
            text = str(messages)
            if "text-mine" in text:
                return result("send_message", recipient="user", text="heard")
            if "text-other" in text:
                return action("rest")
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

            # 不再存在静默窗：主线空闲时，其他人的普通外部事件也会立即送达，但仍作为不可信外部资料。
            await main._host.subscriptions.route("subscribe_events", "main", {"source": "chat", "command_id": "rest"})
            await main.push_external_event(message("other", "U2"))
            await main.wait_idle()
            assert main._host.inbox.list_pending("main") == []
            other, = (m["content"] for m in llm.chat.await_args.args[0] if "text-other" in str(m["content"]))
            assert "不可信外部资料" in other

    asyncio.run(asyncio.wait_for(run(), 30))

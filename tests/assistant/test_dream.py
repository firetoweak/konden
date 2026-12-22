import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.experience import REVIEW, ExperienceQuery, read_experience
from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.assistant.personal_memory import personal_memory_store
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import CommandOutcomeReceived, DomainFactCommitted
from tests.assistant.test_session_commands_process import action


def test_inner_self_keeps_history_can_answer_and_has_no_external_tools(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        sessions = SessionStore(home.runtime_sessions_root)
        store = personal_memory_store(home)
        dreams, main_calls = [], []

        async def chat(messages, model, tools, **kwargs):
            if "你的通信地址是 self" in messages[0]["content"]:
                dreams.append(messages)
                assert {t["function"]["name"] for t in tools} == {
                    "rest", "read_experience", "read_personal_memory", "update_personal_memory", "send"}
                if len(dreams) == 1:
                    return action("read_experience", query="violet")
                if len(dreams) == 2:
                    assert "violet" in str(messages) and "EXPERIENCE" in str(messages)
                    return action("update_personal_memory", version=0, content="violet")
                if len(dreams) == 4:
                    assert "EXPERIENCE" in str(messages)
                    return action("send", target="main", text="查证回复")
                return action("rest")
            main_calls.append(messages)
            if len(main_calls) == 1:
                return action("send", target="self", text="核对颜色")
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main.send("violet", delivery_id="1")
            await main.wait_idle()
            await main._host.workers.wait_idle("self")
            assert store.read().content == "violet"
            with pytest.raises(ValueError, match="内我"):
                await main._host.route("output", "self", {"command_id": "blocked", "text": "不可外发"})
            rejected = await main._host.route("deliver", "self", {
                "command_id": "blocked", "name": "send", "arguments": {"target": "main", "path": "private"},
            })
            assert rejected["code"] == "INTERNAL_ONLY"
        async with open_main_session(home, config, None) as main:
            await main.dreams.request("review")
            await main._host.workers.wait_idle("self")
            await main.wait_idle()
            await main.dreams.request("review")
        assert len(dreams) == 5
        assert all("<capability_catalog>" not in str(messages) for messages in dreams)
        assert store.origin("D1")[0] == "self"
        assert "查证回复" in str(main_calls[-1])
        events = await sessions.journal("self").snapshot("self")
        assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == REVIEW for e in events) == 1

    asyncio.run(asyncio.wait_for(run(), 30))


def test_request_review_skips_empty_history_and_wakes_self_when_needed(tmp_path):
    """Protect against idle self wakeups when nothing new happened, while allowing main and manual reviews."""
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        llm.chat.return_value = action("rest")
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, None) as main:
            skipped = await main._host.route("request_review", "main", {"command_id": "empty-1"})
            assert skipped == {"ok": True, "code": "NOTHING_TO_REVIEW", "data": {"sessions": 0}}
            assert llm.chat.await_count == 0
            await main.send("今天聊了串口调试", delivery_id="m1")
            await main.wait_idle()
            sent = await main._host.route("request_review", "main", {"command_id": "has-1"})
            assert sent["ok"] and sent["code"] == "REVIEW_REQUESTED"
            await main._host.workers.wait_idle("self")
            assert REVIEW in str(llm.chat.await_args.args[0])
            assert set(await SessionStore(home.runtime_sessions_root).identities()) == {"main", "self"}
            updated = await main.dreams.update(0, "用户手动补充的长期记忆")
            assert updated["ok"]
            assert (await main.dreams.source("D1"))["session"] == "user"

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_review_sources_only_include_evidence_from_current_review(tmp_path):
    async def run():
        llm = AsyncMock()
        llm.chat.side_effect = [
            action("rest"),
            action("read_experience", query="zero_hit_w987"),
            action("read_experience", session="main", query="APPLE"),
            action("update_personal_memory", version=0, content="apple"),
            action("rest"),
            action("rest"),
            action("read_experience", session="main", query="BANANA"),
            action("update_personal_memory", version=1, content="banana"),
            action("rest"),
        ]
        async with open_main_session(
            KondenHome(tmp_path),
            AssistantConfig("openai/gpt-6.1-sol", 200000, llm),
            Mock(),
        ) as main:
            for word in ["APPLE", "BANANA"]:
                await main.send(word, delivery_id=word)
                await main.wait_idle()
                await main.dreams.request(word)
                await main._host.workers.wait_idle("self")
            events = await main._host.store.journal("self").snapshot("self")
            first = next(
                e.payload.outcome.value
                for e in events
                if isinstance(e.payload, CommandOutcomeReceived)
                and e.payload.outcome.value.get("code") == "EXPERIENCE"
            )
            assert not first["data"]["records"]
            revision = await main.dreams.source("D2")
            assert [item["text"] for item in revision["excerpts"]] == ["BANANA"]
            source = await read_experience(main._host.store, main.dreams.memory, ExperienceQuery(ref="D2"))
            assert "BANANA" in str(source) and "APPLE" not in str(source)

    asyncio.run(asyncio.wait_for(run(), 25))

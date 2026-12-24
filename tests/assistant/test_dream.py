import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.experience import (
    REVIEW,
    ExperienceQuery,
    directory,
    read_experience,
)
from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.assistant.personal_memory import personal_memory_store
from konden.automation import once
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import CommandOutcomeReceived, DomainFactCommitted
from tests.assistant.test_session_commands_process import action


@pytest.mark.usefixtures("manual_self")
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
                    "rest", "read_experience", "read_personal_memory", "update_personal_memory", "send",
                    "update_soul", "schedule_once", "cancel_schedule", "read_attachment"}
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


def test_self_schedules_skips_empty_intervals_and_reviews_after_restart(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        now = datetime.now(UTC)
        monkeypatch.setattr(once, "_now_utc", lambda: now)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        calls = []

        async def chat(messages, model, tools, **kwargs):
            if "你的通信地址是 self" not in messages[0]["content"]:
                return action("rest")
            calls.append(messages)
            if len(calls) in (1, 4):
                return action("read_experience")
            if len(calls) in (2, 5):
                return action("schedule_once", delay_seconds=600, purpose="回顾")
            if len(calls) == 7:
                return action("cancel_schedule", schedule_id=second.schedule_id)
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main._host.workers.wait_idle("self")
            assert len(calls) == 3 and "dream.start" in str(calls[0])
            clock = main._host.clock
            first = clock.schedules.next_pending("self")
            now = first.due_at
            clock.changed.set()
            while (postponed := clock.schedules.next_pending("self")) == first:
                await asyncio.sleep(.02)
            assert postponed.schedule_id == first.schedule_id
            assert postponed.due_at == now + timedelta(seconds=600)
            assert len(calls) == 3
            status = await main.dreams.view()
            assert not status["running"] and status["last_wake"]["reason"] == "启动回顾"
            assert status["next_check"] == {"at": postponed.due_at.isoformat(), "purpose": "回顾"}
            skipped, = status["postponements"]
            assert skipped["checked_at"] == now.isoformat() and skipped["next_due"] == postponed.due_at.isoformat()
        async with open_main_session(home, config, None) as main:
            assert (await main.dreams.view())["postponements"] == [skipped]
            await main.send("串口调试", delivery_id="m1")
            await main.wait_idle()
            assert len(calls) == 3
            clock = main._host.clock
            now = postponed.due_at
            clock.changed.set()
            while len(calls) < 6:
                await asyncio.sleep(.02)
            await main._host.workers.wait_idle("self")
            assert once.TIME_REACHED in str(calls[3]) and "串口调试" in str(calls[4])
            second = clock.schedules.next_pending("self")
            assert second.schedule_id != first.schedule_id
            assert (await main.dreams.view())["last_wake"]["reason"] == "定时提醒"
            await main.dreams.request("manual")
            await main._host.workers.wait_idle("self")
            assert len(calls) == 8 and REVIEW in str(calls[6])
            assert clock.schedules.next_pending("self") is None
            status = await main.dreams.view()
            assert status["last_wake"]["reason"] == "手动回顾" and status["next_check"] is None
        async with open_main_session(home, config, None) as main:
            await main._host.workers.wait_idle("self")
            assert len(calls) == 9
            assert not await directory(main._host.store)
            with pytest.raises(ValueError, match="内我"):
                await main._host.route("save_routine", "self", {})
            updated = await main.dreams.update(0, "用户手动补充的长期记忆")
            assert updated["ok"]
            assert (await main.dreams.source("D1"))["session"] == "user"

    asyncio.run(asyncio.wait_for(run(), timeout=60))


def test_self_empty_postpone_caps_at_three_hours(tmp_path, monkeypatch):
    """保护 self 空档顺延上限：睡前排了 9 小时提醒，早起空档顺延不超过 3 小时，避免错过整个白天。"""
    async def run():
        home = KondenHome(tmp_path)
        now = datetime.now(UTC)
        monkeypatch.setattr(once, "_now_utc", lambda: now)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        self_calls = 0

        async def chat(messages, model, tools, **kwargs):
            nonlocal self_calls
            if "你的通信地址是 self" not in messages[0]["content"]:
                return action("rest")
            self_calls += 1
            if self_calls == 1:
                return action("read_experience")
            if self_calls == 2:
                return action("schedule_once", delay_seconds=9 * 3600, purpose="长间隔回顾")
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main._host.workers.wait_idle("self")
            clock = main._host.clock
            first = clock.schedules.next_pending("self")
            assert first is not None and first.delay_seconds == 9 * 3600
            now = first.due_at
            clock.changed.set()
            while (postponed := clock.schedules.next_pending("self")) == first:
                await asyncio.sleep(.02)
            assert postponed.due_at == now + timedelta(seconds=3 * 3600)
            assert self_calls == 3

    asyncio.run(asyncio.wait_for(run(), timeout=30))


@pytest.mark.usefixtures("manual_self")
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

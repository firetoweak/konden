import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.experience import (
    REVIEW,
    ExperienceQuery,
    directory,
    has_new_experience,
    read_experience,
)
from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.assistant.personal_memory import personal_memory_store
from konden.automation import once
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import CommandOutcomeReceived, DomainFactCommitted
from tests.assistant.test_fork import MAIN_TOOLS, assignment, result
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
                    "update_soul", "schedule_once", "cancel_schedule", "read_attachment", "delegate"}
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


@pytest.mark.usefixtures("manual_self")
def test_self_delegates_a_reusable_tool_without_generating_more_reviews(tmp_path):
    """内我的分身能交付可复用的文件，成果可查，不能给用户发信、接管订阅或自己触发下一次回顾。"""
    async def run():
        home = KondenHome(tmp_path)
        tool = home.personal_tools / "count.py"
        llm, sink = AsyncMock(), Mock()
        config = AssistantConfig("openai/test", 200000, llm)
        entered, release, reported = asyncio.Event(), asyncio.Event(), asyncio.Event()
        requests = []

        async def chat(messages, model, tools, **kwargs):
            requests.append((messages, {t["function"]["name"] for t in tools}))
            match len(requests):
                case 1:
                    return result("delegate", task="编写计数器", cwd=str(home.personal_tools))
                case 2:
                    return result("delegate", task="实现计数器", cwd=".")
                case 3:
                    entered.set()
                    await release.wait()
                    return action("load_toolset", toolset_id="builtin:edit")
                case 4:
                    return action("write_file", path=tool.name, content="print('unique-count-marker')")
                case 5:
                    return result("send", target="self", text="计数器已写好")
                case 6:
                    reported.set()
                case 7:
                    return action("read_file", path=str(tool))
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, sink) as main:
            await main.dreams.request("review")
            await entered.wait()
            host = main._host
            await host.workers.wait_idle("self")
            first, leaf = [assignment(messages)["address"] for messages, _ in requests[1:]]
            await host.workers.wait_idle(first)
            agent, = (await main.conversation())["agents"]
            assert agent["id"] == leaf and agent["name"] == "内我分身"
            assert first.startswith("self/") and leaf.rpartition("/")[0] == first
            for (messages, names), owner in zip(requests[1:], (first, leaf), strict=True):
                assert names.isdisjoint(MAIN_TOOLS) and {"send", "rest", "read_file", "load_toolset"} <= names
                assert ("delegate" in names) == (owner == first)
                assert "builtin:events" not in str(messages)
                assert (await host.route("list_subscriptions", owner, {}))["code"] == "UNKNOWN_SESSION"
                with pytest.raises(ValueError, match="只有主线"):
                    await host.route("output", owner, {})
            release.set()
            await reported.wait()
            await host.workers.wait_idle("self")
            assert "计数器已写好" in str(requests[5][0])
            assert not await has_new_experience(host.store)
            found = await read_experience(host.store, personal_memory_store(home),
                                          ExperienceQuery(query="unique-count-marker"))
            assert found["data"]["session"] == leaf
            assert tool.is_file()
        async with open_main_session(home, config, sink) as main:
            await main.send("复用计数器", delivery_id="reuse")
            await main.wait_idle()
        assert all(str(home.personal_tools) in messages[0]["content"] for messages, _ in requests)
        assert "unique-count-marker" in str(requests[-1][0])
        sink.assert_not_called()

    asyncio.run(asyncio.wait_for(run(), timeout=40))


def test_self_schedules_skips_empty_intervals_and_reviews_after_restart(tmp_path, monkeypatch):
    """保护冷启动系统直排 2h、空档静默顺延、定时唤醒自带目录及休眠无排期 3h 兜底。"""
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
            if len(calls) == 1:
                return action("schedule_once", delay_seconds=600, purpose="回顾")
            if len(calls) == 3:
                return action("cancel_schedule", schedule_id=second.schedule_id)
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main._host.workers.wait_idle("self")
            # 冷启动由系统直接排 2 小时后，不空跑唤醒模型。
            assert len(calls) == 0
            clock = main._host.clock
            first = clock.schedules.next_pending("self")
            assert first is not None and first.delay_seconds == 2 * 3600
            now = first.due_at
            clock.changed.set()
            while (postponed := clock.schedules.next_pending("self")) == first:
                await asyncio.sleep(.02)
            assert postponed.schedule_id == first.schedule_id
            assert postponed.due_at == now + timedelta(seconds=2 * 3600)
            assert len(calls) == 0
            status = await main.dreams.view()
            assert not status["running"] and status["last_wake"] is None
            assert status["next_check"] == {"at": postponed.due_at.isoformat(), "purpose": first.purpose}
            skipped, = status["postponements"]
            assert skipped["checked_at"] == now.isoformat() and skipped["next_due"] == postponed.due_at.isoformat()
        async with open_main_session(home, config, None) as main:
            assert (await main.dreams.view())["postponements"] == [skipped]
            await main.send("串口调试", delivery_id="m1")
            await main.wait_idle()
            assert len(calls) == 0
            entry, = await directory(main._host.store)
            assert not entry["counts"].get("attachments")
            clock = main._host.clock
            now = postponed.due_at
            clock.changed.set()
            while len(calls) < 2:
                await asyncio.sleep(.02)
            await main._host.workers.wait_idle("self")
            # 定时唤醒自带 new_experiences，无需先空查一次 read_experience()。
            assert once.TIME_REACHED in str(calls[0]) and "串口调试" in str(calls[0])
            assert not await directory(main._host.store)
            second = clock.schedules.next_pending("self")
            assert second.schedule_id != first.schedule_id and second.delay_seconds == 600
            assert (await main.dreams.view())["last_wake"]["reason"] == "定时提醒"
            await main.dreams.request("manual")
            await main._host.workers.wait_idle("self")
            assert len(calls) == 4 and REVIEW in str(calls[2])
            # 取消原定时并直接休眠后，系统自动补一个 3 小时兜底检查，防止永久沉睡。
            fallback = clock.schedules.next_pending("self")
            assert fallback is not None and fallback.delay_seconds == 3 * 3600
            status = await main.dreams.view()
            assert status["last_wake"]["reason"] == "手动回顾"
            assert status["next_check"] == {"at": fallback.due_at.isoformat(), "purpose": fallback.purpose}
        async with open_main_session(home, config, None) as main:
            await main._host.workers.wait_idle("self")
            assert len(calls) == 4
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
                return action("schedule_once", delay_seconds=9 * 3600, purpose="长间隔回顾")
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main.send("睡前聊一句", delivery_id="m1")
            await main.wait_idle()
            clock = main._host.clock
            initial = clock.schedules.next_pending("self")
            assert initial is not None and initial.delay_seconds == 2 * 3600
            now = initial.due_at
            clock.changed.set()
            while self_calls < 2:
                await asyncio.sleep(.02)
            await main._host.workers.wait_idle("self")
            first = clock.schedules.next_pending("self")
            assert first is not None and first.delay_seconds == 9 * 3600
            now = first.due_at
            clock.changed.set()
            while (postponed := clock.schedules.next_pending("self")) == first:
                await asyncio.sleep(.02)
            assert postponed.due_at == now + timedelta(seconds=3 * 3600)
            assert self_calls == 2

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


@pytest.mark.usefixtures("manual_self")
def test_read_experience_deduplicates_delivery_shells_without_losing_original_content(tmp_path):
    """保护无损短链路：read_experience 去除 send_message/rest 机械重复壳并支持大页读取，不丢失任何原话或工具输出。"""
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        long_reply = "核心回复内容-" + ("长正文" * 2500)
        llm.chat.side_effect = [
            action("send_message", recipient="user", text=long_reply),
            action("rest"),
        ]
        async with open_main_session(home, config, Mock()) as main:
            await main.send("请给出完整分析", delivery_id="m1")
            await main.wait_idle()
            page = await read_experience(
                main._host.store, main.dreams.memory, ExperienceQuery(session="main"), for_self=True,
            )
            assert page["ok"]
            data = page["data"]
            assert data["next"] is None
            joined = "\n".join(r["text"] for r in data["records"])
            assert joined.count(long_reply) == 1
            assert "RESTING" not in joined
            assert "USER_MESSAGE_SENT" not in joined

    asyncio.run(asyncio.wait_for(run(), 30))

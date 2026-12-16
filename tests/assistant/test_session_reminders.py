import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.automation import once
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action


class Tomorrow(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.now(tz) + timedelta(days=1)


def test_overdue_reminder_returns_to_original_topic_once(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        received = asyncio.Event()
        sink = Mock(side_effect=lambda *args: received.set() if args[2] == "checked" else None)
        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:reminders"),
            action("schedule_once", delay_seconds=3600, purpose="check report"),
            action("rest"),
            result("send_message", recipient="user", text="new"),
            result("send_message", recipient="user", text="checked"),
        ]
        async with open_main_session(home, config, sink) as main:
            await main.send("report", delivery_id="old")
            await main.wait_idle()
            assert "SCHEDULED" in str(llm.chat.await_args.args[0])
            await main.send("other", delivery_id="other")
            await main.wait_idle()
        monkeypatch.setattr(once, "datetime", Tomorrow)
        async with open_main_session(home, config, sink) as main:
            await received.wait()
            await main.wait_idle()
            assert once.TIME_REACHED in str(llm.chat.await_args.args[0])
        async with open_main_session(home, config, sink) as main:
            await main.wait_idle()
            original, newer, reply = (await main.conversation())["messages"].values()
            update, = original["updates"]
            assert update["text"] == "checked"
            assert newer["text"] == "other" and reply["text"] == "new"
            assert llm.chat.await_count == 5
        assert once.OneShotSchedules(home.state_root / "automation.sqlite").next_pending() is None

    asyncio.run(asyncio.wait_for(run(), 30))


def test_cancelled_reminder_stays_cancelled_across_restart(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:reminders"),
            action("schedule_once", delay_seconds=3600, purpose="check"),
            action("rest"),
        ]
        async with open_main_session(home, config, None) as main:
            await main.send("check later", delivery_id="check")
            await main.wait_idle()
            schedules = once.OneShotSchedules(home.state_root / "automation.sqlite")
            schedule = schedules.next_pending()
            llm.chat.side_effect = [action("cancel_schedule", schedule_id=schedule.schedule_id), action("rest")]
            await main.send("cancel", delivery_id="cancel")
            await main.wait_idle()
            assert "CANCELLED" in str(llm.chat.await_args.args[0])
        monkeypatch.setattr(once, "datetime", Tomorrow)
        async with open_main_session(home, config, None) as main:
            await main.wait_idle()
            assert schedules.next_pending() is None
            assert llm.chat.await_count == 5

    asyncio.run(run())


@pytest.mark.parametrize("stop", [True, False])
def test_only_natural_rest_allows_a_child_reminder_to_wake_it(tmp_path, monkeypatch, stop):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        sleeping = asyncio.Event()
        child = []
        parent = [result("fork", task="observe")]

        async def chat(messages, model, tools, **kwargs):
            if origin := assignment(messages):
                child.append(origin["address"])
                if len(child) == 1:
                    return action("load_toolset", toolset_id="builtin:reminders")
                if len(child) == 2:
                    return action("schedule_once", delay_seconds=3600, purpose="observe")
                sleeping.set()
                return action("rest")
            return parent.pop(0)

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main.send("start", delivery_id="start")
            await sleeping.wait()
            await main.wait_idle()
            if stop:
                parent.extend([action("rest", target=child[0]), action("rest")])
                await main.send("stop", delivery_id="stop")
                await main.wait_idle()
        schedules = once.OneShotSchedules(home.state_root / "automation.sqlite")
        assert schedules.next_pending().session_id == child[0]
        sleeping.clear()
        monkeypatch.setattr(once, "datetime", Tomorrow)
        async with open_main_session(home, config, None):
            while schedules.next_pending() is not None:
                await asyncio.sleep(.01)
            if not stop:
                await sleeping.wait()
        events, _ = await SessionStore(home.runtime_sessions_root).projected(child[0])
        reminders = [e for e in events if isinstance(e.payload, DomainFactCommitted)
                     and e.payload.fact_type == once.TIME_REACHED]
        assert len(reminders) == (0 if stop else 1)
        if reminders:
            data = reminders[0].payload.data
            assert data["purpose"] == "observe"
            assert datetime.fromisoformat(data["fired_at"]) > datetime.fromisoformat(data["planned_at"])

    asyncio.run(asyncio.wait_for(run(), 30))

import asyncio
from contextlib import closing
from dataclasses import replace
import json
import shutil
import sqlite3
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.context.projection import SYSTEM_EVENT_TAG, unwrap_xml
from konden.assistant.conversation import Page
from konden.assistant.host.data_root import DataRootInUse
from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import FIRST_VISIT_NOTICE, MAIN_SESSION_ID, open_main_session
from konden.assistant.model_trace import SqliteModelTraceGateway
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action

pytestmark = pytest.mark.usefixtures("manual_self")


def reply(text):
    return LLMCallResult(
        LLMResponse(calls=(
            ToolCall("reply", "send_message", json.dumps({"recipient": "user", "text": text})),
            ToolCall("pause", "rest", "{}"),
        )),
        LLMUsage(input_tokens=100, output_tokens=10),
    )


def test_first_visit_is_one_real_reply_across_tabs_and_restart(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        config.llm.chat.side_effect = [reply("今天想从哪儿聊起？"), reply("好呀")]
        async with open_main_session(home, config, Mock()) as main:
            space = (await main.conversation())["space"]
            await asyncio.gather(main.greet(space), main.greet(space))
            await main.wait_idle()
            config.llm.chat.assert_awaited_once()
            messages = config.llm.chat.await_args.args[0]
            visit, = (m["content"] for m in messages if "第一次见面" in m["content"])
            assert json.loads(unwrap_xml(visit, SYSTEM_EVENT_TAG))["data"] == {"notice": FIRST_VISIT_NOTICE}
            view = await main.conversation()
            first, = view["messages"].values()
            assert not first["user"] and first["text"] == "今天想从哪儿聊起？"
        async with open_main_session(home, config, Mock()) as main:
            await main.greet(space)
            await main.send("聊聊旅行", delivery_id="trip")
            await main.wait_idle()
            view = await main.conversation()
            assert list(view["messages"].values())[1]["parent"] == first["id"]
            assert config.llm.chat.await_count == 2

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_topic_changes_and_restart_preserve_one_history_and_deduplicate_input(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        sink = Mock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        config.llm.chat.side_effect = [reply("记住了"), reply("周五"), reply("青柠")]
        async with open_main_session(home, config, sink) as main:
            await main.wait_idle()
            config.llm.chat.assert_not_awaited()
            await main.send("先记住青柠", delivery_id="first")
            await main.greet((await main.conversation())["space"])
            await main.wait_idle()
            await main.send("换个话题，哪天开会？", delivery_id="meeting")
            await main.wait_idle()
            assert config.llm.chat.await_count == 2

        async with open_main_session(home, config, sink) as main:
            await main.send("换个话题，哪天开会？", delivery_id="meeting")
            await main.wait_idle()
            assert config.llm.chat.await_count == 2
            await main.send("回到水果", delivery_id="back")
            await main.wait_idle()
            assert config.llm.chat.await_count == 3
            messages = str(config.llm.chat.await_args.args[0])
            assert messages.index("先记住青柠") < messages.index("哪天开会") < messages.index("回到水果")
        assert [call.args[2] for call in sink.call_args_list] == ["记住了", "周五", "青柠"]
        assert set(await SessionStore(home.runtime_sessions_root).identities()) == {MAIN_SESSION_ID, "self"}

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_independent_main_sessions_do_not_share_cache_identity_on_one_connection(tmp_path):
    async def run():
        config = AssistantConfig("openai-chatgpt/gpt-6.3-astra", 200000, AsyncMock())
        config.llm.chat.return_value = reply("收到")
        for name in ("first", "second"):
            async with open_main_session(KondenHome(tmp_path / name), config, Mock()) as main:
                await main.send("你好", delivery_id="hello")
                await main.wait_idle()
        first, second = config.llm.chat.await_args_list
        assert first.kwargs["session_id"] != second.kwargs["session_id"]

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_copied_home_continues_history_and_writes_only_in_the_copy(tmp_path):
    async def run():
        source = KondenHome(tmp_path / "source")
        copy = KondenHome(tmp_path / "copy")
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        config.llm.chat.side_effect = [
            reply("原来的答复"), action("load_toolset", toolset_id="builtin:edit"),
            action("write_file", path="note.txt", content="副本"), reply("已写入"),
        ]
        async with open_main_session(source, config, Mock()) as main:
            await main.send("记下这件事", delivery_id="before")
            await main.wait_idle()
        shutil.copytree(source.root, copy.root)
        async with open_main_session(copy, config, Mock(), workspace=copy.root / "workspace") as main:
            assert await main.workspace_directory() == copy.root / "workspace"
            await main.send("继续", delivery_id="after")
            await main.wait_idle()
            assert "原来的答复" in str(config.llm.chat.await_args_list[1].args[0])
        assert (copy.root / "workspace/note.txt").read_text(encoding="utf-8") == "副本"
        assert not (source.root / "workspace/note.txt").exists()

    asyncio.run(asyncio.wait_for(run(), 30))


def test_reopen_uses_committed_directory_and_rejects_a_second_owner(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        store = SessionStore(home.runtime_sessions_root)
        directory = tmp_path / "chosen"
        directory.mkdir()
        await store.create(MAIN_SESSION_ID, directory=directory)
        async with open_main_session(home, config, Mock()):
            with pytest.raises(DataRootInUse):
                async with open_main_session(home, config, Mock()):
                    pytest.fail("two owners")
        directory.rename(tmp_path / "moved")
        with pytest.raises(NotADirectoryError):
            async with open_main_session(home, config, Mock()):
                pytest.fail("lost workspace replaced")
        assert not (home.root / "workspace").exists()

    asyncio.run(run())


def test_reply_lost_after_commit_reuses_output_id_without_another_decision(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        config.llm.chat.side_effect = [reply("已收到")]
        disconnected = Mock(side_effect=ConnectionError("lost acknowledgement"))
        with pytest.raises(ConnectionError, match="lost acknowledgement"):
            async with open_main_session(home, config, disconnected) as original:
                await original.send("确认一下", delivery_id="request")
                await original.wait_idle()

        recovered = Mock()
        async with open_main_session(home, config, recovered) as current:
            with pytest.raises(RuntimeError, match="closed"):
                await original.send("旧入口", delivery_id="stale")
            await current.wait_idle()
        disconnected.assert_called_once()
        recovered.assert_called_once_with(*disconnected.call_args.args)
        config.llm.chat.assert_awaited_once()

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_shutdown_during_decision_resumes_committed_input_without_resending(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        entered = asyncio.Event()

        async def blocked(*args, **kwargs):
            entered.set()
            await asyncio.Future()

        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        config.llm.chat.side_effect = blocked
        sink = Mock()
        async with open_main_session(home, config, sink) as main:
            await main.send("待办提醒", delivery_id="pending")
            await entered.wait()
        sink.assert_not_called()

        config.llm.chat.side_effect = [reply("继续处理")]
        async with open_main_session(home, config, sink) as resumed:
            await resumed.wait_idle()
        assert "待办提醒" in str(config.llm.chat.await_args.args[0])
        sink.assert_called_once()
        assert sink.call_args.args[2] == "继续处理"

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_new_input_preempts_but_replay_and_late_reply_cannot_change_the_decision(tmp_path):
    async def run():
        started = asyncio.Event()
        cancelled = asyncio.Event()
        sink = Mock()

        async def chat(messages, *args, **kwargs):
            if not started.is_set():
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancelled.set()
                    return reply("失效的回答")
            assert "先查账" in str(messages) and "先回答新问题" in str(messages)
            return reply("收到新问题")

        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        config.llm.chat.side_effect = chat
        async with open_main_session(KondenHome(tmp_path), config, sink) as main:
            await main.send("先查账", delivery_id="audit")
            await started.wait()
            await main.send("先查账", delivery_id="audit")
            assert not cancelled.is_set()
            await main.send("先回答新问题", delivery_id="new")
            await main.wait_idle()
            assert cancelled.is_set()
            assert config.llm.chat.await_count == 2
            assert [call.args[2] for call in sink.call_args_list] == ["收到新问题"]

    asyncio.run(asyncio.wait_for(run(), timeout=10))


def test_repeated_urgent_facts_cancel_inflight_reasoning_without_becoming_user_input(tmp_path):
    async def run():
        started = asyncio.Queue()
        sink = Mock()
        llm = AsyncMock()

        async def chat(messages, *args, **kwargs):
            if llm.chat.await_count <= 2:
                started.put_nowait(True)
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    return reply("过期")
            assert all(text in str(messages) for text in ("原请求", "紧急一", "紧急二"))
            return reply("已核对")

        llm.chat.side_effect = chat
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, sink) as main:
            await main.send("原请求", delivery_id="initial")
            for text in ("紧急一", "紧急二"):
                await started.get()
                for _ in range(2):
                    await main._host.fact("main", "event.received", {"source": "chat", "delivery": "user", "text": text},
                                          source="events", delivery_id=text, requests_decision=True, urgent=True)
            await main.wait_idle()
            assert llm.chat.await_count == 3
            assert [call.args[2] for call in sink.call_args_list] == ["已核对"]
            events = await main._host.store.journal("main").snapshot("main")
            assert [e.payload.fact_type for e in events if getattr(e.payload, "urgent", False)] == [
                "event.received", "event.received"]

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_background_completion_waits_for_current_reasoning_without_preemption(tmp_path):
    async def run():
        thinking, resume = asyncio.Event(), asyncio.Event()
        sink = Mock()
        llm = AsyncMock()

        async def chat(messages, *args, **kwargs):
            if llm.chat.await_count == 1:
                thinking.set()
                await resume.wait()
                return reply("先答这件")
            assert "后台输出" in str(messages)
            return reply("后台也好了")

        llm.chat.side_effect = chat
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, sink) as main:
            await main.send("原请求", delivery_id="initial")
            await thinking.wait()
            for _ in range(2):
                await main._host.command_finished("main", "background", "finished", {
                    "command_id": "background", "state": "completed", "exit_code": 0, "stdout": "后台输出"})
            resume.set()
            await main.wait_idle()
            assert [call.args[2] for call in sink.call_args_list] == ["先答这件", "后台也好了"]
            assert llm.chat.await_count == 2
            assert main._host.inbox.list_pending("main") == []

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_input_between_freeze_and_claim_rebuilds_before_calling_model(tmp_path, monkeypatch):
    from konden.runtime import AgentRuntime, ModelDecision, SqliteJournal

    async def run():
        frozen = asyncio.Event()
        resume = asyncio.Event()
        acquire = SqliteJournal.acquire_step

        async def paused(self, *args, **kwargs):
            frozen.set()
            await resume.wait()
            return await acquire(self, *args, **kwargs)

        monkeypatch.setattr(SqliteJournal, "acquire_step", paused)
        model = AsyncMock()
        model.decide.return_value = ModelDecision("都收到了")
        runtime = AgentRuntime(SqliteJournal(tmp_path / "test.db"), model, {}, preempt_on_user_message=True)
        await runtime.create_session("main")
        await runtime.receive_user_message("main", "原始要求", delivery_id="first")
        advancing = asyncio.create_task(runtime.advance("main"))
        await frozen.wait()
        await runtime.receive_user_message("main", "补充要求", delivery_id="second")
        resume.set()
        assert (await advancing).step is None
        await runtime.advance("main")
        model.decide.assert_awaited_once()
        frame = model.decide.await_args.args[0]
        assert [e.payload.content for e in frame.trigger_events] == ["原始要求", "补充要求"]

    asyncio.run(asyncio.wait_for(run(), timeout=10))


def test_urgent_delivery_fences_old_commit_even_before_worker_gets_cancel_signal(tmp_path):
    from konden.runtime import AgentRuntime, ModelDecision, SqliteJournal

    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def decide(frame):
            entered.set()
            await release.wait()
            return ModelDecision("旧判断")

        path = tmp_path / "shared.db"
        model = AsyncMock()
        model.decide.side_effect = decide
        worker = AgentRuntime(SqliteJournal(path), model, {})
        host = AgentRuntime(SqliteJournal(path), None, {})
        await worker.create_session("main")
        await worker.receive_user_message("main", "原问题", delivery_id="user")
        advancing = asyncio.create_task(worker.advance("main"))
        await entered.wait()
        await host.receive_domain_fact("main", "session.message", {"text": "更新"},
                                       source="self", delivery_id="urgent", urgent=True, requests_decision=True)
        release.set()
        assert (await advancing).step is None
        await worker.advance("main")
        assert len(model.decide.await_args.args[0].trigger_events) == 2

    asyncio.run(asyncio.wait_for(run(), timeout=10))


def test_delegate_report_does_not_steal_new_user_topic(tmp_path):
    async def run():
        started = asyncio.Event()
        unblock = asyncio.Event()
        report_sent = asyncio.Event()
        llm = AsyncMock()

        async def chat(messages, *a, **kw):
            if assignment(messages):
                started.set()
                await unblock.wait()
                report_sent.set()
                return result("send", target="main", text="FROM_A")
            if "USER_B" not in str(messages):
                return result("delegate", task="watch_A")
            if not unblock.is_set():
                unblock.set()
                await report_sent.wait()
                return reply("REPLY_B")
            assert "FROM_A" in str(messages)
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(
            KondenHome(tmp_path),
            AssistantConfig("openai/gpt-6.1-sol", 200000, llm),
            Mock(),
        ) as main:
            await main.send("USER_A", delivery_id="a")
            await started.wait()
            await main.wait_idle()
            topic = (await main.conversation())["active"]
            await main.send("USER_B", delivery_id="b", new_conversation=True)
            await main.wait_idle()
            previous = await main.conversation(page=Page(topic=topic))
            assert [m["text"] for m in previous["messages"].values()] == ["USER_A"]
            current = await main.conversation()
            assert [m["text"] for m in current["messages"].values()] == [
                "USER_B",
                "REPLY_B",
            ]

    asyncio.run(asyncio.wait_for(run(), 30))


def test_large_extensions_survive_restart_without_trace_archive(tmp_path):
    """A large provider item must not prevent delivery or require trace history to resume."""
    async def run():
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai-chatgpt/gpt-6.3-astra", 200000, AsyncMock())
        sink = Mock()
        output = [{"type": "reasoning", "encrypted_content": "opaque" * 31000}]
        first = reply("已交付")
        response = replace(first.response, message_extensions={"responses_output": output})
        config.llm.chat.side_effect = [replace(first, response=response), reply("已恢复")]
        async with open_main_session(home, config, sink) as main:
            await main.send("第一次", delivery_id="one")
            await main.wait_idle()
        assert [call.args[2] for call in sink.call_args_list] == ["已交付"]
        journal = SessionStore(home.runtime_sessions_root).require(MAIN_SESSION_ID)
        with closing(sqlite3.connect(journal)) as db:
            payload, refs = db.execute(
                "SELECT payload_json, artifact_refs_json FROM events WHERE event_type='step.committed'"
            ).fetchone()
        assert "opaque" not in payload
        archive = SqliteModelTraceGateway(home.runtime_sessions_root).existing_session(MAIN_SESSION_ID)
        assert archive.load_response(json.loads(refs)[0])["message_extensions"] == response.message_extensions
        (journal.parent / "model_trace.sqlite").rename(journal.parent / "detached.sqlite")
        async with open_main_session(home, config, sink) as main:
            await main.send("继续", delivery_id="two")
            await main.wait_idle()
        assert [call.args[2] for call in sink.call_args_list] == ["已交付", "已恢复"]
        previous, = (m for m in config.llm.chat.await_args.args[0] if m["role"] == "assistant")
        assert previous["responses_output"] == output

    asyncio.run(asyncio.wait_for(run(), timeout=40))

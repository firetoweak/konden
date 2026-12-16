import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.llm.api import (
    LLMCallResult,
    LLMResponse,
    LLMTransientError,
    LLMUsage,
    ToolCall,
)
from konden.paths import KondenHome
from konden.runtime import (
    CommandOutcomeReceived,
    CommandPhase,
    DomainFactCommitted,
    SqliteJournal,
)


def result(name, **arguments):
    return LLMCallResult(LLMResponse(calls=(
        ToolCall("act", name, json.dumps(arguments, ensure_ascii=False)),
        ToolCall("pause", "rest", "{}"),
    )), LLMUsage(input_tokens=100, output_tokens=20))


def test_fork_copies_only_request_while_main_remains_available(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        entered, release, reported = asyncio.Event(), asyncio.Event(), asyncio.Event()
        sink = Mock(side_effect=lambda *args: reported.set() if args[2] == "回收" else None)
        parent_requests, children = [], []

        async def chat(messages, model, tools, **kwargs):
            names = {tool["function"]["name"] for tool in tools}
            if "send_message" not in names:
                children.append((messages, names))
                entered.set()
                await release.wait()
                return result("send", target="main", text="研究结果")
            parent_requests.append(messages)
            if len(parent_requests) == 1:
                return result("fork", task="研究青柠")
            return result("send_message", recipient="user",
                          text="回收" if "研究结果" in str(messages) else "先回答人")

        llm.chat.side_effect = chat
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, sink) as main:
            await main.send("并行研究", delivery_id="start")
            await main.wait_idle()
            await entered.wait()
            await main.send("切到新话题", delivery_id="next")
            await main.wait_idle()
            assert sink.call_args.args[2] == "先回答人"
            release.set()
            await reported.wait()
            await main.wait_idle()
        assert [call.args[0] for call in sink.call_args_list] == ["main", "main"]
        assert len(children) == 1
        inherited, names = children[0]
        assert inherited[:len(parent_requests[0])] == parent_requests[0]
        assert "切到新话题" not in str(inherited)
        assert "研究青柠" in str(inherited)
        assert "ask_user" not in names
        assert {"fork", "send", "rest"} <= names
        assert len(await SessionStore(home.runtime_sessions_root).identities()) == 2

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_three_levels_route_results_via_parent_and_reopen_sleeping_child(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        store = SessionStore(home.runtime_sessions_root)
        llm = AsyncMock()
        finished = asyncio.Event()
        sink = Mock(side_effect=lambda *args: finished.set())
        assignments = []
        observed = []
        phase = 0

        async def chat(messages, model, tools, **kwargs):
            names = {tool["function"]["name"] for tool in tools}
            observed.append(names)
            if "send_message" in names:
                if len(observed) == 1:
                    return result("fork", task="拆解")
                if "再次唤醒" in str(messages) and "已续上" not in str(messages):
                    return result("send", target=assignments[0]["address"], text="继续之前的事")
                return result("send_message", recipient="user", text="完成")
            facts = [json.loads(m["content"]) for m in messages if m["role"] == "user"
                     and isinstance(m["content"], str) and m["content"].startswith('{"fact": "session.')]
            origin = next(f["data"] for f in reversed(facts) if f["fact"] == "session.fork")
            if facts[-1]["fact"] == "session.fork":
                assignments.append(origin)
                if origin["task"] == "拆解":
                    return result("fork", task="核对")
                return result("send", target=origin["parent"], text="核对完毕")
            return result("send", target=origin["parent"], text="已续上" if phase else "已核对")

        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        llm.chat.side_effect = chat
        async with open_main_session(home, config, sink) as main:
            await main.send("开始", delivery_id="first")
            await finished.wait()
            await main.wait_idle()
        assert len(assignments) == 2
        assert assignments[1]["parent"] == assignments[0]["address"]
        directories = {Path(item["directory"]) for item in assignments}
        assert len(directories) == 2
        assert all(path.is_dir() and not path.is_relative_to(home.root / "workspace") for path in directories)
        assert "fork" in observed[1] and "fork" not in observed[2]
        assert "send_message" not in observed[2] and "ask_user" not in observed[2]
        assert len(await store.identities()) == 3
        phase = 1
        finished.clear()
        async with open_main_session(home, config, sink) as main:
            await main.send("再次唤醒", delivery_id="next")
            await finished.wait()
            await main.wait_idle()
        assert len(await store.identities()) == 3
        assert "已续上" in str(llm.chat.await_args.args[0])
        assert [c.args[0] for c in sink.call_args_list] == ["main", "main"]

    asyncio.run(asyncio.wait_for(run(), timeout=40))


def test_recovery_reuses_created_child_and_accepted_message_after_lost_acknowledgements(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        llm.chat.side_effect = [result("fork", task="核对"), result("send", target="main", text="已核对"),
                                result("send_message", recipient="user", text="完成")]
        accepted = asyncio.Event()
        pending = {"FORKED", "MESSAGE_ACCEPTED"}
        record = SqliteJournal.record_attempt_fact

        async def lose_ack(journal, draft):
            if isinstance(draft.payload, CommandOutcomeReceived):
                value = draft.payload.outcome.value
                if value and value.get("code") in pending:
                    pending.remove(value["code"])
                    if not pending:
                        accepted.set()
                    await asyncio.Future()
            return await record(journal, draft)

        sink = Mock()
        with monkeypatch.context() as patch:
            patch.setattr(SqliteJournal, "record_attempt_fact", lose_ack)
            async with open_main_session(home, config, sink) as main:
                await main.send("开始", delivery_id="start")
                await accepted.wait()
        async with open_main_session(home, config, sink) as main:
            await main.wait_idle()
        store = SessionStore(home.runtime_sessions_root)
        identities = await store.identities()
        assert len(identities) == 2
        events, _ = await store.projected("main")
        assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "session.message"
                   for e in events) == 1
        for identity in identities:
            _, state = await store.projected(identity)
            assert all(c.phase is CommandPhase.TERMINAL for c in state.commands)
        assert llm.chat.await_count == 3
        sink.assert_called_once()

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_child_model_failure_wakes_parent_without_sending_an_error_to_the_user(tmp_path):
    async def run():
        llm = AsyncMock()
        llm.chat.side_effect = [result("fork", task="检查"), LLMTransientError("provider timeout"),
                                result("send_message", recipient="user", text="稍后重试")]
        done = asyncio.Event()
        sink = Mock(side_effect=lambda *_: done.set())
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, sink) as main:
            await main.send("开始", delivery_id="first")
            await done.wait()
            await main.wait_idle()
        assert "session.failure" in str(llm.chat.await_args.args[0])
        sink.assert_called_once()
        assert sink.call_args.args[2] == "稍后重试"

    asyncio.run(asyncio.wait_for(run(), timeout=30))

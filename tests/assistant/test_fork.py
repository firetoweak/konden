import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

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


def assignment(messages):
    return next((json.loads(m["content"])["data"] for m in reversed(messages)
                 if m["role"] == "user" and isinstance(m["content"], str)
                 and m["content"].startswith('{"fact": "session.fork"')), None)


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
        thinking, interrupted = asyncio.Event(), asyncio.Event()

        async def chat(messages, model, tools, **kwargs):
            names = {tool["function"]["name"] for tool in tools}
            if assignment(messages):
                children.append((messages, names))
                entered.set()
                await release.wait()
                return result("send", target="main", text="研究结果")
            parent_requests.append(messages)
            if len(parent_requests) == 1:
                return result("fork", task="研究青柠")
            if len(parent_requests) == 2:
                thinking.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    interrupted.set()
                    raise
            return result("send_message", recipient="user",
                          text="回收" if "研究结果" in str(messages) else "先回答人")

        llm.chat.side_effect = chat
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, sink) as main:
            await main.send("并行研究", delivery_id="start")
            await main.wait_idle()
            await entered.wait()
            await main.send("继续思考", delivery_id="think")
            await thinking.wait()
            await main.send("切到新话题", delivery_id="next")
            await main.wait_idle()
            assert interrupted.is_set()
            assert sink.call_args.args[2] == "先回答人"
            release.set()
            await reported.wait()
            await main.wait_idle()
            view = await main.conversation()
            assert view["messages"][view["head"]]["text"] == "先回答人"
            assert next(iter(view["messages"].values()))["updates"] == [{"text": "回收", "attachments": []}]
        assert [call.args[0] for call in sink.call_args_list] == ["main", "main"]
        assert len(children) == 1
        inherited, names = children[0]
        assert inherited[:len(parent_requests[0])] == parent_requests[0]
        assert "切到新话题" not in str(inherited)
        assert "研究青柠" in str(inherited)
        assert {"ask_user", "send_message", "fork", "send", "rest"} <= names
        assert "都只用 send 发给 main" in assignment(inherited)["instruction"]
        assert all(c.kwargs["tools"] == llm.chat.await_args_list[0].kwargs["tools"] for c in llm.chat.await_args_list)
        assert len(await SessionStore(home.runtime_sessions_root).identities()) == 2

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_three_levels_share_tools_but_fourth_is_rejected_and_sleeping_child_reopens(tmp_path):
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
            if not assignment(messages):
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
                return LLMCallResult(LLMResponse(calls=(
                    ToolCall("limit", "fork", '{"task":"越级委派"}'),
                    ToolCall("report", "send", '{"target":"main","text":"已核对"}'),
                    ToolCall("sleep", "rest", "{}"),
                )), LLMUsage(input_tokens=100, output_tokens=20))
            return result("send", target=origin["parent"], text="已续上" if phase else "已核对")

        config = AssistantConfig("openai-chatgpt/gpt-6.3-astra", 200000, llm)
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
        assert observed[0] == observed[1] == observed[2]
        _, state = await store.projected(assignments[1]["address"])
        rejected = next(c for c in state.commands if c.command.effect.name == "fork")
        assert rejected.outcome.value["code"] == "FORK_DEPTH_LIMIT"
        assert len(await store.identities()) == 3
        phase = 1
        finished.clear()
        async with open_main_session(home, config, sink) as main:
            await main.send("再次唤醒", delivery_id="next")
            await finished.wait()
            await main.wait_idle()
        assert len(await store.identities()) == 3
        assert "已续上" in str(llm.chat.await_args.args[0])
        cache_ids = {call.kwargs["session_id"] for call in llm.chat.await_args_list}
        assert len(cache_ids) == 1 and all(cache_ids)
        assert [c.args[0] for c in sink.call_args_list] == ["main", "main"]

    asyncio.run(asyncio.wait_for(run(), timeout=40))


def test_recovery_reuses_created_child_and_accepted_message_after_lost_acknowledgements(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        source = None

        async def chat(messages, model, tools, **kwargs):
            nonlocal source
            if origin := assignment(messages):
                source = Path(origin["directory"]) / "proof.txt"
                source.write_bytes(b"proof")
                return result("send", target="main", text="已核对", path="proof.txt")
            if llm.chat.await_count == 1:
                return result("fork", task="核对")
            return result("send_message", recipient="user", text="完成")

        llm.chat.side_effect = chat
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
        source.unlink()
        async with open_main_session(home, config, sink) as main:
            await main.wait_idle()
        store = SessionStore(home.runtime_sessions_root)
        identities = await store.identities()
        assert len(identities) == 2
        events, _ = await store.projected("main")
        assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "session.message"
                   for e in events) == 1
        for identity in identities:
            history, state = await store.projected(identity)
            assert all(c.phase is CommandPhase.TERMINAL for c in state.commands)
            if identity != "main":
                assert any(isinstance(e.payload, CommandOutcomeReceived) and e.payload.outcome.value
                           and e.payload.outcome.value.get("code") == "MESSAGE_ACCEPTED" for e in history)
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


def test_fork_inherits_tool_activation_at_decision_and_can_reach_user(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        reply = asyncio.Event()
        sink = Mock(side_effect=lambda *_: reply.set())
        llm.chat.side_effect = [
            LLMCallResult(LLMResponse(calls=(
                ToolCall("search", "load_toolset", '{"toolset_id":"builtin:search"}'),
                ToolCall("manage", "load_management_tools", '{"domain":"cli"}'),
            )), LLMUsage(input_tokens=100, output_tokens=20)),
            result("fork", task="搜索"),
            # Deliberately violate the reporting instruction to verify this is a real binding.
            result("send_message", recipient="user", text="直达测试"),
        ]
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, sink) as main:
            await main.send("开始", delivery_id="start")
            await reply.wait()
            await main.wait_idle()
            view = await main.conversation()
            assert view["messages"][view["head"]]["text"] == "直达测试"
        first, parent, child = llm.chat.await_args_list

        def names(c):
            return {s["function"]["name"] for s in c.kwargs["tools"]}

        assert {"glob", "grep"} < names(parent) - names(first)
        assert parent.kwargs["tools"] == child.kwargs["tools"]
        assert child.args[0][:len(parent.args[0])] == parent.args[0]
        sink.assert_called_once()
        assert sink.call_args.args[0] == assignment(child.args[0])["address"]
        assert sink.call_args.args[2] == "直达测试"

    asyncio.run(asyncio.wait_for(run(), timeout=30))


@pytest.mark.parametrize("crash", [False, True])
def test_parent_rest_stops_subtree_and_new_message_reopens_only_its_recipient(tmp_path, monkeypatch, crash):
    async def run():
        home = KondenHome(tmp_path)
        llm, sink = AsyncMock(), Mock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        started, cancelled, reported = asyncio.Event(), asyncio.Event(), asyncio.Event()
        addresses, parent_calls, resumed = [], [], []
        partial, first_stopped = asyncio.Event(), asyncio.Event()
        accept = SqliteJournal.accept_delivery

        async def pause_at_grandchild(journal, draft, **kwargs):
            if (isinstance(draft.payload, DomainFactCommitted)
                    and draft.payload.fact_type == "runtime.turn_stopped"):
                if draft.session_id == addresses[-1]:
                    await first_stopped.wait()
                    partial.set()
                    await asyncio.Future()
                receipt = await accept(journal, draft, **kwargs)
                first_stopped.set()
                return receipt
            return await accept(journal, draft, **kwargs)

        async def chat(messages, model, tools, **kwargs):
            origin = assignment(messages)
            if origin is None:
                parent_calls.append(messages)
                if len(parent_calls) == 1:
                    return result("fork", task="核对账本")
                if len(parent_calls) == 2:
                    return LLMCallResult(LLMResponse(calls=(ToolCall(
                        "invalid", "rest", json.dumps({"target": addresses[-1]})
                    ),)), LLMUsage(input_tokens=100, output_tokens=10))
                if len(parent_calls) == 3:
                    assert "NOT_DIRECT_CHILD" in str(messages)
                    assert not cancelled.is_set()
                    return LLMCallResult(LLMResponse(calls=(ToolCall(
                        "stop", "rest", json.dumps({"target": addresses[0], "reason": "账本有误"})
                    ),)), LLMUsage(input_tokens=100, output_tokens=10))
                if len(parent_calls) == 4:
                    return result("send_message", recipient="user", text="已叫停")
                if len(parent_calls) == 5:
                    return result("send", target=addresses[0], text="上次做到哪里？")
                reported.set()
                return result("send_message", recipient="user", text="已汇报")
            if origin["address"] not in addresses:
                addresses.append(origin["address"])
                if len(addresses) == 1:
                    return result("fork", task="查明差额")
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
            resumed.append((origin["address"], str(messages)))
            return result("send", target="main", text="已主动叫停，未继续核对")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, sink) as main:
            await main.send("开始对账", delivery_id="start")
            await started.wait()
            await main.wait_idle()
            assert len(parent_calls) == 1
            if crash:
                monkeypatch.setattr(SqliteJournal, "accept_delivery", pause_at_grandchild)
            await main.send("停下", delivery_id="stop")
            if crash:
                await partial.wait()
            else:
                await main.wait_idle()
                assert cancelled.is_set()
        monkeypatch.setattr(SqliteJournal, "accept_delivery", accept)
        async with open_main_session(home, config, sink) as main:
            await main.wait_idle()
            assert "SUBTREE_STOPPED" in str(parent_calls[3])
            assert [c.args[2] for c in sink.call_args_list] == ["已叫停"]
        store = SessionStore(home.runtime_sessions_root)
        for address in addresses:
            events, state = await store.projected(address)
            stops = [e.payload.data for e in events if isinstance(e.payload, DomainFactCommitted)
                     and e.payload.fact_type == "runtime.turn_stopped"]
            assert len(stops) == 1 and stops[0]["reason"] == "账本有误"
            assert not state.next_trigger_event_ids
        async with open_main_session(home, config, sink) as main:
            await main.send("只问进展", delivery_id="status")
            await reported.wait()
            await main.wait_idle()
        assert len(resumed) == 1
        assert resumed[0][0] == addresses[0]
        assert "账本有误" in resumed[0][1] and "上次做到哪里" in resumed[0][1]

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_explicit_project_is_pinned_and_fork_never_creates_or_escapes_it(tmp_path):
    async def run():
        project = tmp_path / "project"
        module = project / "module"
        module.mkdir(parents=True)
        (project / "file").touch()
        home = KondenHome(tmp_path / "home")
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        attempts = iter(["missing", "file", "..", ".", "module"])
        children = []

        async def chat(messages, model, tools, **kwargs):
            origin = assignment(messages)
            if origin:
                children.append(Path(origin["directory"]))
                return LLMCallResult(LLMResponse(calls=(ToolCall("stop", "rest", "{}"),)),
                                     LLMUsage(input_tokens=100, output_tokens=10))
            return result("fork", task="read", cwd=next(attempts))

        llm.chat.side_effect = chat
        async with open_main_session(home, config, Mock(), workspace=project) as main:
            for index, code in enumerate(("CWD_NOT_FOUND", "CWD_NOT_A_DIRECTORY", "PATH_OUTSIDE_WORKSPACE_VIEW")):
                await main.send("reject", delivery_id=str(index))
                await main.wait_idle()
                events = await SessionStore(home.runtime_sessions_root).journal("main").snapshot("main")
                assert code in str([e.payload.outcome.value for e in events if isinstance(e.payload, CommandOutcomeReceived)])
            assert not children
            for index in range(2):
                await main.send("share", delivery_id=f"share-{index}")
                await main.wait_idle()
                while len(children) <= index:
                    await asyncio.sleep(.02)
        assert children == [project.resolve(), module.resolve()]
        async with open_main_session(home, config, Mock()):
            pass
        with pytest.raises(ValueError, match="已绑定"):
            async with open_main_session(home, config, Mock(), workspace=module):
                pytest.fail("rebound")
        assert sorted(p.name for p in project.iterdir()) == ["file", "module"]
        assert not list(module.iterdir())

    asyncio.run(asyncio.wait_for(run(), 40))

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant import history_tools
from konden.assistant.context.memory import (
    PERSONAL_MEMORY,
    SOUL,
    SOUL_TAG,
    memory_observations,
)
from konden.assistant.context.projection import SYSTEM_EVENT_TAG, unwrap_xml
from konden.assistant.conversation import Page
from konden.assistant.host.session_host import SessionHost
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import Worker
from konden.assistant.main import open_main_session
from konden.assistant.memory import INITIAL_SOUL
from konden.assistant.session_tools import (
    DELEGATE_GUIDANCE,
    SESSION_GUIDANCE,
)
from konden.config import AssistantConfig, write_json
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
)

pytestmark = pytest.mark.usefixtures("manual_self")

MAIN_TOOLS = {"ask_user", "send_message", "send_file", "write_note"}


def assignment(messages):
    for m in reversed(messages):
        if m["role"] == "user" and isinstance(m["content"], str):
            inner = unwrap_xml(m["content"], SYSTEM_EVENT_TAG)
            if inner is not None and inner.startswith('{"fact": "session.delegated"'):
                return json.loads(inner)["data"]
    return None


def result(name, /, **arguments):
    return LLMCallResult(LLMResponse(calls=(
        ToolCall("act", name, json.dumps(arguments, ensure_ascii=False)),
        ToolCall("pause", "rest", "{}"),
    )), LLMUsage(input_tokens=100, output_tokens=20))


def rest():
    return LLMCallResult(LLMResponse(calls=(ToolCall("rest", "rest", "{}"),)),
                         LLMUsage(input_tokens=100, output_tokens=20))


def test_delegate_starts_without_main_history_while_main_remains_available(tmp_path):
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
                return result("delegate", task="研究青柠")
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
            await main.send("切到新话题", delivery_id="next", new_conversation=True)
            await main.wait_idle()
            assert interrupted.is_set()
            assert sink.call_args.args[2] == "先回答人"
            before = await main.conversation()
            assert not before["busy"]
            child, = before["agents"]
            assert child["task"] == "研究青柠" and child["state"] == "running"
            release.set()
            await reported.wait()
            await main.wait_idle()
            view = await main.conversation()
            assert view["messages"][view["head"]]["text"] == "先回答人"
            delta = await main.conversation(space=before["space"], after=before["revision"])
            update, = delta["messages"].values()
            assert update["id"] not in view["messages"] and update["keepTail"]
            prior = await main.conversation(page=Page(topic=update["topic"]))
            original = next(iter(prior["messages"].values()))
            assert update["parent"] == original["id"] and prior["messages"][update["id"]] == update
            info = prior["window"]["info"]
            assert info["tail"] != update["id"] and info["reply"]["id"] == update["id"]
            assert update["text"] == "回收" and not update["attachments"]
            current = view["messages"][view["head"]]
            assert original["topic"] != current["topic"]
            assert update["sequence"] > current["sequence"] and update["at"]
            _, _, trace = history_tools.tools(SessionStore(home.runtime_sessions_root), main.attachments)
            report = (await trace.execute({"message": update["sequence"]}))["data"]
            assert report["request"]["message"] == original["sequence"]
            mail, = [item for item in report["items"] if item.get("event") == "session.message"]
            assert mail["data"]["text"] == "研究结果"
            assert "先回答人" not in str(report)
        assert [call.args[0] for call in sink.call_args_list] == ["main", "main"]
        assert len(children) == 1
        messages, names = children[0]
        assert "并行研究" not in str(messages) and "切到新话题" not in str(messages)
        assert messages[-1]["content"].startswith("<current_time>")
        assert assignment(messages)["task"] == "研究青柠"
        assert "独立目录" in assignment(messages)["instruction"]
        assert DELEGATE_GUIDANCE in messages[0]["content"]
        assert SESSION_GUIDANCE not in messages[0]["content"]
        assert SESSION_GUIDANCE in parent_requests[0][0]["content"]
        assert DELEGATE_GUIDANCE not in parent_requests[0][0]["content"]
        soul, = [json.loads(inner) for m in messages if m["role"] == "user"
                 and isinstance(m["content"], str) and (inner := unwrap_xml(m["content"], SOUL_TAG))]
        assert soul["data"]["content"] == INITIAL_SOUL
        assert {"delegate", "send", "rest"} <= names
        assert names.isdisjoint(MAIN_TOOLS)
        assert all(t["function"]["name"] != "fork" for c in llm.chat.await_args_list for t in c.kwargs["tools"])
        assert len(await SessionStore(home.runtime_sessions_root).identities()) == 3

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_tools_match_delegation_depth_and_sleeping_child_reopens(tmp_path):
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
                    return result("delegate", task="拆解")
                if "再次唤醒" in str(messages) and "已续上" not in str(messages):
                    return result("send", target=assignments[0]["address"], text="继续之前的事")
                return result("send_message", recipient="user", text="完成")
            facts = [
                json.loads(inner) for m in messages if m["role"] == "user"
                and isinstance(m["content"], str)
                and (inner := unwrap_xml(m["content"], SYSTEM_EVENT_TAG)) is not None
                and inner.startswith('{"fact": "session.')
            ]
            origin = next(f["data"] for f in reversed(facts) if f["fact"] == "session.delegated")
            if facts[-1]["fact"] == "session.delegated":
                assignments.append(origin)
                if origin["task"] == "拆解":
                    return result("delegate", task="核对")
                return LLMCallResult(LLMResponse(calls=(
                    ToolCall("report", "send", json.dumps({"target": origin["parent"], "text": "已核对"})),
                    ToolCall("sleep", "rest", "{}"),
                )), LLMUsage(input_tokens=100, output_tokens=20))
            return result("send", target=origin["parent"], text="已续上" if phase else "已核对")

        first = {"model": "vllm/first", "compact_threshold_tokens": 200000}
        write_json(home.config_path, {"model": {"default": first["model"], "candidates": [first]}})
        config = AssistantConfig("", 50000, llm, use_model_settings=True)
        llm.chat.side_effect = chat
        async with open_main_session(home, config, sink) as main:
            await main.send("开始", delivery_id="first")
            await finished.wait()
            await main.wait_idle()
            rejected = await main._host._delegate(assignments[1]["address"], "limit", "越级委派", None, ())
            assert rejected["code"] == "DELEGATE_DEPTH_LIMIT"
        assert len(assignments) == 2
        assert assignments[1]["parent"] == assignments[0]["address"]
        directories = {Path(item["directory"]) for item in assignments}
        assert len(directories) == 2
        assert all(path.is_dir() and not path.is_relative_to(home.root / "workspace") for path in directories)
        assert observed[0] - MAIN_TOOLS == observed[1]
        assert observed[1] - {"delegate"} == observed[2]
        assert "已核对" in str(llm.chat.await_args.args[0])
        assert "不能继续委派" in assignments[1]["instruction"]
        assert "delegate" in assignments[0]["instruction"]
        assert len(await store.identities()) == 4
        phase = 1
        second = {"model": "vllm/second", "compact_threshold_tokens": 64000, "reasoning_effort": "high"}
        write_json(home.config_path, {"model": {"default": second["model"], "candidates": [second]}})
        prior = len(llm.chat.await_args_list)
        finished.clear()
        async with open_main_session(home, config, sink) as main:
            await main.send("再次唤醒", delivery_id="next")
            await finished.wait()
            await main.wait_idle()
        assert len(await store.identities()) == 4
        assert "已续上" in str(llm.chat.await_args.args[0])
        resumed = llm.chat.await_args_list[prior:]
        assert any(assignment(call.args[0]) for call in resumed)
        assert all(call.args[1] == second["model"] and call.kwargs["reasoning_effort"] == "high"
                   for call in resumed)
        cache_ids = {call.kwargs["session_id"] for call in llm.chat.await_args_list}
        assert len(cache_ids) == 1 and all(cache_ids)
        assert [c.args[0] for c in sink.call_args_list] == ["main", "main"]

    asyncio.run(asyncio.wait_for(run(), timeout=40))


@pytest.mark.parametrize("root", ["main", "self"])
def test_recovery_reuses_created_child_and_accepted_message_after_lost_acknowledgements(tmp_path, monkeypatch, root):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        source = None

        async def chat(messages, model, tools, **kwargs):
            nonlocal source
            if origin := assignment(messages):
                if root == "self":
                    return result("send", target="self", text="已核对")
                source = Path(origin["directory"]) / "proof.txt"
                source.write_bytes(b"proof")
                return result("send", target="main", text="已核对", path="proof.txt")
            if llm.chat.await_count == 1:
                return result("delegate", task="核对")
            if root == "self":
                return rest()
            return result("send_message", recipient="user", text="完成")

        llm.chat.side_effect = chat
        accepted = asyncio.Event()
        pending = {"DELEGATED", "MESSAGE_ACCEPTED"}
        route = SessionHost.route

        async def lose_ack(host, operation, owner, arguments):
            value = await route(host, operation, owner, arguments)
            if operation == "deliver" and value.get("code") in pending:
                pending.remove(value["code"])
                if not pending:
                    accepted.set()
                # The receiver committed, but the sending Worker never got its receipt.
                await asyncio.Future()
            return value

        sink = Mock()
        with monkeypatch.context() as patch:
            patch.setattr(SessionHost, "route", lose_ack)
            async with open_main_session(home, config, sink) as main:
                if root == "main":
                    await main.send("开始", delivery_id="start")
                else:
                    await main.dreams.request("start")
                await accepted.wait()
        if source:
            source.unlink()
        async with open_main_session(home, config, sink) as main:
            await main._host.workers.wait_idle(root)
        store = SessionStore(home.runtime_sessions_root)
        child, = set(await store.identities()) - {"main", "self"}
        assert child.startswith(root + "/")
        events, _ = await store.projected(root)
        assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "session.message"
                   for e in events) == 1
        for identity in (root, child):
            history, state = await store.projected(identity)
            assert all(c.phase is CommandPhase.TERMINAL for c in state.commands)
            if identity != root:
                assert any(isinstance(e.payload, CommandOutcomeReceived) and e.payload.outcome.value
                           and e.payload.outcome.value.get("code") == "MESSAGE_ACCEPTED" for e in history)
        assert llm.chat.await_count == 3
        assert sink.call_count == (1 if root == "main" else 0)

    asyncio.run(asyncio.wait_for(run(), timeout=30))


@pytest.mark.parametrize("root", ["main", "self"])
def test_child_model_failure_wakes_parent_without_sending_an_error_to_the_user(tmp_path, root):
    async def run():
        llm = AsyncMock()
        done = asyncio.Event()
        sink = Mock()

        async def chat(messages, model, tools, **kwargs):
            if assignment(messages):
                raise LLMTransientError("provider timeout")
            if llm.chat.await_count == 1:
                return result("delegate", task="检查")
            done.set()
            return rest() if root == "self" else result("send_message", recipient="user", text="稍后重试")

        llm.chat.side_effect = chat
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, sink) as main:
            if root == "self":
                await main.dreams.request("first")
            else:
                await main.send("开始", delivery_id="first")
            await done.wait()
            await main._host.workers.wait_idle(root)
            if root == "self":
                assert (await main.dreams.view())["last_wake"]["reason"] == "分身执行失败"
        assert "session.failure" in str(llm.chat.await_args.args[0])
        assert [c.args[2] for c in sink.call_args_list] == ([] if root == "self" else ["稍后重试"])

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_restart_resumes_child_after_tool_result_before_next_decision(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        entered = asyncio.Event()
        delivered = asyncio.Event()
        child = None

        async def first(messages, model, tools, **kwargs):
            nonlocal child
            if not assignment(messages):
                return result("delegate", task="查文件")
            if child is None:
                child = assignment(messages)["address"]
                return LLMCallResult(LLMResponse(calls=(
                    ToolCall("load", "load_toolset", '{"toolset_id":"builtin:search"}'),
                )), LLMUsage(input_tokens=100, output_tokens=20))
            assert "TOOLSET_LOADED" in str(messages)
            entered.set()
            return await asyncio.Future()

        llm.chat.side_effect = first
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, None) as main:
            await main.send("先加载搜索工具", delivery_id="start")
            await entered.wait()

        # No new input: the committed outcome itself must wake the child.
        llm.chat.side_effect = [
            result("send", target="main", text="已继续"),
            result("send_message", recipient="user", text="已继续"),
        ]
        sink = Mock(side_effect=lambda *_: delivered.set())
        async with open_main_session(home, config, sink) as main:
            await delivered.wait()
            await main._host.workers.wait_idle(child)
        sink.assert_called_once()
        assert sink.call_args.args[0] == "main"
        assert "TOOLSET_LOADED" in str(llm.chat.await_args_list[-2].args[0])

    asyncio.run(asyncio.wait_for(run(), 35))


def test_delegate_loads_its_own_tools_and_reports_through_main(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        reply = asyncio.Event()
        sink = Mock(side_effect=lambda *_: reply.set())
        llm.chat.side_effect = [
            LLMCallResult(LLMResponse(calls=(
                ToolCall("search", "load_toolset", '{"toolset_id":"builtin:search"}'),
                ToolCall("memory", "load_toolset", '{"toolset_id":"builtin:memory"}'),
                ToolCall("routines", "load_toolset", '{"toolset_id":"builtin:routines"}'),
                ToolCall("history", "load_toolset", '{"toolset_id":"builtin:history"}'),
                ToolCall("manage", "load_management_tools", '{"domain":"cli"}'),
            )), LLMUsage(input_tokens=100, output_tokens=20)),
            result("delegate", task="搜索"),
            LLMCallResult(LLMResponse(calls=(
                ToolCall("diagnose", "load_management_tools", '{"domain":"mcp"}'),
                ToolCall("check_cli", "load_management_tools", '{"domain":"cli"}'),
                ToolCall("check_skill", "load_management_tools", '{"domain":"skill"}'),
                ToolCall("memory", "load_toolset", '{"toolset_id":"builtin:memory"}'),
            )), LLMUsage(input_tokens=100, output_tokens=20)),
            LLMCallResult(LLMResponse(calls=(
                ToolCall("past", "read_experience", '{"session":"main","query":"原始线索"}'),
            )), LLMUsage(input_tokens=100, output_tokens=20)),
            result("send", target="missing", text="已找到"),
            result("send", target="main", text="已找到"),
            result("send_message", recipient="user", text="转达测试"),
        ]
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, sink) as main:
            await main.send("原始线索：青柠", delivery_id="start")
            await reply.wait()
            await main.wait_idle()
            view = await main.conversation()
            assert view["messages"][view["head"]]["text"] == "转达测试"
        first, parent, child, lookup, found, retry, report = llm.chat.await_args_list
        # A rejected report alongside rest must reach the delegate for correction.
        assert "INVALID_TARGET" in str(retry.args[0]) and assignment(retry.args[0])
        assert "已找到" in str(report.args[0])
        receipts = [json.loads(m["content"]) for m in parent.args[0] if m["role"] == "tool"]
        assert len(receipts) == 5
        for receipt in receipts:
            key = "domain" if receipt["code"] == "MANAGEMENT_TOOLS_LOADED" else "toolset_id"
            assert set(receipt["data"]) == {key, "names"} and receipt["data"]["names"]

        def names(c):
            return {s["function"]["name"] for s in c.kwargs["tools"]}

        assert {"glob", "grep"} < names(parent) - names(first)
        assert {"read_conversation", "search_history", "read_trace", "read_experience", "save_routine"} | MAIN_TOOLS <= names(parent) - names(child)
        assert not any("routine" in name for name in names(child))
        # Management receipts include resident tools as well as newly loaded ones.
        assert names(child).isdisjoint(names(parent) - names(first))
        assert not any(m["role"] in ("assistant", "tool") for m in child.args[0])
        assert "原始线索" not in str(child.args[0])
        assert "read_experience" in names(lookup) and "update_personal_memory" not in names(lookup)
        assert {"list_mcp_servers", "test_mcp_server"} <= names(lookup)
        assert not any(name.startswith("propose_") for name in names(lookup))
        assert not MAIN_TOOLS.intersection(names(lookup))
        assert "青柠" in str(found.args[0])
        sink.assert_called_once()
        assert sink.call_args.args[0] == "main"
        assert sink.call_args.args[2] == "转达测试"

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
        stop = SessionHost._stop

        async def pause_at_grandchild(host, identity, *args):
            if identity == addresses[-1]:
                await first_stopped.wait()
                partial.set()
                await asyncio.Future()
            await stop(host, identity, *args)
            first_stopped.set()

        async def chat(messages, model, tools, **kwargs):
            origin = assignment(messages)
            if origin is None:
                parent_calls.append(messages)
                if len(parent_calls) == 1:
                    return result("delegate", task="核对账本")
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
                    return result("delegate", task="查明差额")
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
            # The middle Session has left. Its active child has a process of its own.
            live = main._host.workers.live
            while addresses[0] in live:
                await asyncio.sleep(.02)
            assert live["main"].process.pid != live[addresses[1]].process.pid
            if crash:
                monkeypatch.setattr(SessionHost, "_stop", pause_at_grandchild)
            await main.send("停下", delivery_id="stop")
            if crash:
                await partial.wait()
            else:
                await main.wait_idle()
                assert cancelled.is_set()
        monkeypatch.setattr(SessionHost, "_stop", stop)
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


def test_explicit_project_is_pinned_and_delegate_validates_cwd_while_allowing_outside_dirs(tmp_path):
    async def run():
        project = tmp_path / "project"
        module = project / "module"
        sibling = tmp_path / "sibling"
        module.mkdir(parents=True)
        sibling.mkdir(parents=True)
        (project / "file").touch()
        home = KondenHome(tmp_path / "home")
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        store = SessionStore(home.runtime_sessions_root)
        children = []
        started = asyncio.Event()
        expected = {".": project.resolve(), "module": module.resolve(), str(sibling): sibling.resolve()}

        async def chat(messages, model, tools, **kwargs):
            origin = assignment(messages)
            if origin:
                children.append((origin["task"], Path(origin["directory"])))
                if len(children) == len(expected):
                    started.set()
                return rest()
            calls = tuple(
                ToolCall(f"delegate-{i}", "delegate", json.dumps({"task": cwd, "cwd": cwd}))
                for i, cwd in enumerate(next(batches))
            )
            return LLMCallResult(LLMResponse(calls=(*calls, ToolCall("pause", "rest", "{}"))),
                                 LLMUsage(input_tokens=100, output_tokens=20))

        llm.chat.side_effect = chat
        async with open_main_session(home, config, Mock(), workspace=project) as main:
            materials = main.attachments.files.materials
            materials.mkdir(parents=True, exist_ok=True)
            rejected = {"missing": "CWD_NOT_FOUND", "file": "CWD_NOT_A_DIRECTORY",
                        str(materials): "ENVIRONMENT_PERMISSION_DENIED"}
            batches = iter((rejected, expected))
            await main.send("reject", delivery_id="reject")
            await main.wait_idle()
            _, state = await store.projected("main")
            assert {
                dict(c.command.effect.arguments)["cwd"]: c.outcome.value["code"]
                for c in state.commands if c.command.effect.name == "delegate"
            } == rejected
            assert not children
            assert set(await store.identities()) - {"self"} == {"main"}
            await main.send("share", delivery_id="share")
            await main.wait_idle()
            await started.wait()
        assert sorted(children) == sorted(expected.items())
        for identity in set(await store.identities()) - {"self"}:
            observed = memory_observations(await store.journal(identity).snapshot(identity))
            assert set(observed) == ({PERSONAL_MEMORY, SOUL} if identity == "main" else {SOUL})
        async with open_main_session(home, config, Mock()):
            pass
        with pytest.raises(ValueError, match="已绑定"):
            async with open_main_session(home, config, Mock(), workspace=module):
                pytest.fail("rebound")
        assert sorted(p.name for p in project.iterdir()) == ["file", "module"]
        assert not list(module.iterdir())

    asyncio.run(asyncio.wait_for(run(), 40))


@pytest.mark.process
def test_idle_in_transit_cannot_discard_a_new_delivery(tmp_path, monkeypatch):
    async def run():
        idle, release, reply = asyncio.Event(), asyncio.Event(), asyncio.Event()
        signal = Worker.signal
        calls = []

        async def hold_first_idle(worker, kind, *values):
            if worker.identity != "main" and kind == "idle" and not idle.is_set():
                idle.set()
                await release.wait()
            await signal(worker, kind, *values)

        async def chat(messages, *args, **kwargs):
            if origin := assignment(messages):
                calls.append((origin["address"], str(messages)))
                if len(calls) == 1:
                    return rest()
                return result("send", target="main", text="补充已收到")
            if not calls:
                return result("delegate", task="记录")
            if "补充已收到" in str(messages):
                return result("send_message", recipient="user", text="都已记录")
            return result("send", target=calls[0][0], text="补记第二条")

        monkeypatch.setattr(Worker, "signal", hold_first_idle)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        config.llm.chat.side_effect = chat
        async with open_main_session(KondenHome(tmp_path), config, lambda *_: reply.set()) as main:
            await main.send("记录第一条", delivery_id="a")
            await idle.wait()
            await main.send("还有一条", delivery_id="b")
            await main.wait_idle()
            release.set()
            await reply.wait()
            await main.wait_idle()
        first, second = calls
        assert first[0] == second[0]
        assert "补记第二条" not in first[1] and "补记第二条" in second[1]

    asyncio.run(asyncio.wait_for(run(), 35))


@pytest.mark.process
def test_child_process_loss_leaves_main_available_and_resumes_in_delivery_order(tmp_path):
    async def run():
        entered, reported, resumed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        attempts = []
        llm = AsyncMock()

        async def chat(messages, *args, **kwargs):
            if origin := assignment(messages):
                attempts.append(origin["address"])
                if len(attempts) == 1:
                    entered.set()
                    await asyncio.Future()
                # 未提交的原始委派与随后到达的跨会话来信按原顺序一起合批进入恢复后的下一帧。
                text = str(messages)
                assert "核对" in text and "请继续" in text
                assert text.index("核对") < text.index("请继续")
                return result("send", target="main", text="重新接上了")
            if not attempts:
                return result("delegate", task="核对")
            if "重新接上了" in str(messages):
                return result("send_message", recipient="user", text="完成")
            if "再试一次" in str(messages):
                return result("send", target=attempts[0], text="请继续")
            assert "session.failure" in str(messages)
            return result("send_message", recipient="user", text="核对中断")

        llm.chat.side_effect = chat
        sink = Mock(side_effect=lambda *args: (reported if args[2] == "核对中断" else resumed).set())
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, sink) as main:
            await main.send("开始", delivery_id="start")
            await entered.wait()
            live = main._host.workers.live
            pid = live["main"].process.pid
            live[attempts[0]].process.kill()
            await reported.wait()
            await main.wait_idle()
            assert len(attempts) == 1 and attempts[0] not in live
            await main.send("再试一次", delivery_id="resume")
            await main.wait_idle()
            await main._host.workers.wait_idle(attempts[0])
            await resumed.wait()
            await main.wait_idle()
            assert live["main"].process.pid == pid
        assert attempts == [attempts[0]] * 2
        assert [c.args[2] for c in sink.call_args_list] == ["核对中断", "完成"]

    asyncio.run(asyncio.wait_for(run(), 40))


def test_delegate_role_flows_through_messages_subscriptions_and_self_directory(tmp_path):
    """保护长期值守分身角色标识：role 透出至委派回执、跨会话来信、全局订阅视图与 self 目录，且订阅不泄露 bot_session_id。"""
    async def run():
        from konden.assistant.experience import directory

        home = KondenHome(tmp_path)
        llm = AsyncMock()
        done = asyncio.Event()
        sink = Mock(side_effect=lambda *args: done.set() if args[2] == "已接管值守" else None)
        child_seen = []
        main_seen = []

        async def chat(messages, model, tools, **kwargs):
            if origin := assignment(messages):
                child_seen.append(origin)
                if len(child_seen) == 1:
                    return LLMCallResult(LLMResponse(calls=(
                        ToolCall("load", "load_toolset", json.dumps({"toolset_id": "builtin:events"})),
                    )), LLMUsage(input_tokens=100, output_tokens=20))
                if len(child_seen) == 2:
                    return LLMCallResult(LLMResponse(calls=(
                        ToolCall("sub", "subscribe_events", json.dumps({
                            "source": "feishu", "note": "监控研发群", "delivery": "normal",
                        }, ensure_ascii=False)),
                        ToolCall("lst", "list_subscriptions", "{}"),
                    )), LLMUsage(input_tokens=100, output_tokens=20))
                return result("send", target="main", text="群监控已就绪")
            main_seen.append(messages)
            if len(main_seen) == 1:
                return result("delegate", task="长期监控飞书研发群", role="feishu-group-monitor")
            return result("send_message", recipient="user", text="已接管值守")

        llm.chat.side_effect = chat
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, sink) as main:
            await main.send("请安排专职分身盯住飞书研发群", delivery_id="u1")
            await asyncio.wait_for(done.wait(), 20)
            await main.wait_idle()
            listed = await main._host.route("list_subscriptions", "main", {})
            assert listed["ok"]
            sub, = listed["data"]["subscriptions"]
            assert sub["owner"].startswith("main/")
            assert sub["owner_role"] == "feishu-group-monitor"
            assert "bot_session_id" not in sub and "owner_session_id" not in sub
            # Delegate sees the same global list without bot_session_id.
            child_listed = await main._host.route("list_subscriptions", sub["owner"], {})
            assert child_listed["data"]["subscriptions"] == [sub]
            # self directory exposes the delegate's role and structured counts.
            entries = {item["session"]: item for item in await directory(main._host.store)}
            assert entries[sub["owner"]]["role"] == "feishu-group-monitor"
            assert entries[sub["owner"]]["counts"]["events"] > 0
        assert child_seen[0]["role"] == "feishu-group-monitor"
        # main sees sender_role on incoming session.message from the delegate.
        assert any('"sender_role": "feishu-group-monitor"' in str(m) for m in main_seen[-1])

    asyncio.run(asyncio.wait_for(run(), 40))

"""Explicit child delivery must not stop work or wake the wrong conversation."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from konden.assistant.agent_messages import recover_message_attempts
from konden.assistant.agents import AgentCreated, fact_arguments
from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.conversations import project_conversation
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.assistant.host.session_store import SessionStore
from konden.assistant.subtasks import (
    REPLY_FACT,
    DelegateIntent,
    SubtaskTools,
    instruction_arguments,
    record_interrupted_return,
    reply_arguments,
    task_fact_arguments,
)
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from konden.runtime import (
    AgentRuntime,
    CommandPhase,
    DomainFactCommitted,
    RuntimeStatus,
    ToolBinding,
)
from tests.fixtures.workspaces import workspace_record
from tests.session_scheduler import SettlingScheduler
from thinllm.errors import InvalidLLMResponse

CHILD = "parent/sub-task"


def response(*calls, content=""):
    return LLMCallResult(LLMResponse(content=content, calls=tuple(
        ToolCall(str(i), name, json.dumps(args)) for i, (name, args) in enumerate(calls)
    )), LLMUsage(input_tokens=1, output_tokens=1))


async def create_lines(root):
    home = KondenHome(root / "home")
    directory = root / "workspace"
    directory.mkdir()
    store = SessionStore(home.runtime_sessions_root)
    await store.create("parent", directory=directory, initial_fact=fact_arguments(
        AgentCreated(name="Parent", directory=str(directory)), delivery_id="identity"))
    await store.create(CHILD, directory=directory, initial_fact=task_fact_arguments(
        DelegateIntent("task", "parent", CHILD, "核对资料", handoff="只读核对")))
    return home, directory, store


async def child(root, responses, *, model="openai/gpt-6.1-sol"):
    home, directory, store = await create_lines(root)
    llm = AsyncMock()
    llm.chat.side_effect = responses
    direct, observed, previews = [], [], []
    assembly = await build_assistant_assembly(
        AssistantConfig(model_name=model, compact_threshold_tokens=200000, llm=llm),
        lambda *args: direct.append(args), store.journal(CHILD), session_id=CHILD,
        workspace=workspace_record(directory), home=home, scheduler_factory=SettlingScheduler,
        subtask_output_sink=lambda *args: observed.append(args),
    )
    return store, llm, assembly, direct, observed, previews


def facts(events, kind):
    return [e for e in events if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == kind]


def test_child_deliveries_continue_and_rest_wakes_on_each_input_source(tmp_path):
    async def run():
        store, llm, assembly, direct, observed, previews = await child(tmp_path, [
            response(("rest", {})),
            response(("send_message", {"recipient": "user", "text": "收到追问，继续核对"}), content="不发送的正文"),
            response(("send_message", {"recipient": "main", "text": "已核对第一项"})),
            response(("rest", {})), response(("rest", {})), response(("rest", {})),
        ])
        parent = AgentRuntime(store.journal("parent"), None, {})
        before = await parent.snapshot("parent")

        async def transport(operation, session_id, args):
            assert operation == "child_message" and session_id == CHILD
            # The first window reply must not have touched the parent's journal.
            assert await parent.snapshot("parent") == before
            await parent.receive_domain_fact("parent", **reply_arguments(CHILD, args["command_id"], args["text"]))
            return {"ok": True, "code": "REPLY_SENT"}

        assembly.subtasks.attach(assembly.runtime, transport)
        try:
            await assembly.sessions.resume(CHILD)
            await assembly.scheduler.join()
            await assembly.sessions.accept_input(CHILD, "进度如何？", delivery_id="question")
            await assembly.scheduler.join()
            assert llm.chat.await_count == 4
            assert direct == previews == []
            assert len(observed) == 1 and observed[0][2] == "收到追问，继续核对"
            assert len(facts(await parent.snapshot("parent"), REPLY_FACT)) == 1
            assert (await parent.state("parent")).status is RuntimeStatus.RUNNABLE
            assert (await assembly.runtime.state(CHILD)).status is RuntimeStatus.WAITING
            shown = str(llm.chat.await_args_list[1].args[0])
            assert "用户在本子任务窗口" in shown and "recipient 填 user" in shown
            events, state = await store.projected(CHILD)
            view = project_conversation(CHILD, events, state.steps, session=await assembly.sessions.view(CHILD))
            messages = [item for item in view.items if getattr(item, "recipient", None)]
            assert [(item.recipient, item.text) for item in messages] == [
                ("user", "收到追问，继续核对")]
            main = [item for item in view.items if item.kind == "private_message"]
            assert [(item.direction, item.peer, item.text, item.peer_session_id, item.thread_id) for item in main] == [
                ("sent", "主线", "已核对第一项", "parent", f"subtask-main:{CHILD}")]
            assert messages[0].output_id == observed[0][1]
            assert "不发送的正文" not in str(view)
            for args in (instruction_arguments("parent", "followup", "继续核对"), {
                "fact_type": "command.finished", "data": {"command_id": "background"},
                "source": "test", "delivery_id": "background", "requests_decision": True,
            }):
                await assembly.runtime.receive_domain_fact(CHILD, **args)
                await assembly.scheduler.wake(CHILD)
                await assembly.scheduler.join()
                assert (await assembly.runtime.state(CHILD)).status is RuntimeStatus.WAITING
            events, state = await store.projected(CHILD)
            view = project_conversation(CHILD, events, state.steps, session=await assembly.sessions.view(CHILD))
            main = [item for item in view.items if item.kind == "private_message"]
            assert [(item.direction, item.text) for item in main] == [("sent", "已核对第一项"), ("received", "继续核对")]
            assert all(item.peer_session_id == "parent" and item.thread_id == f"subtask-main:{CHILD}" for item in main)
            assert llm.chat.await_count == 6
            assert all(call.kwargs["tool_choice"] == "required" for call in llm.chat.await_args_list)
        finally:
            await assembly.scheduler.close()
    asyncio.run(run())


@pytest.mark.parametrize("recipient", ["user", "main"])
@pytest.mark.parametrize("committed", [False, True])
def test_unknown_send_recovers_original_identity_before_interrupted_return(tmp_path, recipient, committed):
    async def run():
        store, _llm, assembly, direct, observed, _previews = await child(tmp_path, [
            response(("send_message", {"recipient": recipient, "text": "恢复消息"})),
        ])
        parent = AgentRuntime(store.journal("parent"), None, {})
        async def transport(operation, sid, args):
            assert operation == "child_message"
            await parent.receive_domain_fact("parent", **reply_arguments(sid, args["command_id"], args["text"]))
            return {"ok": True, "code": "REPLY_SENT"}
        assembly.subtasks.attach(assembly.runtime, transport)
        handler = assembly.bindings["send_message"].handler
        entered = asyncio.Event()
        async def interrupted(context, args):
            if committed:
                await handler(context, args)
            entered.set()
            await asyncio.Event().wait()
        assembly.runtime.bind_tool("send_message", ToolBinding(interrupted))
        await assembly.runtime.advance(CHILD)
        await assembly.runtime.dispatcher.start_pending(CHILD)
        await entered.wait()
        await assembly.runtime.dispatcher.close()
        await store.journal(CHILD).prepare_recovery(CHILD)
        restarted = AgentRuntime(store.journal(CHILD), None, {})
        host = SubtaskTools(lambda *args: observed.append(args))
        host.attach(restarted, transport)
        await host.rehydrate(CHILD)
        before = await restarted.snapshot(CHILD)
        await recover_message_attempts(store.journal(CHILD), CHILD, transport,
                                       lambda *args: direct.append(args), subtask=True)
        assert await restarted.snapshot(CHILD) == before
        await host.recover_messages(CHILD)
        await record_interrupted_return(store.journal(CHILD), CHILD)
        after = await restarted.snapshot(CHILD)
        await host.recover_messages(CHILD)
        assert await restarted.snapshot(CHILD) == after
        assert direct == []
        assert not facts(after, "subtask.return")
        command, = (await restarted.state(CHILD)).commands
        assert command.phase is CommandPhase.TERMINAL
        assert command.outcome.value["data"] == {"message_id": command.command.command_id, "recipient": recipient}
        assert len(facts(after, USER_MESSAGE_SENT)) == (1 if recipient == "user" else 0)
        replies = facts(await parent.snapshot("parent"), REPLY_FACT)
        assert len(replies) == (1 if recipient == "main" else 0)
        if observed:
            assert {entry[1] for entry in observed} == {command.command.command_id}
        await assembly.scheduler.close()
    asyncio.run(run())


@pytest.mark.parametrize(("model", "attempts"), [("openai/gpt-6.1-sol", 1), ("deepseek/deepseek-v4-pro", 2)])
def test_child_text_only_fails_without_delivery(tmp_path, model, attempts):
    async def run():
        store, llm, assembly, direct, observed, previews = await child(
            tmp_path, [response(content="仅正文") for _ in range(attempts)], model=model)
        try:
            with pytest.raises(InvalidLLMResponse, match="no tool call"):
                await assembly.runtime.advance(CHILD)
            assert llm.chat.await_count == attempts
            assert direct == observed == previews == []
            assert not facts(await store.journal(CHILD).snapshot(CHILD), USER_MESSAGE_SENT)
        finally:
            await assembly.scheduler.close()
    asyncio.run(run())


def test_rejected_main_message_stays_a_tool_record(tmp_path):
    async def run():
        store, _llm, assembly, direct, observed, _previews = await child(tmp_path, [
            response(("send_message", {"recipient": "main", "text": "不能送达的消息"}), ("rest", {})),
        ])
        refusal = {"ok": False, "code": "CHILD_FINISHED", "error": "这条工作线已结束。"}
        assembly.subtasks.attach(assembly.runtime, AsyncMock(return_value=refusal))
        try:
            await assembly.sessions.resume(CHILD)
            await assembly.scheduler.join()
            events, state = await store.projected(CHILD)
            view = project_conversation(CHILD, events, state.steps, session=await assembly.sessions.view(CHILD))
            assert not any(getattr(item, "recipient", None) for item in view.items)
            assert [tool.name for item in view.items for tool in getattr(item, "tools", ())] == ["send_message"]
            send, = [command for command in state.commands if command.command.effect.name == "send_message"]
            assert send.outcome.value == refusal
            assert direct == observed == []
        finally:
            await assembly.scheduler.close()
    asyncio.run(run())

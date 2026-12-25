import asyncio
from unittest.mock import AsyncMock

import pytest

from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.clarification import questions_by_id
from konden.assistant.host.session_store import SessionStore
from konden.config import AssistantConfig
from konden.filesystem import FileWorkspace
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from konden.runtime import RuntimeStatus
from tests.session_scheduler import SettlingScheduler


async def _session(root, *responses, model="openai/gpt-6.1-sol"):
    home = KondenHome(root / "home")
    directory = root / "workspace"
    store = SessionStore(home.runtime_sessions_root)
    directory.mkdir()
    await store.create("ada", directory=directory)
    llm = AsyncMock()
    llm.chat.side_effect = [
        LLMCallResult(response, LLMUsage(input_tokens=100 + index, output_tokens=1, cached_input_tokens=index))
        for index, response in enumerate(responses)
    ]
    failures = []
    assembly = await build_assistant_assembly(
        AssistantConfig(model_name=model, compact_threshold_tokens=200000, llm=llm),
        lambda *_args: None, store.journal("ada"), session_id="ada", personal_directory=directory, workspace=FileWorkspace(directory),
        home=home, scheduler_factory=SettlingScheduler,
        session_failed_sink=lambda _session_id, text: failures.append(text),
    )
    return store, llm, assembly, failures


def test_session_can_deliver_two_cards_and_rest_in_one_batch_without_another_model_call(tmp_path):
    async def run():
        store, llm, assembly, _failures = await _session(
            tmp_path,
            LLMResponse(calls=(ToolCall("greet", "rest", "{}"),)),
            LLMResponse(calls=(
                ToolCall("ask", "ask_user", '{"question":"喜欢哪种风格？","options":["简洁","诗意"]}'),
                ToolCall("ask-again", "ask_user", '{"question":"名称用什么语言？","options":["中文","英语"]}'),
                ToolCall("done", "rest", "{}"),
            )),
        )
        try:
            await assembly.sessions.accept_input("ada", "开始", delivery_id="start")
            await assembly.scheduler.join()
            await assembly.sessions.accept_input("ada", "起个名字", delivery_id="name")
            await assembly.scheduler.join()
            assert llm.chat.await_count == 2
            assert {call.kwargs["tool_choice"] for call in llm.chat.await_args_list} == {"required"}
            events, _ = await store.projected("ada")
            assert len(questions_by_id(events)) == 2
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())


def test_session_corrects_text_only_once_with_the_same_prefix_and_records_both_calls(tmp_path):
    async def run():
        _store, llm, assembly, failures = await _session(
            tmp_path,
            LLMResponse(content="正文草稿"),
            LLMResponse(calls=(
                ToolCall("reply", "send_message", '{"recipient":"user","text":"已回复"}'),
                ToolCall("rest", "rest", "{}"),
            )),
            LLMResponse(calls=(ToolCall("next-rest", "rest", "{}"),)),
            model="deepseek/deepseek-v4-pro",
        )
        try:
            await assembly.sessions.accept_input("ada", "开始", delivery_id="start")
            await assembly.scheduler.join()
            assert failures == []
            assert llm.chat.await_count == 2
            first, second = llm.chat.await_args_list
            assert first.kwargs.get("tool_choice", "auto") == second.kwargs.get("tool_choice", "auto") == "auto"
            assert first.kwargs["tools"] == second.kwargs["tools"]
            assert first.args[0] == second.args[0][:-2]
            assert second.args[0][-2] == {"role": "assistant", "content": "正文草稿"}
            assert "上一次只输出了正文" in second.args[0][-1]["content"]
            await assembly.sessions.accept_input("ada", "下一条", delivery_id="next")
            await assembly.scheduler.join()
            assert llm.chat.await_count == 3
            next_request = str(llm.chat.await_args.args[0])
            assert "正文草稿" not in next_request
            assert "上一次只输出了正文" not in next_request
            assert "assistant.model_response_rejected" not in next_request
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())


@pytest.mark.parametrize(("model", "attempts"), [("openai/gpt-6.1-sol", 1), ("deepseek/deepseek-v4-pro", 2)])
def test_session_reply_without_any_tool_call_fails_visibly_instead_of_resting(tmp_path, model, attempts):
    async def run():
        store, llm, assembly, failures = await _session(tmp_path, *([LLMResponse(content="你好。")] * attempts), model=model)
        try:
            await assembly.sessions.accept_input("ada", "开始", delivery_id="start")
            await assembly.scheduler.join()
            assert len(failures) == 1 and "没有调用任何工具" in failures[0]
            assert llm.chat.await_count == attempts
            _events, state = await store.projected("ada")
            assert state.status is RuntimeStatus.RUNNABLE
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())


@pytest.mark.parametrize("model", ["openai/gpt-6.1-sol", "deepseek/deepseek-v4-pro"])
def test_session_corrects_text_with_bare_rest_and_no_delivery_tool(tmp_path, model):
    """保护普通回复正文误随 rest 静默丢弃：不论是否开启 required tool_choice，首次拦截纠偏一次。"""
    async def run():
        _store, llm, assembly, failures = await _session(
            tmp_path,
            LLMResponse(content="你好，我是 Konden！", calls=(ToolCall("r1", "rest", "{}"),)),
            LLMResponse(calls=(
                ToolCall("reply", "send_message", '{"recipient":"user","text":"你好，我是 Konden！"}'),
                ToolCall("r2", "rest", "{}"),
            )),
            model=model,
        )
        try:
            await assembly.sessions.accept_input("ada", "你好", delivery_id="hi")
            await assembly.scheduler.join()
            assert failures == []
            assert llm.chat.await_count == 2
            first, second = llm.chat.await_args_list
            assert first.args[0] == second.args[0][:-2]
            assert second.args[0][-2] == {"role": "assistant", "content": "你好，我是 Konden！"}
            assert "调用 rest 时输出了正文" in second.args[0][-1]["content"]
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())


@pytest.mark.parametrize("model", ["openai/gpt-6.1-sol", "deepseek/deepseek-v4-pro"])
def test_session_repeated_text_with_bare_rest_fails_visibly(tmp_path, model):
    """纠偏一次后仍带正文直接 rest，必须显式报错而不是静默休眠吞掉回复。"""
    async def run():
        store, llm, assembly, failures = await _session(
            tmp_path,
            LLMResponse(content="草稿一", calls=(ToolCall("r1", "rest", "{}"),)),
            LLMResponse(content="草稿二", calls=(ToolCall("r2", "rest", "{}"),)),
            model=model,
        )
        try:
            await assembly.sessions.accept_input("ada", "你好", delivery_id="hi")
            await assembly.scheduler.join()
            assert len(failures) == 1 and "没有调用消息发送工具" in failures[0]
            assert llm.chat.await_count == 2
            _events, state = await store.projected("ada")
            assert state.status is RuntimeStatus.RUNNABLE
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())


def test_session_allows_text_alongside_send_message_and_rest(tmp_path):
    """合法例：同批已调用 send_message 与 rest 时不误拦。"""
    async def run():
        _store, llm, assembly, failures = await _session(
            tmp_path,
            LLMResponse(content="内部备注", calls=(
                ToolCall("reply", "send_message", '{"recipient":"user","text":"已发送"}'),
                ToolCall("done", "rest", "{}"),
            )),
            model="deepseek/deepseek-v4-pro",
        )
        try:
            await assembly.sessions.accept_input("ada", "开始", delivery_id="start")
            await assembly.scheduler.join()
            assert failures == []
            assert llm.chat.await_count == 1
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())


def test_self_session_allows_summary_text_with_memory_update_and_rest(tmp_path):
    """保护内我（self）短链路复盘：写内部复盘小结并同批更新记忆 + rest（不发 send）时不被误拦。"""
    async def run():
        home = KondenHome(tmp_path / "home")
        directory = tmp_path / "workspace"
        directory.mkdir()
        store = SessionStore(home.runtime_sessions_root)
        await store.create("self", directory=directory)
        llm = AsyncMock()
        llm.chat.side_effect = [
            LLMCallResult(
                LLMResponse(
                    content="本次复盘已完成，已将新结论写入 MEMORY，暂无需要提醒 main 的线索。",
                    calls=(
                        ToolCall("mem", "update_personal_memory", '{"version":0,"content":"# 记忆\\n已整理"}'),
                        ToolCall("done", "rest", "{}"),
                    ),
                ),
                LLMUsage(input_tokens=100, output_tokens=20),
            ),
        ]
        failures = []
        from konden.assistant.session_tools import SessionTools

        assembly = await build_assistant_assembly(
            AssistantConfig(model_name="deepseek/deepseek-v4-pro", compact_threshold_tokens=200000, llm=llm),
            None, store.journal("self"), session_id="self", personal_directory=directory,
            workspace=FileWorkspace(directory), home=home, scheduler_factory=SettlingScheduler,
            session_tools=SessionTools("self", AsyncMock()),
            automation_transport=AsyncMock(),
            session_failed_sink=lambda _sid, text: failures.append(text),
        )
        try:
            await assembly.runtime.receive_domain_fact(
                "self", "dream.review", {"new_experiences": []},
                source="user.dream", delivery_id="rev-1", requests_decision=True,
            )
            await assembly.scheduler.wake("self")
            await assembly.scheduler.join()
            assert failures == []
            assert llm.chat.await_count == 1
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())


def test_recover_rest_attempts_completes_interrupted_rest(tmp_path):
    """防止子任务同批 rest 在进程中断时残留 UNKNOWN，被 record_interrupted_return 误判失败。"""

    from konden.assistant.rest import REST, recover_rest_attempts
    from konden.runtime import (
        AgentRuntime,
        CommandPhase,
        InvokeTool,
        ModelDecision,
        ToolBinding,
        replay,
    )

    async def run():
        home = KondenHome(tmp_path / "home")
        store = SessionStore(home.runtime_sessions_root)
        parent = "parent"
        child = f"{parent}/sub-cmd1"
        await store.create(child, directory=tmp_path)
        journal = store.journal(child)
        await AgentRuntime(journal, None, {}).receive_user_message(child, "休息", delivery_id="rest")
        from tests.assistant.test_runner import ScriptedDecisionMaker

        entered = asyncio.Event()
        release = asyncio.Event()

        async def stalled_rest(_context, _arguments):
            entered.set()
            await release.wait()
            raise asyncio.CancelledError

        runtime = AgentRuntime(
            journal,
            ScriptedDecisionMaker((lambda _: ModelDecision(command_requests=(InvokeTool(REST, ()),)),)),
            {REST: ToolBinding(stalled_rest, decision_on_outcome=False, ends_step=True)},
        )
        try:
            await runtime.advance(child)
            await entered.wait()
            await journal.prepare_recovery(child)
            assert replay(child, await journal.snapshot(child)).state.commands[0].phase is CommandPhase.UNKNOWN

            await recover_rest_attempts(journal, child)
            recovered = replay(child, await journal.snapshot(child)).state.commands[0]
            assert recovered.phase is CommandPhase.TERMINAL
            assert recovered.outcome is not None and recovered.outcome.value == {"ok": True, "code": "RESTING", "data": None}

        finally:
            release.set()
            await asyncio.sleep(0)

    asyncio.run(run())

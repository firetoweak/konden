import asyncio
from unittest.mock import AsyncMock

import pytest

from konden.assistant.agents import AgentCreated, fact_arguments
from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.conversations import project_conversation
from konden.assistant.execution_trace import ExecutionTraceQueries
from konden.assistant.host.session_store import SessionStore
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from konden.runtime import RuntimeStatus
from tests.fixtures.workspaces import workspace_record
from tests.session_scheduler import SettlingScheduler


async def _bot(root, *responses, model="openai/gpt-6.1-sol"):
    home = KondenHome(root / "home")
    directory = root / "workspace"
    directory.mkdir()
    store = SessionStore(home.runtime_sessions_root)
    await store.create("ada", directory=directory, initial_fact=fact_arguments(
        AgentCreated(name="Ada", directory=str(directory)), delivery_id="identity"))
    llm = AsyncMock()
    llm.chat.side_effect = [
        LLMCallResult(response, LLMUsage(input_tokens=100 + index, output_tokens=1, cached_input_tokens=index))
        for index, response in enumerate(responses)
    ]
    failures = []
    assembly = await build_assistant_assembly(
        AssistantConfig(model_name=model, compact_threshold_tokens=200000, llm=llm),
        lambda *_args: None, store.journal("ada"), session_id="ada", workspace=workspace_record(directory),
        home=home, scheduler_factory=SettlingScheduler,
        session_failed_sink=lambda _session_id, text: failures.append(text),
    )
    return store, llm, assembly, failures


def test_bot_can_deliver_two_cards_and_rest_in_one_batch_without_another_model_call(tmp_path):
    async def run():
        store, llm, assembly, _failures = await _bot(
            tmp_path,
            LLMResponse(calls=(ToolCall("greet", "rest", "{}"),)),
            LLMResponse(calls=(
                ToolCall("ask", "ask_user", '{"question":"喜欢哪种风格？","options":["简洁","诗意"]}'),
                ToolCall("ask-again", "ask_user", '{"question":"名称用什么语言？","options":["中文","英语"]}'),
                ToolCall("done", "rest", "{}"),
            )),
        )
        try:
            await assembly.sessions.resume("ada")
            await assembly.scheduler.join()
            await assembly.sessions.accept_input("ada", "起个名字", delivery_id="name")
            await assembly.scheduler.join()
            assert llm.chat.await_count == 2
            assert {call.kwargs["tool_choice"] for call in llm.chat.await_args_list} == {"required"}
            events, state = await store.projected("ada")
            view = project_conversation("ada", events, state.steps, session=await assembly.sessions.view("ada"))
            cards = [item.clarification for item in view.items if getattr(item, "clarification", None)]
            assert {card.options for card in cards} == {("简洁", "诗意"), ("中文", "英语")}
            assert len({card.question_id for card in cards}) == 2
            assert not any(tool.name == "rest" for item in view.items for tool in getattr(item, "tools", ()))
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())


def test_bot_corrects_text_only_once_with_the_same_prefix_and_records_both_calls(tmp_path):
    async def run():
        store, llm, assembly, failures = await _bot(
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
            await assembly.sessions.resume("ada")
            await assembly.scheduler.join()
            assert failures == []
            assert llm.chat.await_count == 2
            first, second = llm.chat.await_args_list
            assert first.kwargs.get("tool_choice", "auto") == second.kwargs.get("tool_choice", "auto") == "auto"
            assert first.kwargs["tools"] == second.kwargs["tools"]
            assert first.args[0] == second.args[0][:-2]
            assert second.args[0][-2] == {"role": "assistant", "content": "正文草稿"}
            assert "上一次只输出了正文" in second.args[0][-1]["content"]
            events, state = await store.projected("ada")
            view = project_conversation("ada", events, state.steps, session=await assembly.sessions.view("ada"))
            assert "已回复" in str(view)
            assert "正文草稿" not in str(view)

            queries = ExecutionTraceQueries(store)
            trace = await queries.index("ada", [])
            models = [entry for entry in trace["entries"] if entry["kind"] == "model"]
            assert [entry["usage"]["input_tokens"] for entry in models] == [100, 101]
            assert [entry["usage"]["cached_input_tokens"] for entry in models] == [0, 1]
            rejected = await queries.detail("ada", [], models[0]["id"])
            assert rejected["output"] == {"content": "正文草稿", "calls": []}
            requests = [await queries.detail("ada", [], entry["id"]) for entry in trace["entries"]
                        if entry["kind"] == "input"]
            assert [item["request"]["messages"] for item in requests] == [first.args[0], second.args[0]]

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
def test_bot_reply_without_any_tool_call_fails_visibly_instead_of_resting(tmp_path, model, attempts):
    async def run():
        store, llm, assembly, failures = await _bot(tmp_path, *([LLMResponse(content="你好。")] * attempts), model=model)
        try:
            await assembly.sessions.resume("ada")
            await assembly.scheduler.join()
            assert len(failures) == 1 and "没有调用任何工具" in failures[0]
            assert llm.chat.await_count == attempts
            _events, state = await store.projected("ada")
            assert state.status is RuntimeStatus.RUNNABLE
            trace = await ExecutionTraceQueries(store).index("ada", [])
            models = [entry for entry in trace["entries"] if entry["kind"] == "model"]
            assert [entry["status"] for entry in models] == ["failed"] * attempts
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())

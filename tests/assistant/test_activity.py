import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.main import open_main_session
from konden.assistant.memory import INITIAL_MEMORY, KeepQuestion, MemoryStore
from konden.assistant.personal_memory import personal_memory_store
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from tests.assistant.test_main_session import reply

pytestmark = pytest.mark.usefixtures("manual_self")


def act(name, **arguments):
    call = ToolCall("act", name, json.dumps(arguments, ensure_ascii=False))
    return LLMCallResult(LLMResponse(calls=(call,)), LLMUsage(input_tokens=100, output_tokens=20))


def test_initial_memory_and_question_survive_replay(tmp_path):
    store = MemoryStore(tmp_path / "memory.sqlite")
    initial = store.read()
    assert initial.content == INITIAL_MEMORY
    question = KeepQuestion(version=0, question="潮汐如何影响鸟类？")
    saved = store.update(question, author="main", source="main", operation_id="one")
    reopened = MemoryStore(store.path)
    assert reopened.update(question, author="main", source="main", operation_id="one") == saved
    assert reopened.read().content == initial.content + "\n\n我还想弄明白的问题：" + question.question
    assert reopened.update(question, author="main", source="main", operation_id="two")["code"] == "PERSONAL_MEMORY_CHANGED"


def test_choose_after_reply_then_leave_question_until_next_message(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        question = "同样的节奏为何听来不同？"
        config.llm.chat.side_effect = [
            act("send_message", recipient="user", text="好"),
            act("choose_activity", activity="比较节奏"),
            act("send_message", recipient="user", text="我在琢磨节奏。"),
            act("keep_question", version=1, question=question),
            act("keep_question", version=0, question=question),
            reply("欢迎回来"),
        ]
        async with open_main_session(home, config, Mock()) as main:
            await main.send("你好", delivery_id="hello")
            await main.wait_idle()
            calls = config.llm.chat.await_args_list
            assert [any(t["function"]["name"] == "choose_activity" for t in c.kwargs["tools"])
                    for c in calls] == [False, True, False, False, False]
            assert "PERSONAL_MEMORY_CHANGED" in str(calls[-1].args[0])
            assert personal_memory_store(home).read().content.endswith(question)
        async with open_main_session(home, config, Mock()) as main:
            await main.wait_idle()
            assert config.llm.chat.await_count == 5
            await main.send("回来啦", delivery_id="back")
            await main.wait_idle()
            assert config.llm.chat.await_count == 6
            assert question in str(config.llm.chat.await_args.args[0])

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_first_visit_greeting_does_not_offer_choose_activity(tmp_path):
    """Prevent self-directed activity before the user has replied to the opening greeting."""
    async def run():
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        config.llm.chat.side_effect = [
            act("send_message", recipient="user", text="嗨，我是 Konden，最近在忙什么？"),
            act("rest"),
        ]
        async with open_main_session(home, config, Mock()) as main:
            space = (await main.conversation())["space"]
            await main.greet(space)
            await main.wait_idle()
            calls = config.llm.chat.await_args_list
            assert len(calls) == 2
            assert [any(t["function"]["name"] == "choose_activity" for t in c.kwargs["tools"])
                    for c in calls] == [False, False]

    asyncio.run(asyncio.wait_for(run(), timeout=30))

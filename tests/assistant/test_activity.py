import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.main import open_main_session
from konden.assistant.memory import INITIAL_MEMORY
from konden.assistant.personal_memory import personal_memory_store
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome

pytestmark = pytest.mark.usefixtures("manual_self")


def act(name, **arguments):
    call = ToolCall("act", name, json.dumps(arguments, ensure_ascii=False))
    return LLMCallResult(LLMResponse(calls=(call,)), LLMUsage(input_tokens=100, output_tokens=20))


def test_main_tools_stay_stable_across_greeting_reply_rest_and_followup(tmp_path):
    """Prevent transient post-reply tool toggles from invalidating the KV cache prefix."""
    async def run():
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, AsyncMock())
        config.llm.chat.side_effect = [
            act("send_message", recipient="user", text="嗨，我是 Konden，最近在忙什么？"),
            act("rest"),
            act("send_message", recipient="user", text="好，明白。"),
            act("rest"),
            act("send_message", recipient="user", text="欢迎回来"),
            act("rest"),
        ]
        async with open_main_session(home, config, Mock()) as main:
            space = (await main.conversation())["space"]
            await main.greet(space)
            await main.wait_idle()
            assert personal_memory_store(home).read().content == INITIAL_MEMORY

            await main.send("你好", delivery_id="hello")
            await main.wait_idle()
            await main.send("回来啦", delivery_id="back")
            await main.wait_idle()

            calls = config.llm.chat.await_args_list
            assert len(calls) == 6
            tool_lists = [c.kwargs["tools"] for c in calls]
            assert all(tools == tool_lists[0] for tools in tool_lists[1:])
            names = {tool["function"]["name"] for tool in tool_lists[0]}
            assert names.isdisjoint({"choose_activity", "keep_question"})

    asyncio.run(asyncio.wait_for(run(), timeout=30))

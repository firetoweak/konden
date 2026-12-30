import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage
from konden.mcp.workspace_actor import Batch, run


@pytest.mark.parametrize("bad_line", ["click -1 0", "click 80 20", "drag 0 0 1 60", "scroll 4 5 181",
                                      "type 123\t456", "click 12 13 extra", "done 未核对"])
def test_bad_stream_tail_never_replays_or_claims_earlier_input(bad_line):
    commands = []
    batch = Batch(80, 60, commands.append)
    batch.feed("cl")
    batch.feed("ick 12 3\r")
    assert commands == []
    batch.feed("\n" + bad_line + "\nenter 不能提交\n")
    assert commands == [{"op": "click", "args": [12, 3]}]
    batch.finish()
    assert batch.error and not batch.result


def test_short_task_keeps_model_and_context_but_does_not_resend_identical_pixels_as_a_new_frame():
    replies = iter(["type 北 京\nenter 42", "scroll 10 11 -60", "done 页面显示北京"])
    seen = []
    commands = []
    task = {"model": "vllm/vision", "effort": "high", "goal": "筛选北京"}

    async def chat(messages, model, *, reasoning_effort, on_content_delta):
        assert (model, reasoning_effort) == ("vllm/vision", "high")
        seen.append(deepcopy(messages))
        text = next(replies)
        on_content_delta(text)
        return LLMCallResult(LLMResponse(content=text), LLMUsage(input_tokens=80, output_tokens=6))

    capture = AsyncMock(side_effect=[{"width": 80, "height": 60, "png": png, "skipped": False}
                                     for png in ("a", None, "b")])
    result = asyncio.run(run(AsyncMock(chat=chat), task, capture, commands.append))
    assert result == {"status": "done", "summary": "页面显示北京"}
    assert commands == [{"op": "type", "args": ["北 京"]}, {"op": "type", "args": ["42\n"]},
                        {"op": "scroll", "args": [10, 11, -60]}]
    assert seen[0] == seen[1][:2] and seen[1] == seen[2][:4]
    assert [len(turn[-1]["content"]) for turn in seen] == [2, 1, 2]
    assert "相同" in seen[1][-1]["content"][0]["text"]


def test_text_only_model_that_ignores_the_protocol_stops_without_using_another_model():
    def ungrounded(messages, model, *, reasoning_effort, on_content_delta):
        assert model == "vllm/text"
        on_content_delta("看不到截图，请描述一下。")
        return LLMCallResult(LLMResponse(content="看不到截图，请描述一下。"),
                             LLMUsage(input_tokens=12, output_tokens=9))

    chat = AsyncMock(side_effect=ungrounded)
    task = {"model": "vllm/text", "effort": None, "goal": "填写，不提交"}
    frame = {"width": 80, "height": 60, "png": "a", "skipped": False}
    commands = []
    result = asyncio.run(run(AsyncMock(chat=chat), task, AsyncMock(return_value=frame), commands.append))
    assert "已停止" in result["error"]
    assert chat.await_count == 2 and commands == []


def test_bare_pause_is_terminal_even_after_an_action_or_before_more_text():
    commands = []
    batch = Batch(80, 60, commands.append)
    batch.feed("click 8 9\npau")
    batch.feed("se\nenter 不应提交")
    batch.finish()
    assert batch.result["status"] == "pause" and "未说明" in batch.result["summary"]
    assert commands == [{"op": "click", "args": [8, 9]}]

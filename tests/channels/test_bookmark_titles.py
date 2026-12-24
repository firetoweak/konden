"""标题请求不能改变主线，或把旧收藏的迟到标题挂在新收藏上。"""
import asyncio
from threading import Event
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from konden.assistant.bookmark_titles import _title, title_request
from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMTransientError, LLMUsage
from konden.paths import KondenHome
from tests.assistant.test_fork import result
from tests.assistant.test_main_session import reply

pytestmark = pytest.mark.usefixtures("manual_self")


def test_title_prefix_follows_only_the_selected_path_until_rollover():
    messages = {i: {"parent": i-1, "text": str(i)*600, "user": True} for i in range(1, 9)}
    messages[9] = {"parent": 2, "text": "另一分支", "user": False}
    assert title_request(messages, 6)[:-1] == title_request(messages, 5)
    assert title_request(messages, 9)[:-1] == title_request(messages, 2)
    assert title_request(messages, 8)[:-1] == title_request(messages, 7)
    assert title_request(messages, 7)[1:3] == title_request(messages, 6)[-2:]


def test_title_removes_wrapping_and_caps_characters_without_splitting_code_points():
    llm = AsyncMock()
    config = AssistantConfig("openai/test", 200000, llm, reasoning_effort="high")
    messages = {"m": {"text": "怎么防止 OFFSET 分页重复", "parent": None, "user": True}}
    for content, expected in [
        ("“分页  去重。”", "分页 去重"),
        ("PostgreSQL游标分页", "PostgreSQL"),
        ("标题\n额外解释", None),
    ]:
        llm.chat.return_value = LLMCallResult(LLMResponse(content=content), LLMUsage(20, 15))
        assert asyncio.run(_title(config, "titles", messages, "m")) == expected
        assert llm.chat.await_args.kwargs["reasoning_effort"] == "high"


def test_restart_only_retries_missing_titles_and_keeps_them_out_of_main(tmp_path):
    home = KondenHome(tmp_path)
    llm = AsyncMock()
    attempts, requests = [], []
    failed = Event()

    async def chat(messages, model, *, tools, session_id, **kwargs):
        if tools is not None:
            requests.append((session_id, messages))
            if len(requests) == 1:
                return result("send_message", recipient="user", text="西湖", bookmark=True)
            return reply("带伞")
        attempts.append((session_id, messages))
        if len(attempts) == 2:
            failed.set()
            raise LLMTransientError("offline")
        title = "杭州行程" if len(attempts) == 1 else "周日天气"
        return LLMCallResult(LLMResponse(content=title), LLMUsage(20, 5))

    llm.chat.side_effect = chat

    def browser():
        app = create_app(home, AssistantConfig("openai/test", 200000, llm), tmp_path)
        return TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"})

    def wait_title(client, key):
        for _ in range(5):
            view = client.get("/api/conversation").json()
            if title := view["messages"][key].get("bookmarkTitle"):
                return title
            client.get("/api/conversation", params={"space": view["space"], "after": view["revision"]})
        raise AssertionError("未收到标题")

    def send(client, text):
        client.post("/api/send", json={"text": text, "delivery_id": text}).raise_for_status()
        client.portal.call(client.app.state.main.wait_idle)
        return client.get("/api/conversation").json()["head"]

    with browser() as client:
        first = send(client, "杭州去哪")
        assert wait_title(client, first) == "杭州行程"
        second = send(client, "周日下雨怎么办")
        client.post("/api/bookmark", json={"message": second, "saved": True, "delivery_id": "pin"}).raise_for_status()
        assert failed.wait(5)
        assert second in client.get("/api/conversation").json()["marks"]
    with browser() as client:
        assert wait_title(client, second) == "周日天气"
        assert wait_title(client, first) == "杭州行程"
        send(client, "记下了")
    assert len(attempts) == 3 and attempts[1] == attempts[2]
    assert attempts[0][0] == attempts[1][0] != requests[0][0]
    assert attempts[1][1][:len(attempts[0][1])] == attempts[0][1]
    assert "杭州行程" not in str(requests) and "周日天气" not in str(requests)

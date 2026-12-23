import json
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.paths import KondenHome
from tests.assistant.test_fork import result
from tests.assistant.test_main_session import reply

pytestmark = pytest.mark.usefixtures("manual_self")


def test_failed_delivery_is_filterable_and_its_correction_is_a_separate_call(tmp_path):
    llm = AsyncMock()
    llm.chat.side_effect = [
        result("ask_user", question="是否保留？", options=["是", " 是 "]),
        result("ask_user", question="是否保留？", options=["是", "否"]),
    ]
    app = create_app(KondenHome(tmp_path), AssistantConfig("openai/test", 200000, llm), tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"}) as client:
        client.post("/api/send", json={"text": "请提问", "delivery_id": "one"}).raise_for_status()
        client.portal.call(client.app.state.main.wait_idle)
        rows = client.get("/api/trace").json()["entries"]
        calls = [r for r in rows if r["kind"] == "tool" and r["title"] == "ask_user"]
        assert [call["status"] for call in calls] == ["failed", "passed"]
        detail = client.get(f"/api/trace/detail?seq={calls[0]['sequence']}&command=0").json()
        assert detail["outcome"]["status"] == "rejected"


def test_trace_reads_the_original_exchange_without_replaying_or_exposing_unrelated_data(tmp_path):
    home = KondenHome(tmp_path)
    llm = AsyncMock()
    llm.chat.return_value = reply("一次回复")
    app = create_app(home, AssistantConfig("openai/test", 200000, llm), tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"}) as client:
        text = "只存在于这次请求里" + "abc123" * 23000
        client.post("/api/send", json={"text": text, "delivery_id": "one"}).raise_for_status()
        main = client.app.state.main
        client.portal.call(main.wait_idle)
        state = client.get("/api/conversation").json()
        anchor = state["head"]
        for i in range(100):
            client.post("/api/bookmark", json={"message": anchor, "saved": i % 2 == 0,
                                               "delivery_id": str(i)}).raise_for_status()
        recent = client.get("/api/trace").json()
        start = recent["first"]
        assert start > 1
        assert client.get(f"/api/trace?before={start}").json()["end"] == start - 1
        page = client.get("/api/trace", params={"anchor": anchor}).json()
        assert len(json.dumps(page)) < 50000
        rows = page["entries"]
        sent = page["focus"]
        seq = client.get(f"/api/trace/detail?seq={sent}").json()["model"]
        calls = [r for r in rows if r["kind"] == "tool" and r["title"] == "send_message"]
        assert len(calls) == 1
        call = calls[0]
        assert call["sequence"] == seq and call["end"] >= call["start"] and call["status"] == "passed"
        assert call["preview"] == "一次回复" and call["result"]
        tool = client.get(f"/api/trace/detail?seq={seq}&command=0").json()
        assert tool["arguments"]["text"] == "一次回复" and tool["outcome"]["status"] == "succeeded"
        assert client.get(f"/api/trace/detail?seq={seq}&command=500").status_code == 404
        archive = client.get(f"/api/trace/archive?seq={seq}").json()
        assert text in json.dumps(archive["request"]["messages"], ensure_ascii=False)
        assert archive["response"]["calls"][0]["name"] == "send_message"
        assert archive["usage"]["input_tokens"] == 100
        assert client.get(f"/api/trace/archive?seq={sent}").status_code == 404
        assert client.get(f"/api/trace?trail={seq}").status_code == 404
        assert client.get("/api/trace?trail=../other").status_code == 422
        assert client.get("/api/trace").json() == recent
        assert sum(call.kwargs["tools"] is not None for call in llm.chat.await_args_list) == 1

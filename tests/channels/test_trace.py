import json
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.paths import KondenHome
from tests.assistant.test_main_session import reply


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
        for i in range(52):
            client.post("/api/bookmark", json={"message": anchor, "saved": i % 2 == 0,
                                               "delivery_id": str(i)}).raise_for_status()
        recent = client.get("/api/trace").json()["rows"]
        start = recent[0]["seq"]
        assert start > 1
        assert client.get(f"/api/trace?before={start}").json()["rows"][-1]["seq"] == start - 1
        page = client.get("/api/trace", params={"anchor": anchor}).json()
        assert len(json.dumps(page)) < 50000
        rows = page["rows"]
        sent = next(row for row in rows if row["fact"] == "bot.user_message_sent")
        assert page["focus"] == sent["seq"]
        seq = client.get(f"/api/trace/detail?seq={sent['seq']}").json()["model"]
        result = next(row for row in rows if row["tool"] == "send_message" and row["status"])
        assert result["model"] == seq and result["started"] and result["status"] == "succeeded"
        archive = client.get(f"/api/trace/archive?seq={seq}").json()
        assert text in json.dumps(archive["request"]["messages"], ensure_ascii=False)
        assert archive["response"]["calls"][0]["name"] == "send_message"
        assert archive["usage"]["input_tokens"] == 100
        assert client.get(f"/api/trace/archive?seq={sent['seq']}").status_code == 404
        assert client.get(f"/api/trace?trail={seq}").status_code == 404
        assert client.get("/api/trace?trail=../other").status_code == 422
        assert client.get("/api/trace").json()["rows"] == recent
        llm.chat.assert_awaited_once()

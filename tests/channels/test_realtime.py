from base64 import b64encode
from io import BytesIO
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from konden.assistant import realtime
from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.paths import KondenHome
from tests.assistant.test_session_commands_process import action

pytestmark = pytest.mark.usefixtures("manual_self")


def desktop(home, llm):
    config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
    return TestClient(create_app(home, config, home.root), base_url="http://localhost",
                      client=("127.0.0.1", 43210), headers={"X-Konden": "1", "Origin": "http://localhost"})


def observations(client):
    main = client.app.state.main
    events = client.portal.call(main._host.store.journal("main").snapshot, "main")
    return [event for event in events if realtime.kind_of(event.payload)]


def scene(kind, delivery, **data):
    return {"kind": kind, "delivery_id": delivery, "observed_at": "2026-12-23T12:00:00Z", **data}


def test_click_image_and_targets_reach_the_model_once_without_a_chat_message(tmp_path):
    llm = AsyncMock()
    llm.chat.return_value = action("rest")
    picture = BytesIO()
    Image.new("RGB", (4, 4), "blue").save(picture, format="JPEG")
    encoded = b64encode(picture.getvalue()).decode()
    frame = scene("change", "second", tab="B", change="点击", screenshot=encoded,
                  elements=[{"id": 7, "role": "button", "label": "确定"}])
    with desktop(KondenHome(tmp_path), llm) as client:
        assert client.post("/api/realtime", json=scene("start", "first")).status_code == 204
        assert client.post("/api/realtime", json={**frame, "screenshot": "invalid"}).status_code == 422
        llm.chat.assert_not_called()
        for _ in range(2):
            assert client.post("/api/realtime", json=frame).status_code == 204
            client.portal.call(client.app.state.main.wait_idle)
        assert len(observations(client)) == 2
        event = observations(client)[-1]
        assert len(event.artifact_refs) == 1
        assert "screenshot" not in event.payload.data["scene"]
        assert not client.get("/api/conversation").json()["messages"]
        llm.chat.assert_awaited_once()
        messages = llm.chat.await_args.args[0]
        assert "确定" in str(messages) and "data:image/jpeg;base64," in str(messages)
        assert event.payload.data["scene"]["elements"][0]["id"] == 7


def test_pause_end_and_restart_discard_old_page_events(tmp_path):
    home = KondenHome(tmp_path)
    llm = AsyncMock()
    llm.chat.return_value = action("rest")
    with desktop(home, llm) as client:
        for kind in ["stop", "start", "pause", "change", "voice", "stop", "change", "start"]:
            assert client.post("/api/realtime", json=scene(kind, f"{kind}-{len(observations(client))}")).status_code == 204
        assert [realtime.kind_of(e.payload) for e in observations(client)] == ["start", "pause", "stop", "start"]
    with desktop(home, llm) as client:
        assert realtime.kind_of(observations(client)[-1].payload) == "stop"
        assert client.post("/api/realtime", json=scene("change", "old")).status_code == 204
        assert len(observations(client)) == 5
        llm.chat.assert_not_called()

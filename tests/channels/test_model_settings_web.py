import asyncio
from functools import partial
from threading import Event
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from konden.channels.web import create_app
from konden.config import INITIAL_CONFIG, AssistantConfig, write_json
from konden.llm.api import LLMCallResult, LLMResponse
from konden.llm.config import ModelConfig, initial_connections
from konden.mcp.bundled import IMAGE_SERVER_ID, OPENAI_SERVER_ID, create_bundled_servers
from konden.paths import KondenHome
from tests.assistant.test_main_session import reply
from tests.assistant.test_session_commands_process import action
from thinllm.errors import ChatGPTReauthorizationRequired

API = "/api/model-settings"


def browser(home, llm):
    config = AssistantConfig("", 50000, llm, use_model_settings=True)
    return TestClient(create_app(home, config, home.root), base_url="http://localhost", headers={"X-Konden": "1"})


def test_first_setup_then_switch_during_request_and_restart(tmp_path):
    home = KondenHome(tmp_path)
    write_json(home.config_path, INITIAL_CONFIG)
    started, release = Event(), Event()
    llm = AsyncMock()
    reviews = []

    async def chat(messages, model, **options):
        if "你的通信地址是 self" in messages[0]["content"]:
            reviews.append((model, options.get("reasoning_effort")))
            return action("rest")
        if model == "vllm/first" and not started.is_set():
            started.set()
            assert await asyncio.to_thread(release.wait, 10)
            # Correct the rejected response in the same decision, even after a settings change.
            sleep = action("rest")
            return LLMCallResult(LLMResponse(content="收到", calls=sleep.response.calls), sleep.usage)
        return reply("收到")

    llm.chat.side_effect = chat
    first = ModelConfig("vllm/first", 50000).to_dict()
    second = ModelConfig("vllm/second", 64000, "high").to_dict()
    message = {"text": "你好", "delivery_id": "one"}
    with browser(home, llm) as client:
        assert client.post("/api/send", json=message).status_code == 400
        config = {"model": {"default": first["model"], "candidates": [first]}}
        state = client.post(API, json=config).json()
        assert state.keys() == {"config", "providers"} and state["config"] == config
        assert client.get(API).json() == state
        assert client.post(API + "/select", json={"model": first["model"]}).status_code in (404, 405)
        client.portal.call(client.app.state.main._host.workers.wait_idle, "self")
        assert reviews == []
        client.portal.call(client.app.state.main.dreams.request, "first-review")
        client.portal.call(client.app.state.main._host.workers.wait_idle, "self")
        assert reviews == [("vllm/first", None)]
        assert client.post("/api/send", json=message).status_code == 204
        assert started.wait(10)
        try:
            client.app.state.main.models.catalog = AsyncMock(return_value=[
                {"model": second["model"], "reasoning_levels": ["high"]},
            ])
            config = {"model": {"default": second["model"], "candidates": [second]}}
            assert client.post(API, json=config).json()["config"] == config
        finally:
            release.set()
        client.portal.call(client.app.state.main.wait_idle)
        assert client.post("/api/send", json={**message, "delivery_id": "two"}).status_code == 204
        client.portal.call(client.app.state.main.wait_idle)
        assert [(call.args[1], call.kwargs.get("reasoning_effort")) for call in llm.chat.await_args_list
                if "你的通信地址是 self" not in call.args[0][0]["content"]] == [
                    ("vllm/first", None), ("vllm/first", None), ("vllm/second", "high")]
    with browser(home, llm) as client:
        client.portal.call(client.app.state.main.dreams.request, "second-review")
        client.portal.call(client.app.state.main._host.workers.wait_idle, "self")
        assert reviews == [("vllm/first", None), ("vllm/second", "high")]
        assert client.post(API, json=INITIAL_CONFIG).json()["config"] == INITIAL_CONFIG
        assert client.post("/api/send", json={**message, "delivery_id": "three"}).status_code == 400
        assert not (home.runtime_sessions_root / "models.json").exists()


@pytest.mark.usefixtures("manual_self")
def test_expired_chatgpt_authorization_allows_switching_model_and_retrying(tmp_path):
    home = KondenHome(tmp_path)
    expired, usable = [ModelConfig(model, 50000).to_dict() for model in ("openai-chatgpt/expired", "vllm/usable")]
    write_json(home.config_path, {"model": {"default": expired["model"], "candidates": [expired, usable]}})
    llm = AsyncMock()

    async def chat(messages, model, **options):
        if model == expired["model"]:
            raise ChatGPTReauthorizationRequired("ChatGPT 授权已失效，请重新授权。")
        return reply("已恢复")

    llm.chat.side_effect = chat
    with browser(home, llm) as client:
        main = client.app.state.main
        client.portal.call(partial(main.send, "你好", delivery_id="one"))
        client.portal.call(main.wait_idle)
        assert "供应商连接" in client.get("/api/conversation").json()["failure"]
        assert client.post(API, json={"model": {"default": usable["model"], "candidates": [usable]}}).status_code == 200
        assert client.post("/api/retry").status_code == 204
        client.portal.call(main.wait_idle)
        view = client.get("/api/conversation").json()
        assert view["failure"] is None
        assert [message["text"] for message in view["messages"].values()] == ["你好", "已恢复"]
        assert [call.args[1] for call in llm.chat.await_args_list] == [expired["model"], usable["model"]]


def test_shared_connection_keeps_capability_preferences_in_local_home(tmp_path):
    home = KondenHome(tmp_path / "new", tmp_path / "old" / "connections.json")
    connections = initial_connections()
    connections["openai"]["api_key"] = "private-key"
    write_json(home.connections_path, connections)
    before = home.connections_path.read_bytes()
    write_json(home.config_path, INITIAL_CONFIG)
    servers = create_bundled_servers(home)
    with browser(home, AsyncMock()) as client:
        assert "private-key" not in client.get(API).text
        for route, body, server_id, filename in (
            ("/search", {"provider": "openai", "openai_model": "openai/gpt-5"}, OPENAI_SERVER_ID, "search.json"),
            ("/images", {"model": "openai/gpt-image-1"}, IMAGE_SERVER_ID, "image-generation.json"),
        ):
            for enabled in (True, False):
                value = {**body, "enabled": enabled}
                assert client.post(API + route, json=value).json() == value
                assert client.get(API + route).json() == value
                server = next(item for item in servers() if item.id == server_id)
                assert server.enabled is enabled
                assert str(home.root / filename) in server.transport_config.args
                assert str(home.connections_path) in server.transport_config.args
                assert not (home.connections_path.parent / filename).exists()
    assert home.connections_path.read_bytes() == before


def test_computer_use_selection_survives_restart_and_cannot_be_removed_in_use(tmp_path):
    home = KondenHome(tmp_path)
    main = ModelConfig("vllm/main", 50000).to_dict()
    vision = ModelConfig("vllm/vision", 64000).to_dict()
    settings = {"default": main["model"], "candidates": [main, vision]}
    write_json(home.config_path, {"model": settings})
    with browser(home, AsyncMock()) as client:
        assert client.get(API).json()["config"] == {"model": settings}
        pinned = {"model": {**settings, "computer_use": vision["model"]}}
        assert client.post(API, json=pinned).json()["config"] == pinned
    with browser(home, AsyncMock()) as client:
        assert client.get(API).json()["config"] == pinned
        invalid = {"model": {**pinned["model"], "candidates": [main]}}
        assert client.post(API, json=invalid).status_code == 400
        assert client.get(API).json()["config"] == pinned
        assert client.post(API, json={"model": settings}).json()["config"] == {"model": settings}

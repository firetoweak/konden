"""供应商编辑不能泄露或跨地址沿用凭据。"""
from fastapi.testclient import TestClient

from konden.channels.web import create_app
from konden.config import AssistantConfig, write_json
from konden.llm.config import initial_connections, load_connections
from konden.paths import KondenHome


def test_connection_replacement_and_redaction(tmp_path):
    home = KondenHome(tmp_path)
    original = initial_connections()
    original["openai-chatgpt"]["auth_file"] = str(tmp_path / "private.json")
    write_json(home.connections_path, original)
    app = create_app(home, AssistantConfig("", 50000, None, use_model_settings=True), tmp_path)
    origin = "http://127.0.0.1:8765"
    client = TestClient(app, base_url=origin, client=("127.0.0.1", 4567), headers={"X-Konden": "1"})
    url = "/api/connections/"
    key = {"api_key": "example-secret"}
    assert client.post(url + "openai", json=key).status_code == 403
    client.headers["Origin"] = origin
    for name, body in [("openai-chatgpt", key), ("unknown", key), ("openai", {**key, "base_url": "http://x"}),
                       ("ollama", {**key, "base_url": "https://example-secret@localhost/v1"}),
                       ("vllm", {**key, "base_url": "http://localhost:99999/v1"})]:
        error = client.post(url + name, json=body)
        assert error.status_code == 400 and "example-secret" not in error.text
    assert load_connections(home.connections_path) == original
    saved = client.post(url + "openai", json=key)
    assert "example-secret" not in saved.text and "private.json" not in saved.text
    assert saved.json()["providers"]["openai"]["configured"]
    assert client.get("/api/connections").json() == saved.json()
    local = url + "ollama"
    first = client.post(local, json={**key, "base_url": "http://localhost:7777/v1"})
    assert first.json()["providers"]["ollama"]["has_key"] and "example-secret" not in first.text
    replacement = {"api_key": "", "base_url": "http://localhost:7778/v1"}
    client.post(local, json=replacement).raise_for_status()
    assert load_connections(home.connections_path) == {**original, "openai": key, "ollama": replacement}
    assert not client.post(local, json={"remove": True}).json()["providers"]["ollama"]["configured"]

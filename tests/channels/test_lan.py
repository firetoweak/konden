from secrets import token_hex
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from konden.channels.web import create_app


def test_lan_browser_requires_login_and_keeps_local_boundaries(tmp_path):
    (tmp_path / "index.html").write_text("konden")
    password = token_hex(8)
    app = create_app(None, None, tmp_path, lan_password=password)
    app.state.main = Mock(conversation=AsyncMock(return_value={"messages": []}))
    origin = "http://192.168.1.20:8765"
    client = TestClient(app, base_url=origin, client=("192.168.1.21", 50000))
    challenge = client.get("/")
    assert challenge.status_code == 401 and "Basic" in challenge.headers["www-authenticate"]
    assert client.get("/", headers={"Host": "localhost:8765"}).status_code == 400
    client.headers.update({"X-Konden": "1", "Origin": origin})
    assert client.get("/api/conversation", auth=("konden", "wrong")).status_code == 401
    client.auth = ("konden", password)
    assert client.get("/").text == "konden"
    assert client.get("/api/conversation").json() == {"messages": []}
    assert client.get("/api/conversation", headers={"Origin": "http://other"}).status_code == 403
    assert client.get("/api/connections").status_code == 403
    assert client.post("/api/internal/events").status_code == 403
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(
        "ws://192.168.1.20:8765/api/dictation", subprotocols=["konden.dictation.v2"],
    ):
        pytest.fail("remote browser reached dictation")

    local = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))
    assert local.get("/", headers={"Host": "localhost:8765"}).status_code == 200

def test_lan_dictation_requires_authenticated_same_origin_wss(tmp_path, monkeypatch):
    from konden.media import doubao

    monkeypatch.setattr(doubao, "api_key", lambda _: token_hex(8))
    password = token_hex(8)
    app = create_app(Mock(), None, tmp_path, lan_password=password)
    origin = "https://192.168.1.20"
    client = TestClient(app, base_url=origin, client=("192.168.1.21", 50000))

    def connect(source):
        return client.websocket_connect("wss://192.168.1.20/api/dictation", headers={"origin": source},
                                        subprotocols=["konden.dictation.v2"])

    with pytest.raises(WebSocketDisconnect), connect(origin):
        pytest.fail("anonymous dictation")
    client.auth = ("konden", password)
    with pytest.raises(WebSocketDisconnect), connect("https://other"):
        pytest.fail("cross-origin dictation")
    with connect(origin) as socket:
        assert socket.receive_json() == {"type": "configured"}

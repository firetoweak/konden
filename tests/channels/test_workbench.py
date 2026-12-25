"""Tests for read-only workbench file browsing and embedded live browser CDP bridge."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from konden.channels import workbench
from konden.channels.live_browser import normalize_browser_url
from konden.paths import KondenHome


class _FakeLiveBrowser:
    def __init__(self) -> None:
        self.navigated: list[str] = []
        self.events: list[tuple[str, object]] = []
        self.closed = False

    async def subscribe(self) -> asyncio.Queue[dict[str, object]]:
        q: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        q.put_nowait({"type": "frame", "data": "ZmFrZQ==", "width": 800, "height": 600, "url": "https://example.com", "title": "Example"})
        return q

    async def unsubscribe(self, _q: asyncio.Queue[dict[str, object]]) -> None:
        self.events.append(("unsubscribe", True))

    async def navigate(self, url: str) -> dict[str, object]:
        normalized = normalize_browser_url(url)
        self.navigated.append(normalized)
        return {"url": normalized, "error": None}

    async def go_back(self) -> None:
        self.events.append(("back", True))

    async def go_forward(self) -> None:
        self.events.append(("forward", True))

    async def reload(self) -> None:
        self.events.append(("reload", True))

    async def resize(self, width: int, height: int) -> None:
        self.events.append(("resize", (width, height)))

    async def mouse_event(self, event_type: str, x: float, y: float, **_kw: object) -> None:
        self.events.append(("mouse", (event_type, x, y)))

    async def key_event(self, event_type: str, **_kw: object) -> None:
        self.events.append(("key", event_type))

    async def insert_text(self, text: str) -> None:
        self.events.append(("text", text))

    async def inspect_element(self, x: float, y: float, *, hover_only: bool) -> dict[str, object]:
        base: dict[str, object] = {
            "selector": "#submit-btn",
            "tag": "button",
            "rect": {"x": x, "y": y, "width": 120, "height": 36},
            "viewport": {"width": 800, "height": 600},
        }
        if not hover_only:
            base.update({
                "url": "https://example.com/checkout",
                "title": "Checkout",
                "xpath": '//*[@id="submit-btn"]',
                "text": "提交",
                "html_snippet": '<button id="submit-btn">提交</button>',
                "computed_styles": {"display": "inline-block"},
                "console_errors": ["TypeError: undefined"],
                "network_failures": ["500 https://example.com/api/pay"],
            })
        return base

    async def aclose(self) -> None:
        self.closed = True


def _make_app(
    tmp_path: Path,
    workspace: Path,
    *,
    client_host: str = "127.0.0.1",
    fake_browser: _FakeLiveBrowser | None = None,
) -> tuple[TestClient, _FakeLiveBrowser]:
    home = KondenHome(tmp_path / "home")
    app = FastAPI()

    async def workspace_directory() -> Path:
        return workspace.resolve()

    app.state.main = SimpleNamespace(workspace_directory=workspace_directory)
    browser = fake_browser or _FakeLiveBrowser()
    workbench.mount_workbench(app, home, live_browser=browser)  # type: ignore[arg-type]
    return TestClient(app, base_url="http://127.0.0.1:8765", client=(client_host, 50000)), browser


def test_normalize_browser_url_handles_domains_localhost_and_rejects_unsafe():
    assert normalize_browser_url("") == "about:blank"
    assert normalize_browser_url("example.com/docs") == "https://example.com/docs"
    assert normalize_browser_url("127.0.0.1:8089") == "http://127.0.0.1:8089"
    assert normalize_browser_url("localhost:3000/app") == "http://localhost:3000/app"
    for bad in ("file:///C:/Windows/win.ini", "javascript:alert(1)", "not a url", "plainword"):
        with pytest.raises(ValueError):
            normalize_browser_url(bad)


def test_workbench_lists_and_reads_workspace_files_while_blocking_escape(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "docs").mkdir(parents=True)
    (workspace / "docs" / "plan.md").write_text("# Plan\nhello", encoding="utf-8")
    (workspace / ".git").mkdir()
    (workspace / ".git" / "config").write_text("secret", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("nope", encoding="utf-8")

    client, _ = _make_app(tmp_path, workspace)
    root_listing = client.get("/api/workbench/files")
    assert root_listing.status_code == 200
    payload = root_listing.json()
    assert payload["path"] == ""
    assert payload["parent"] is None
    assert [entry["name"] for entry in payload["entries"]] == ["docs"]

    sub_listing = client.get("/api/workbench/files", params={"path": "docs"})
    assert sub_listing.status_code == 200
    assert sub_listing.json()["parent"] == ""
    assert sub_listing.json()["entries"][0]["path"] == "docs/plan.md"

    file_resp = client.get("/api/workbench/file", params={"path": "docs/plan.md"})
    assert file_resp.status_code == 200
    assert "# Plan" in file_resp.text

    for bad in ("../outside.txt", "/etc/passwd", "docs/../../outside.txt"):
        assert client.get("/api/workbench/files", params={"path": bad}).status_code == 403
        assert client.get("/api/workbench/file", params={"path": bad}).status_code == 403


def test_workbench_browser_navigate_and_ws_protocol_with_local_boundary(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    client, fake = _make_app(tmp_path, workspace)
    headers = {"Origin": "http://127.0.0.1:8765"}

    assert client.post("/api/workbench/browser/navigate", json={"url": "file:///etc/passwd"}, headers=headers).status_code == 422

    ok = client.post("/api/workbench/browser/navigate", json={"url": "127.0.0.1:8089"}, headers=headers)
    assert ok.status_code == 200
    assert ok.json() == {"ok": True, "url": "http://127.0.0.1:8089", "error": None}
    assert fake.navigated == ["http://127.0.0.1:8089"]

    remote_client, _ = _make_app(tmp_path, workspace, client_host="192.168.1.25")
    assert remote_client.post("/api/workbench/browser/navigate", json={"url": "https://example.com"}, headers=headers).status_code == 403

    with client.websocket_connect("ws://127.0.0.1:8765/api/workbench/browser/ws", headers=headers) as ws:
        frame = ws.receive_json()
        assert frame["type"] == "frame"
        assert frame["url"] == "https://example.com"

        ws.send_json({"type": "hover", "x": 100, "y": 50})
        hover = ws.receive_json()
        assert hover["type"] == "hover"
        assert hover["element"]["selector"] == "#submit-btn"

        ws.send_json({"type": "pick", "requestId": 7, "x": 100, "y": 50})
        picked = ws.receive_json()
        assert picked["type"] == "picked"
        assert picked["requestId"] == 7
        assert picked["element"]["xpath"] == '//*[@id="submit-btn"]'
        assert picked["element"]["console_errors"] == ["TypeError: undefined"]

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("ws://127.0.0.1:8765/api/workbench/browser/ws", headers={"Origin": "https://evil.example"}):
            pass

    with pytest.raises(WebSocketDisconnect):
        with remote_client.websocket_connect("ws://127.0.0.1:8765/api/workbench/browser/ws", headers=headers):
            pass

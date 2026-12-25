"""Tests for read-only workbench file browsing and local interactive browser launching."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from konden.channels import workbench
from konden.paths import KondenHome


def _make_app(tmp_path: Path, workspace: Path, *, client_host: str = "127.0.0.1") -> TestClient:
    home = KondenHome(tmp_path / "home")
    app = FastAPI()

    async def workspace_directory() -> Path:
        return workspace.resolve()

    app.state.main = SimpleNamespace(workspace_directory=workspace_directory)
    workbench.mount_workbench(app, home)
    return TestClient(app, base_url="http://127.0.0.1:8765", client=(client_host, 50000))


def test_workbench_lists_and_reads_workspace_files_while_blocking_escape(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "docs").mkdir(parents=True)
    (workspace / "docs" / "plan.md").write_text("# Plan\nhello", encoding="utf-8")
    (workspace / ".git").mkdir()
    (workspace / ".git" / "config").write_text("secret", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("nope", encoding="utf-8")

    client = _make_app(tmp_path, workspace)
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


def test_workbench_browser_open_validates_url_and_uses_persistent_profile(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fake_chrome = tmp_path / "chrome.exe"
    fake_chrome.write_bytes(b"")
    monkeypatch.setattr(workbench, "chrome_executable", lambda: fake_chrome)
    launched: list[tuple[Path, Path, str]] = []
    monkeypatch.setattr(
        workbench,
        "_launch_chrome",
        lambda exe, profile, url: launched.append((exe, profile, url)),
    )

    client = _make_app(tmp_path, workspace)
    headers = {"Origin": "http://127.0.0.1:8765"}

    bad = client.post("/api/workbench/browser/open", json={"url": "file:///C:/Windows/win.ini"}, headers=headers)
    assert bad.status_code == 422

    ok = client.post("/api/workbench/browser/open", json={"url": "https://example.com"}, headers=headers)
    assert ok.status_code == 200
    assert ok.json() == {"ok": True, "url": "https://example.com"}
    assert len(launched) == 1
    exe, profile, url = launched[0]
    assert exe == fake_chrome
    assert profile == KondenHome(tmp_path / "home").browser_profile_dir
    assert url == "https://example.com"

    remote_client = _make_app(tmp_path, workspace, client_host="192.168.1.25")
    assert remote_client.post("/api/workbench/browser/open", json={"url": "https://example.com"}, headers=headers).status_code == 403

    monkeypatch.setattr(workbench, "chrome_executable", lambda: tmp_path / "missing-chrome.exe")
    missing = client.post("/api/workbench/browser/open", json={"url": ""}, headers=headers)
    assert missing.status_code == 503

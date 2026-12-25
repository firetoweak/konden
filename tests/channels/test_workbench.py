"""Tests for read-only workbench file browsing."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from konden.channels import workbench


def _make_app(workspace: Path) -> TestClient:
    app = FastAPI()

    async def workspace_directory() -> Path:
        return workspace.resolve()

    app.state.main = SimpleNamespace(workspace_directory=workspace_directory)
    workbench.mount_workbench(app)
    return TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


def test_workbench_lists_and_reads_workspace_files_while_blocking_escape(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "docs").mkdir(parents=True)
    (workspace / "docs" / "plan.md").write_text("# Plan\nhello", encoding="utf-8")
    (workspace / ".git").mkdir()
    (workspace / ".git" / "config").write_text("secret", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("nope", encoding="utf-8")

    client = _make_app(workspace)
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

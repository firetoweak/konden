"""Tests for workspace file browsing and independent working copies."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import os
from pathlib import Path
import re
from types import SimpleNamespace
from urllib.parse import unquote

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from konden.assistant.attachments import AttachmentStore
from konden.assistant.external_execution import SOURCE, source_task
from konden.channels import workbench
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted


def _make_app(workspace: Path, home: Path | None = None, *, events=()) -> TestClient:
    app = FastAPI()

    async def workspace_directory() -> Path:
        return workspace.resolve()

    async def workspace_source(path, version):
        return source_task(events, path, version)

    app.state.main = SimpleNamespace(workspace_directory=workspace_directory, workspace_source=workspace_source,
                                     attachments=AttachmentStore(workspace.parent / "attachments"))
    workbench.mount_workbench(app, KondenHome(home or workspace.parent / "home"))
    return TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


def test_workspace_listing_includes_files_after_large_folder_groups(tmp_path):
    """目录排在文件前，按总数裁剪会让文件既不能浏览也搜不到。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for n in range(301):
        (workspace / f"dir-{n:03}").mkdir()
    (workspace / "last.md").write_text("ok", encoding="utf-8")
    entries = _make_app(workspace).get("/api/workbench/files").json()["entries"]
    assert len(entries) == 302
    assert [item["name"] for item in entries[-2:]] == ["dir-300", "last.md"]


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
        assert client.head("/api/workbench/file", params={"path": bad}).status_code == 403


def test_absolute_links_only_translate_workspace_paths_without_probing_external_files(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    client = _make_app(root)

    def relative(path):
        return client.get("/api/workbench/relative", params={"path": str(path)}).json()

    assert relative(root / "代码" / "hello world.py") == "代码/hello world.py"
    outside = tmp_path / "project-other" / "original.py"
    assert relative(outside) is None
    outside.parent.mkdir()
    outside.touch()
    assert relative(outside) is None
    assert relative(root / ".." / "original.py") is None


def test_preview_detects_replacement_even_when_size_and_mtime_match(tmp_path):
    client = _make_app(tmp_path)
    path = tmp_path / "demo.html"
    path.write_bytes(b"old")
    url = "/api/workbench/file?path=demo.html"
    original = client.get(url)
    probe = client.head(url)
    assert probe.content == b""
    assert probe.headers["content-length"] == "3"
    assert probe.headers["etag"] == original.headers["etag"]

    replacement = tmp_path / "next.html"
    replacement.write_bytes(b"new")
    stamp = path.stat().st_mtime_ns
    os.utime(replacement, ns=(stamp, stamp))
    replacement.replace(path)
    assert client.head(url).headers["etag"] != original.headers["etag"]
    path.unlink()
    assert client.head(url).status_code == 404


def test_imports_are_independent_even_for_simultaneous_identically_named_files(tmp_path):
    workspace = tmp_path / "work"
    workspace.mkdir()
    existing = workspace / "计划.md"
    existing.write_bytes(b"keep")
    client = _make_app(workspace)
    store = client.app.state.main.attachments
    ref = store.save_file_stream(BytesIO(b"attachment"), existing.name).attachment_id
    url = "/api/workbench/import"
    with ThreadPoolExecutor(max_workers=2) as pool:
        upload = pool.submit(client.post, url, files={"file": (existing.name, b"local")})
        saved = pool.submit(client.post, url, files={"attachment_id": (None, ref)})
        responses = [upload.result(), saved.result()]
    assert all(response.status_code == 201 for response in responses)
    for response, content in zip(responses, [b"local", b"attachment"], strict=True):
        rel = response.json()["path"]
        assert response.json() == {"path": rel, "name": existing.name, "size": len(content)}
        assert rel.startswith("工作副本/") and rel.endswith("/计划.md")
        preview = client.get("/api/workbench/file", params={"path": rel})
        probe = client.head("/api/workbench/file", params={"path": rel})
        assert preview.content == content
        assert preview.headers["etag"] == response.headers["etag"] == probe.headers["etag"]
        (workspace / rel).write_bytes(b"changed")
    assert existing.read_bytes() == b"keep"
    assert store.read(ref) == b"attachment"


def test_image_import_restores_extension_from_the_owned_raster(tmp_path):
    workspace = tmp_path / "work"
    workspace.mkdir()
    client = _make_app(workspace)
    image = BytesIO()
    Image.new("RGB", (2, 2)).save(image, format="PNG")
    ref = client.app.state.main.attachments.save_image(image.getvalue(), "image/png").attachment_id
    response = client.post("/api/workbench/import", files={"attachment_id": (None, ref)})
    assert response.status_code == 201
    assert response.json()["name"] == "image.png"
    assert (workspace / response.json()["path"]).read_bytes() == image.getvalue()


def test_import_rejects_ambiguous_source_unsafe_names_and_foreign_refs_before_writing(tmp_path):
    workspace = tmp_path / "work"
    workspace.mkdir()
    client = _make_app(workspace)
    foreign = AttachmentStore(tmp_path / "other").save_file_stream(BytesIO(b"private"), "doc.md")
    url = "/api/workbench/import"
    assert client.post(url, files={"attachment_id": (None, foreign.attachment_id)}).status_code == 404
    assert client.post(url, files={"file": ("a", b"a"), "attachment_id": (None, "x")}).status_code == 422
    for unsafe in ("../outside.txt", "nested/file", "a" * 256):
        assert client.post(url, files={"file": (unsafe, b"x")}).status_code == 422
    assert not list(workspace.iterdir())
    if os.name == "nt":
        assert client.post(url, files={"file": ("a" * 255, b"x")}).status_code == 422
        assert not any(path.is_file() for path in workspace.rglob("*"))


def _version(client, path):
    return client.head("/api/workbench/file", params={"path": path}).headers["etag"]


def test_delivery_infers_only_a_unique_source_for_this_version_and_preserves_explicit_choice(tmp_path):
    target = tmp_path / "page.html"
    target.write_bytes(b"first")
    events = []
    client = _make_app(tmp_path, events=events)
    first = _version(client, target.name)
    one, two = ("command_" + char * 32 for char in "ab")

    def finish(task):
        data = {"task": task, "file_versions": {target.name: first}}
        events.append(SimpleNamespace(payload=DomainFactCommitted(f"{SOURCE}.finished", data)))

    def deliver(**params):
        response = client.post("/api/workbench/result", params={"path": target.name, **params},
                               headers={"If-Match": _version(client, target.name)})
        assert response.status_code == 201, response.text
        return response.json().get("task")

    assert deliver() is None
    finish(one)
    assert deliver() == one
    assert deliver(task=two) == two
    finish(two)
    assert deliver() is None
    events.pop()
    target.write_bytes(b"another author")
    assert deliver() is None


def test_delivered_result_survives_replacement_deletion_and_restart_but_cannot_be_relabelled(tmp_path):
    root = tmp_path / "work"
    (root / "docs").mkdir(parents=True)
    home = tmp_path / "user"
    client = _make_app(root, home)
    target = root / "docs" / "行程.pdf"
    target.write_bytes(b"first")
    path = "docs/" + target.name
    version = _version(client, path)
    task = "command_" + "a" * 32
    url = "/api/workbench/result"
    delivered = client.post(url, params={"path": path, "task": task}, headers={"If-Match": version})
    assert delivered.status_code == 201, delivered.text
    receipt = delivered.json()
    assert re.fullmatch("[0-9a-f]{64}", receipt["snapshot"])
    assert receipt == {"snapshot": receipt["snapshot"], "path": path, "task": task, "version": version}
    assert _version(client, path) == version
    assert list(target.parent.iterdir()) == [target]
    target.write_bytes(b"second")
    assert client.get(url, params=receipt).content == b"first"
    target.unlink()
    client = _make_app(root, home)
    response = client.get(url, params=receipt)
    assert response.content == b"first"
    assert response.headers["content-type"] == "application/pdf"
    assert target.name in unquote(response.headers["content-disposition"])
    probe = client.head(url, params=receipt)
    assert probe.status_code == 200 and not probe.content
    assert probe.headers["content-length"] == "5"
    assert probe.headers["etag"] == response.headers["etag"] == version
    for field, value in [("task", "command_" + "b" * 32), ("path", target.name),
                         ("version", '"wrong"'), ("snapshot", "0" * 64)]:
        assert client.get(url, params={**receipt, field: value}).status_code == 404
    assert client.head(url, params={k: v for k, v in receipt.items() if k != "task"}).status_code == 404
    assert _make_app(root / "docs", home).get(url, params=receipt).status_code == 404
    assert _make_app(root, tmp_path / "other").get(url, params=receipt).status_code == 404


def test_result_requires_exact_preview_and_rejects_a_change_during_copy(tmp_path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    home = tmp_path / "user"
    client = _make_app(root, home)
    target = root / "report.txt"
    target.write_bytes(b"original")
    url = "/api/workbench/result"
    params = {"path": target.name}
    headers = {"If-Match": _version(client, target.name)}
    assert client.post(url, params=params).status_code == 428
    assert client.post(url, params=params, headers={"If-Match": "*"}).status_code == 412
    assert client.post(url, params={"path": "../report.txt"}, headers=headers).status_code == 403
    assert client.post(url, params={**params, "task": "fake"}, headers=headers).status_code == 422
    copy = workbench.shutil.copyfileobj

    def edit_while_copying(source, destination):
        copy(source, destination)
        target.write_bytes(b"external edit")

    monkeypatch.setattr(workbench.shutil, "copyfileobj", edit_while_copying)
    assert client.post(url, params=params, headers=headers).status_code == 412
    assert target.read_bytes() == b"external edit"
    assert not any(p.is_file() for p in home.rglob("*"))


def test_result_never_exposes_a_snapshot_inside_the_workspace(tmp_path):
    home = tmp_path / "user"
    client = _make_app(tmp_path, home)
    target = tmp_path / "test.md"
    target.write_bytes(b"content")
    response = client.post("/api/workbench/result", params={"path": target.name},
                           headers={"If-Match": _version(client, target.name)})
    assert response.status_code == 403
    assert not home.exists()


def test_html_delivery_validates_current_file_without_retaining_content(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    home = tmp_path / "user"
    client = _make_app(root, home)
    target = root / "page.HTM"
    params = {"path": target.name, "task": "command_" + "c" * 32}

    def present(version):
        return client.post("/api/workbench/result", params=params, headers={"If-Match": version})

    target.write_bytes(b"first")
    first = _version(client, target.name)
    assert present(first).json() == {**params, "version": first}
    target.write_bytes(b"second revision")
    assert present(first).status_code == 412
    second = _version(client, target.name)
    assert present(second).json() == {**params, "version": second}
    assert target.read_bytes() == b"second revision"
    target.write_bytes(b"\xff")
    assert present(_version(client, target.name)).status_code == 422
    target.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    assert present(_version(client, target.name)).status_code == 413
    assert not any(home.rglob("*"))
    assert list(root.iterdir()) == [target]


def test_save_competing_drafts_preserves_winner_and_historical_result(tmp_path):
    workspace = tmp_path / "project"
    workspace.mkdir()
    doc = workspace / "notes.md"
    doc.write_bytes(b"v1")
    client = _make_app(workspace)
    url = "/api/workbench/file?path=notes.md"
    match = {"If-Match": client.get(url).headers["etag"]}
    receipt = client.post("/api/workbench/result?path=notes.md", headers=match).json()
    assert client.put(url, content="stale").status_code == 428
    drafts = [b"\xef\xbb\xbfa\r\n", b"changed"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda text: client.put(url, headers=match, content=text), drafts))
    assert sorted(r.status_code for r in responses) == [204, 412]
    current = client.get(url)
    winner = next(i for i, r in enumerate(responses) if r.status_code == 204)
    assert current.content == drafts[winner]
    assert current.headers["etag"] == responses[winner].headers["etag"]
    assert client.get("/api/workbench/result", params=receipt).content == b"v1"
    assert list(workspace.iterdir()) == [doc]


def test_save_does_not_replace_external_edits_or_binary_files(tmp_path):
    workspace = tmp_path / "project"
    workspace.mkdir()
    doc = workspace / "demo.html"
    doc.write_bytes(b"original")
    client = _make_app(workspace)
    url = "/api/workbench/file?path=demo.html"
    match = {"If-Match": client.head(url).headers["etag"]}
    for content, status in [(b"\xff", 422), (b"a\0b", 422), (b"x" * (2 * 1024 * 1024 + 1), 413)]:
        assert client.put(url, headers=match, content=content).status_code == status
    doc.write_bytes(b"agent edit")
    assert client.put(url, headers=match, content=b"old draft").status_code == 412
    assert doc.read_bytes() == b"agent edit"
    doc.write_bytes(b"\xff")
    match = {"If-Match": client.head(url).headers["etag"]}
    assert client.put(url, headers=match, content=b"text").status_code == 422
    assert doc.read_bytes() == b"\xff"
    assert client.put("/api/workbench/file?path=../demo.html", headers=match, content=b"x").status_code == 403


def test_open_folder_opens_workspace_targets_for_local_browser_only(tmp_path, monkeypatch):
    """防止局域网/跨站请求或越界路径拉起宿主机文件管理器，同时确保本机能打开目录与文件。"""
    workspace = tmp_path / "workspace"
    (workspace / "docs").mkdir(parents=True)
    doc = workspace / "docs" / "plan.md"
    doc.write_text("# Plan", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("nope", encoding="utf-8")

    opened: list[Path] = []
    monkeypatch.setattr(workbench, "_open_in_file_manager", opened.append)

    client = _make_app(workspace)
    origin = {"Origin": "http://127.0.0.1:8765"}

    assert client.post("/api/workbench/open-folder", headers=origin).status_code == 204
    assert client.post("/api/workbench/open-folder", params={"path": "docs"}, headers=origin).status_code == 204
    assert client.post("/api/workbench/open-folder", params={"path": "docs/plan.md"}, headers=origin).status_code == 204
    assert opened == [workspace.resolve(), (workspace / "docs").resolve(), doc.resolve()]

    opened.clear()
    # 缺少同源 Origin 或来自局域网时必须拦截
    assert client.post("/api/workbench/open-folder").status_code == 403
    assert client.post("/api/workbench/open-folder", headers={"Origin": "http://evil.example"}).status_code == 403
    lan_client = TestClient(client.app, base_url="http://192.168.1.10:8765", client=("192.168.1.20", 50000))
    assert lan_client.post("/api/workbench/open-folder", headers={"Origin": "http://192.168.1.10:8765"}).status_code == 403

    # 越界路径与不存在路径不得触发系统文件管理器
    assert client.post("/api/workbench/open-folder", params={"path": "../outside.txt"}, headers=origin).status_code == 403
    assert client.post("/api/workbench/open-folder", params={"path": "docs/missing.md"}, headers=origin).status_code == 404
    assert opened == []

    def fail(_target: Path) -> None:
        raise OSError("explorer unavailable")

    monkeypatch.setattr(workbench, "_open_in_file_manager", fail)
    error_response = client.post("/api/workbench/open-folder", headers=origin)
    assert error_response.status_code == 500
    assert "文件管理器" in error_response.json()["detail"]

"""Read-only workspace file browsing and local interactive browser launch for the web workbench."""
from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path, PurePosixPath
import subprocess
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict

from konden.channels.local_browser import require_local_browser
from konden.mcp.bundled import chrome_executable
from konden.paths import KondenHome

_IGNORED_NAMES = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    ".tools",
    "__pycache__",
    "node_modules",
    "konden-env",
})
_MAX_ENTRIES = 300


class BrowserOpen(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    url: str = ""


def _resolve_workspace_path(root: Path, relative: str) -> tuple[Path, str]:
    root = root.resolve()
    cleaned = relative.replace("\\", "/").strip()
    if cleaned in {"", "."}:
        return root, ""
    if cleaned.startswith("/") or "\x00" in cleaned:
        raise HTTPException(403, "路径超出当前工作区范围。")
    pure = PurePosixPath(cleaned)
    if any(part in {"", ".", ".."} for part in pure.parts):
        raise HTTPException(403, "路径超出当前工作区范围。")
    target = (root / Path(*pure.parts)).resolve()
    if not target.is_relative_to(root):
        raise HTTPException(403, "路径超出当前工作区范围。")
    return target, pure.as_posix()


def _list_directory(root: Path, target: Path, rel: str) -> dict[str, object]:
    if not target.is_dir():
        raise HTTPException(404, "找不到对应目录。")
    entries: list[dict[str, object]] = []
    for child in target.iterdir():
        if child.name in _IGNORED_NAMES:
            continue
        try:
            resolved = child.resolve()
            if not resolved.is_relative_to(root):
                continue
            stat = resolved.stat()
            is_dir = resolved.is_dir()
        except OSError:
            continue
        child_rel = f"{rel}/{child.name}" if rel else child.name
        entries.append({
            "name": child.name,
            "path": child_rel,
            "is_dir": is_dir,
            "size": None if is_dir else stat.st_size,
        })
    entries.sort(key=lambda item: (not item["is_dir"], str(item["name"]).lower()))
    parent = "" if not rel else (PurePosixPath(rel).parent.as_posix() if "/" in rel else "")
    return {
        "root_name": root.name,
        "path": rel,
        "parent": None if not rel else parent,
        "entries": entries[:_MAX_ENTRIES],
        "truncated": len(entries) > _MAX_ENTRIES,
    }


def _validate_browser_url(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    if value == "about:blank":
        return value
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(422, "仅支持打开 http://、https:// 或 about:blank 地址。")
    return value


def _launch_chrome(executable: Path, profile_dir: Path, url: str) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    command = [str(executable), f"--user-data-dir={profile_dir}"]
    if url:
        command.append(url)
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def mount_workbench(app: FastAPI, home: KondenHome) -> None:
    @app.get("/api/workbench/files")
    async def list_files(path: str = Query(default="")):
        try:
            root = await app.state.main.workspace_directory()
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from error
        target, rel = _resolve_workspace_path(root, path)
        return await asyncio.to_thread(_list_directory, root, target, rel)

    @app.get("/api/workbench/file")
    async def read_file(path: str = Query(min_length=1)):
        try:
            root = await app.state.main.workspace_directory()
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from error
        target, _ = _resolve_workspace_path(root, path)
        if not target.is_file():
            raise HTTPException(404, "找不到对应文件。")
        media_type, _ = mimetypes.guess_type(target.name)
        return FileResponse(target, media_type=media_type or "application/octet-stream", filename=target.name)

    @app.post("/api/workbench/browser/open")
    async def open_browser(body: BrowserOpen, request: Request):
        require_local_browser(request)
        url = _validate_browser_url(body.url)
        executable = chrome_executable()
        if not executable.is_file():
            raise HTTPException(503, "内置工作浏览器尚未准备，请先运行 setup 脚本。")
        await asyncio.to_thread(_launch_chrome, executable, home.browser_profile_dir, url)
        return {"ok": True, "url": url}

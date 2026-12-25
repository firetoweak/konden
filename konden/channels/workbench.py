"""Read-only workspace file browsing for the web workbench."""
from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path, PurePosixPath

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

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


def mount_workbench(app: FastAPI) -> None:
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

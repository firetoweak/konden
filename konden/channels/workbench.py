"""Read-only workspace file browsing and embedded live Chrome CDP bridge for the web workbench."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import mimetypes
from pathlib import Path, PurePosixPath

from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict

from konden.channels.live_browser import LiveBrowserSession, normalize_browser_url
from konden.channels.local_browser import require_local_browser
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


class BrowserNavigate(BaseModel):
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


def _is_local_websocket(websocket: WebSocket) -> bool:
    if websocket.client is None or websocket.client.host not in {"127.0.0.1", "::1"}:
        return False
    if websocket.url.hostname not in {"127.0.0.1", "localhost"}:
        return False
    origin = websocket.headers.get("origin")
    expected = {f"http://{websocket.url.netloc}", f"https://{websocket.url.netloc}"}
    return origin in expected


def mount_workbench(app: FastAPI, home: KondenHome, *, live_browser: LiveBrowserSession | None = None) -> LiveBrowserSession:
    browser = live_browser or LiveBrowserSession(lambda: home.root / "browser" / "embedded-profile")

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

    @app.post("/api/workbench/browser/navigate")
    async def navigate_browser(body: BrowserNavigate, request: Request):
        require_local_browser(request)
        try:
            normalized = normalize_browser_url(body.url)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        try:
            result = await browser.navigate(normalized)
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from error
        return {"ok": True, **result}

    @app.websocket("/api/workbench/browser/ws")
    async def live_browser_ws(websocket: WebSocket):
        if not _is_local_websocket(websocket):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        try:
            queue = await browser.subscribe()
        except (RuntimeError, OSError, TimeoutError, ValueError) as error:
            with suppress(RuntimeError, OSError, WebSocketDisconnect):
                await websocket.send_json({"type": "error", "message": str(error)})
                await websocket.close(code=1011)
            return

        async def sender() -> None:
            try:
                while True:
                    event = await queue.get()
                    await websocket.send_json(event)
            except (WebSocketDisconnect, RuntimeError):
                pass

        send_task = asyncio.create_task(sender())
        try:
            while True:
                msg = await websocket.receive_json()
                action = str(msg.get("type") or "")
                try:
                    if action == "navigate":
                        res = await browser.navigate(str(msg.get("url") or ""))
                        if res.get("error"):
                            await websocket.send_json({"type": "error", "message": f"页面加载失败：{res['error']}"})
                    elif action == "back":
                        await browser.go_back()
                    elif action == "forward":
                        await browser.go_forward()
                    elif action == "reload":
                        await browser.reload()
                    elif action == "resize":
                        await browser.resize(int(msg.get("width", 1024)), int(msg.get("height", 720)))
                    elif action == "mouse":
                        await browser.mouse_event(
                            str(msg.get("event") or "mouseMoved"),
                            float(msg.get("x", 0)),
                            float(msg.get("y", 0)),
                            button=str(msg.get("button") or "left"),
                            click_count=int(msg.get("clickCount", 1)),
                            delta_x=float(msg.get("deltaX", 0)),
                            delta_y=float(msg.get("deltaY", 0)),
                        )
                    elif action == "key":
                        await browser.key_event(
                            str(msg.get("event") or "keyDown"),
                            key=str(msg.get("key") or ""),
                            code=str(msg.get("code") or ""),
                            text=str(msg.get("text") or ""),
                            modifiers=int(msg.get("modifiers", 0)),
                        )
                    elif action == "text":
                        await browser.insert_text(str(msg.get("text") or ""))
                    elif action == "hover":
                        element = await browser.inspect_element(
                            float(msg.get("x", 0)),
                            float(msg.get("y", 0)),
                            hover_only=True,
                        )
                        await websocket.send_json({"type": "hover", "element": element})
                    elif action == "pick":
                        element = await browser.inspect_element(
                            float(msg.get("x", 0)),
                            float(msg.get("y", 0)),
                            hover_only=False,
                        )
                        await websocket.send_json({
                            "type": "picked",
                            "requestId": msg.get("requestId"),
                            "element": element,
                        })
                except (ValueError, RuntimeError, OSError, TimeoutError) as error:
                    with suppress(WebSocketDisconnect, RuntimeError):
                        await websocket.send_json({"type": "error", "message": str(error)})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            send_task.cancel()
            with suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                await send_task
            await browser.unsubscribe(queue)

    return browser

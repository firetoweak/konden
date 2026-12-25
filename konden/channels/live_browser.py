"""Managed local Chrome CDP bridge for embedded live viewing, input forwarding, and element inspection."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import suppress
import json
from pathlib import Path
import socket
import subprocess
from typing import Any
from urllib.parse import urlparse

import httpx
import websockets

from konden.mcp.bundled import chrome_executable

_INSPECT_SCRIPT_TEMPLATE = r"""
(() => {
  const x = __X__;
  const y = __Y__;
  const deepElementFromPoint = (px, py) => {
    let el = document.elementFromPoint(px, py);
    while (el && el.shadowRoot) {
      const inner = el.shadowRoot.elementFromPoint(px, py);
      if (!inner || inner === el) break;
      el = inner;
    }
    return el;
  };
  const el = deepElementFromPoint(x, y);
  if (!el) return null;

  const esc = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/([^\w-])/g, '\\$1');
  const buildSelector = (node) => {
    if (node.id) return '#' + esc(node.id);
    const parts = [];
    let cur = node;
    let depth = 0;
    while (cur && cur.nodeType === 1 && depth < 5) {
      let part = cur.tagName.toLowerCase();
      if (cur.id) {
        parts.unshift('#' + esc(cur.id));
        break;
      }
      const testId = cur.getAttribute && (cur.getAttribute('data-testid') || cur.getAttribute('data-test-id'));
      if (testId) {
        parts.unshift(part + '[data-testid="' + testId.replace(/"/g, '\\"') + '"]');
        break;
      }
      const cls = typeof cur.className === 'string'
        ? cur.className.trim().split(/\s+/).filter(c => c && c.length < 36 && !/[:[\]()]/.test(c)).slice(0, 2)
        : [];
      if (cls.length) part += '.' + cls.map(esc).join('.');
      const parent = cur.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter(c => c.tagName === cur.tagName);
        if (same.length > 1) part += ':nth-of-type(' + (same.indexOf(cur) + 1) + ')';
      }
      parts.unshift(part);
      cur = parent;
      depth++;
    }
    return parts.join(' > ');
  };

  const buildXPath = (node) => {
    if (node.id) return '//*[@id="' + node.id.replace(/"/g, '\\"') + '"]';
    const segs = [];
    let cur = node;
    while (cur && cur.nodeType === 1 && segs.length < 8) {
      let idx = 1;
      let sib = cur.previousElementSibling;
      while (sib) {
        if (sib.tagName === cur.tagName) idx++;
        sib = sib.previousElementSibling;
      }
      segs.unshift(cur.tagName.toLowerCase() + '[' + idx + ']');
      cur = cur.parentElement;
    }
    return '/' + segs.join('/');
  };

  const rect = el.getBoundingClientRect();
  const selector = buildSelector(el);
  const tag = el.tagName.toLowerCase();
  if (__HOVER_ONLY__) {
    return {
      selector,
      tag,
      rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
      viewport: { width: window.innerWidth, height: window.innerHeight }
    };
  }

  const clone = el.cloneNode(true);
  if (clone.querySelectorAll) {
    clone.querySelectorAll('input[type="password"]').forEach(inp => {
      inp.removeAttribute('value');
      inp.setAttribute('data-redacted', 'password');
    });
    clone.querySelectorAll('svg, script, style').forEach(n => {
      if (n.outerHTML && n.outerHTML.length > 200) n.innerHTML = '<!-- truncated -->';
    });
  }
  let snippet = (clone.outerHTML || '').replace(/data:image\/[^"']+/g, 'data:image/[truncated]');
  if (snippet.length > 600) snippet = snippet.slice(0, 600) + '…';

  const cs = window.getComputedStyle(el);
  const styleKeys = ['display', 'position', 'visibility', 'opacity', 'pointerEvents', 'zIndex', 'color', 'backgroundColor', 'fontSize', 'fontWeight'];
  const styles = {};
  for (const k of styleKeys) {
    if (cs[k] !== undefined && cs[k] !== '') styles[k] = cs[k];
  }

  let text = '';
  if (tag === 'input' && (el.type || '').toLowerCase() === 'password') {
    text = '[password input]';
  } else {
    text = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('alt') || '').trim().replace(/\s+/g, ' ').slice(0, 120);
  }

  return {
    url: location.href,
    title: document.title,
    selector,
    xpath: buildXPath(el),
    tag,
    text,
    html_snippet: snippet,
    computed_styles: styles,
    rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
    viewport: { width: window.innerWidth, height: window.innerHeight }
  };
})()
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def normalize_browser_url(raw: str) -> str:
    value = raw.strip()
    if not value:
        return "about:blank"
    if value == "about:blank":
        return value
    if any(ch.isspace() for ch in value):
        raise ValueError("网址不能包含空格。")
    if "://" not in value:
        lower = value.lower()
        if lower.startswith(("localhost", "127.0.0.1", "[::1]")):
            value = "http://" + value
        else:
            value = "https://" + value
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise ValueError("仅支持打开 http://、https:// 或 about:blank 地址。")
    if host not in {"localhost", "127.0.0.1", "::1"} and "." not in host:
        raise ValueError("请输入完整的网址或本机地址（例如 example.com 或 127.0.0.1:8089）。")
    return value


class LiveBrowserSession:
    """Single managed persistent Chrome instance exposed over CDP for the embedded web pane."""

    def __init__(self, profile_dir: Path | Callable[[], Path], *, executable: Path | None = None) -> None:
        self._profile_dir = profile_dir
        self._executable = executable
        self._lock = asyncio.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._port: int | None = None
        self._ws: Any = None
        self._reader_task: asyncio.Task[None] | None = None
        self._cmd_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._viewport = (1024, 720)
        self._current_url = "about:blank"
        self._current_title = ""
        self._last_frame: dict[str, Any] | None = None
        self._console_errors: deque[str] = deque(maxlen=10)
        self._network_failures: deque[str] = deque(maxlen=10)
        self._screencasting = False
        self._bg_tasks: set[asyncio.Task[None]] = set()

    def _spawn(self, coro: Any) -> None:
        task: asyncio.Task[None] = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _resolve_profile_dir(self) -> Path:
        return self._profile_dir() if callable(self._profile_dir) else self._profile_dir

    def _chrome_path(self) -> Path:
        return self._executable or chrome_executable()

    def is_alive(self) -> bool:
        return self._process is not None and self._process.poll() is None and self._ws is not None

    async def ensure_started(self) -> None:
        async with self._lock:
            if self.is_alive():
                return
            await self._close_unlocked()
            chrome = self._chrome_path()
            if not chrome.is_file():
                raise RuntimeError("内置浏览器尚未准备，请先运行 setup 脚本。")
            profile_dir = self._resolve_profile_dir()
            profile_dir.mkdir(parents=True, exist_ok=True)
            port = _free_port()
            width, height = self._viewport
            args = [
                str(chrome),
                "--headless=new",
                f"--remote-debugging-port={port}",
                f"--user-data-dir={profile_dir}",
                f"--window-size={width},{height}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "about:blank",
            ]
            self._process = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._port = port
            ws_url = await self._wait_for_page_ws(port)
            self._ws = await websockets.connect(ws_url, max_size=16 * 1024 * 1024, proxy=None)
            self._reader_task = asyncio.create_task(self._read_loop())
            await self._send("Page.enable")
            await self._send("Runtime.enable")
            await self._send("Network.enable")
            await self._apply_viewport(width, height)

    async def _wait_for_page_ws(self, port: int) -> str:
        deadline = asyncio.get_running_loop().time() + 15.0
        url = f"http://127.0.0.1:{port}/json/list"
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
            while asyncio.get_running_loop().time() < deadline:
                if self._process is not None and self._process.poll() is not None:
                    raise RuntimeError("内置浏览器启动失败（可能被其他占用同一配置目录的 Chrome 进程锁住）。")
                try:
                    resp = await client.get(url)
                    if resp.status_code == 200:
                        targets = resp.json()
                        for target in targets:
                            if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                                return str(target["webSocketDebuggerUrl"])
                except (httpx.HTTPError, ValueError, OSError):
                    pass
                await asyncio.sleep(0.15)
        raise RuntimeError("等待内置浏览器 CDP 就绪超时。")

    async def _send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._ws is None:
            raise RuntimeError("浏览器连接尚未建立。")
        self._cmd_id += 1
        cmd_id = self._cmd_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[cmd_id] = future
        payload: dict[str, Any] = {"id": cmd_id, "method": method}
        if params:
            payload["params"] = params
        try:
            await self._ws.send(json.dumps(payload))
            return await asyncio.wait_for(future, timeout=15.0)
        finally:
            self._pending.pop(cmd_id, None)

    async def _read_loop(self) -> None:
        ws = self._ws
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.get(msg["id"])
                    if fut is not None and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(msg["error"].get("message", "CDP error")))
                        else:
                            fut.set_result(msg.get("result") or {})
                    continue
                method = msg.get("method")
                params = msg.get("params") or {}
                if method == "Page.screencastFrame":
                    session_id = params.get("sessionId")
                    if session_id is not None:
                        self._spawn(self._ack_frame(session_id))
                    frame = {
                        "type": "frame",
                        "data": params.get("data", ""),
                        "width": self._viewport[0],
                        "height": self._viewport[1],
                        "url": self._current_url,
                        "title": self._current_title,
                    }
                    self._last_frame = frame
                    self._broadcast(frame)
                elif method == "Page.frameNavigated":
                    frame_info = params.get("frame") or {}
                    if not frame_info.get("parentId"):
                        self._current_url = str(frame_info.get("url") or self._current_url)
                        self._broadcast({"type": "meta", "url": self._current_url, "title": self._current_title})
                elif method == "Page.navigatedWithinDocument":
                    self._current_url = str(params.get("url") or self._current_url)
                    self._broadcast({"type": "meta", "url": self._current_url, "title": self._current_title})
                elif method in {"Page.loadEventFired", "Page.frameStoppedLoading"}:
                    self._spawn(self._refresh_meta_once())
                elif method == "Runtime.consoleAPICalled":
                    if params.get("type") == "error":
                        parts = [
                            str(arg.get("value") or arg.get("description") or "")
                            for arg in params.get("args") or []
                        ]
                        line = " ".join(p for p in parts if p).strip()[:240]
                        if line:
                            self._console_errors.append(line)
                            self._broadcast_diagnostics()
                elif method == "Runtime.exceptionThrown":
                    details = params.get("exceptionDetails") or {}
                    text = str(details.get("text") or "Uncaught exception")
                    desc = str((details.get("exception") or {}).get("description") or "")
                    summary = (desc.splitlines()[0] if desc else text)[:240]
                    self._console_errors.append(summary)
                    self._broadcast_diagnostics()
                elif method == "Network.responseReceived":
                    response = params.get("response") or {}
                    status = int(response.get("status") or 0)
                    if status >= 400:
                        url = str(response.get("url") or "")
                        self._network_failures.append(f"{status} {url}"[:240])
                        self._broadcast_diagnostics()
                elif method == "Network.loadingFailed":
                    err_text = str(params.get("errorText") or "failed")
                    if err_text != "net::ERR_ABORTED":
                        self._network_failures.append(f"FAILED {err_text}"[:240])
                        self._broadcast_diagnostics()
        except (websockets.ConnectionClosed, OSError, json.JSONDecodeError):
            pass
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("浏览器连接已断开。"))
            self._pending.clear()
            self._screencasting = False

    async def _ack_frame(self, session_id: int) -> None:
        with suppress(Exception):
            await self._send("Page.screencastFrameAck", {"sessionId": session_id})

    def _broadcast(self, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with suppress(asyncio.QueueFull):
                queue.put_nowait(event)

    def _broadcast_diagnostics(self) -> None:
        self._broadcast({
            "type": "diagnostics",
            "console_errors": list(self._console_errors),
            "network_failures": list(self._network_failures),
        })

    async def _apply_viewport(self, width: int, height: int) -> None:
        w = max(320, min(1920, int(width)))
        h = max(320, min(1440, int(height)))
        self._viewport = (w, h)
        await self._send("Emulation.setDeviceMetricsOverride", {
            "width": w,
            "height": h,
            "deviceScaleFactor": 1,
            "mobile": False,
        })

    async def _ensure_screencast(self) -> None:
        if self._screencasting:
            return
        w, h = self._viewport
        await self._send("Page.startScreencast", {
            "format": "jpeg",
            "quality": 86,
            "maxWidth": w,
            "maxHeight": h,
            "everyNthFrame": 1,
        })
        self._screencasting = True

    async def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        await self.ensure_started()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=4)
        self._subscribers.add(queue)
        await self._ensure_screencast()
        if self._last_frame is not None:
            queue.put_nowait(self._last_frame)
        else:
            await self.push_snapshot_frame()
        queue.put_nowait({
            "type": "diagnostics",
            "console_errors": list(self._console_errors),
            "network_failures": list(self._network_failures),
        })
        return queue

    async def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)
        if not self._subscribers and self._screencasting and self.is_alive():
            with suppress(Exception):
                await self._send("Page.stopScreencast")
            self._screencasting = False

    async def push_snapshot_frame(self) -> None:
        if not self.is_alive():
            return
        with suppress(Exception):
            shot = await self._send("Page.captureScreenshot", {"format": "jpeg", "quality": 86})
            data = shot.get("data", "")
            if data:
                frame = {
                    "type": "frame",
                    "data": data,
                    "width": self._viewport[0],
                    "height": self._viewport[1],
                    "url": self._current_url,
                    "title": self._current_title,
                }
                self._last_frame = frame
                self._broadcast(frame)

    async def navigate(self, raw_url: str) -> dict[str, Any]:
        url = normalize_browser_url(raw_url)
        await self.ensure_started()
        self._console_errors.clear()
        self._network_failures.clear()
        self._current_title = ""
        self._broadcast_diagnostics()
        result = await self._send("Page.navigate", {"url": url})
        self._current_url = url
        self._broadcast({"type": "meta", "url": self._current_url, "title": self._current_title})
        await self._ensure_screencast()
        self._spawn(self._delayed_refresh_meta())
        return {"url": url, "error": result.get("errorText")}

    async def _refresh_meta_once(self) -> None:
        if not self.is_alive():
            return
        with suppress(Exception):
            res = await self._send("Runtime.evaluate", {
                "expression": "({url: location.href, title: document.title})",
                "returnByValue": True,
            })
            val = (res.get("result") or {}).get("value")
            if isinstance(val, dict):
                self._current_url = str(val.get("url") or self._current_url)
                self._current_title = str(val.get("title") or "")
                self._broadcast({"type": "meta", "url": self._current_url, "title": self._current_title})
        await self.push_snapshot_frame()

    async def _delayed_refresh_meta(self) -> None:
        for delay in (0.4, 1.2, 2.5):
            await asyncio.sleep(delay)
            await self._refresh_meta_once()

    async def go_back(self) -> None:
        await self.ensure_started()
        hist = await self._send("Page.getNavigationHistory")
        idx = int(hist.get("currentIndex", 0))
        entries = hist.get("entries") or []
        if idx > 0:
            await self._send("Page.navigateToHistoryEntry", {"entryId": entries[idx - 1]["id"]})
            self._spawn(self._delayed_refresh_meta())

    async def go_forward(self) -> None:
        await self.ensure_started()
        hist = await self._send("Page.getNavigationHistory")
        idx = int(hist.get("currentIndex", 0))
        entries = hist.get("entries") or []
        if idx + 1 < len(entries):
            await self._send("Page.navigateToHistoryEntry", {"entryId": entries[idx + 1]["id"]})
            self._spawn(self._delayed_refresh_meta())

    async def reload(self) -> None:
        await self.ensure_started()
        await self._send("Page.reload")
        self._spawn(self._delayed_refresh_meta())

    async def resize(self, width: int, height: int) -> None:
        await self.ensure_started()
        if (width, height) == self._viewport:
            return
        await self._apply_viewport(width, height)
        if self._screencasting:
            with suppress(Exception):
                await self._send("Page.stopScreencast")
            self._screencasting = False
            await self._ensure_screencast()
        await self.push_snapshot_frame()

    async def mouse_event(
        self,
        event_type: str,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delta_x: float = 0,
        delta_y: float = 0,
    ) -> None:
        await self.ensure_started()
        params: dict[str, Any] = {
            "type": event_type,
            "x": x,
            "y": y,
            "button": button,
            "clickCount": click_count,
        }
        if event_type == "mouseWheel":
            params["deltaX"] = delta_x
            params["deltaY"] = delta_y
        await self._send("Input.dispatchMouseEvent", params)

    async def key_event(
        self,
        event_type: str,
        *,
        key: str = "",
        code: str = "",
        text: str = "",
        modifiers: int = 0,
    ) -> None:
        await self.ensure_started()
        params: dict[str, Any] = {
            "type": event_type,
            "key": key,
            "code": code,
            "modifiers": modifiers,
        }
        if text:
            params["text"] = text
            params["unmodifiedText"] = text
        await self._send("Input.dispatchKeyEvent", params)

    async def insert_text(self, text: str) -> None:
        if not text:
            return
        await self.ensure_started()
        await self._send("Input.insertText", {"text": text})

    async def inspect_element(self, x: float, y: float, *, hover_only: bool) -> dict[str, Any] | None:
        await self.ensure_started()
        script = (
            _INSPECT_SCRIPT_TEMPLATE
            .replace("__X__", str(float(x)))
            .replace("__Y__", str(float(y)))
            .replace("__HOVER_ONLY__", "true" if hover_only else "false")
        )
        res = await self._send("Runtime.evaluate", {
            "expression": script,
            "returnByValue": True,
        })
        val = (res.get("result") or {}).get("value")
        if not isinstance(val, dict):
            return None
        if not hover_only:
            val["console_errors"] = list(self._console_errors)
            val["network_failures"] = list(self._network_failures)
        return val

    async def _close_unlocked(self) -> None:
        for task in list(self._bg_tasks):
            task.cancel()
        for task in list(self._bg_tasks):
            with suppress(asyncio.CancelledError):
                await task
        self._bg_tasks.clear()
        if self._reader_task is not None:
            self._reader_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._reader_task
            self._reader_task = None
        if self._ws is not None:
            with suppress(Exception):
                await self._ws.close()
            self._ws = None
        if self._process is not None:
            if self._process.poll() is None:
                self._process.terminate()
                with suppress(Exception):
                    await asyncio.to_thread(self._process.wait, 3)
                if self._process.poll() is None:
                    self._process.kill()
            self._process = None
        self._port = None
        self._screencasting = False

    async def aclose(self) -> None:
        async with self._lock:
            await self._close_unlocked()

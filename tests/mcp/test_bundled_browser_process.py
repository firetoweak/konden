"""Wrong app paths or broken bundle links must fail before shipping browser tools."""
import asyncio
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
import re
import sys
import threading

import pytest

from konden.mcp.bundled import INTERACTIVE_BROWSER_SERVER_ID, browser_servers
from konden.mcp.client_manager import McpClientManager
from konden.mcp.secrets import McpSecretStore
from konden.paths import KondenHome

pytestmark = pytest.mark.process


@pytest.mark.parametrize("server_id,open_tool,evaluate_tool", [
    ("builtin-chrome-devtools", "new_page", "evaluate_script"),
    ("builtin-playwright", "browser_navigate", "browser_evaluate"),
])
def test_bundled_browser_launches_and_evaluates_page(tmp_path, server_id, open_tool, evaluate_tool):
    async def scenario():
        home = KondenHome(tmp_path / "home")
        manager = McpClientManager(McpSecretStore.from_home(home), runtime_root=tmp_path / "runtime")
        record = next(server for server in browser_servers(tmp_path) if server.id == server_id)
        browser_log = tmp_path / "chrome-devtools.log"
        chrome_log = tmp_path / "chrome.log"
        if server_id == "builtin-chrome-devtools":
            record = replace(record, transport_config=replace(
                record.transport_config,
                args=(*record.transport_config.args, f"--log-file={browser_log}",
                      "--chrome-arg=--enable-logging", f"--chrome-arg=--log-file={chrome_log}"),
            ))
        try:
            async with asyncio.timeout(90):
                names = {tool.name for tool in await manager.list_tools(record)}
                assert {open_tool, evaluate_tool} <= names
                if server_id == "builtin-chrome-devtools":
                    assert "get_devtools_comments" not in names
                opened = await manager.call_tool(record, open_tool, {"url": "about:blank"})
                if opened.is_error:
                    for log in (browser_log, chrome_log):
                        if log.is_file():
                            print(log.read_text(encoding="utf-8", errors="replace"))
                assert not opened.is_error, opened
                arguments = {
                    "function": "() => { document.title = 'konden-browser-ready'; return document.title; }",
                }
                if server_id == "builtin-chrome-devtools":
                    pages = "\n".join(block.text for block in opened.content if block.type == "text")
                    selected = re.search(r"(?m)^(\d+):.*\[selected\]", pages)
                    assert selected is not None, pages
                    arguments["pageId"] = int(selected[1])
                evaluated = await manager.call_tool(record, evaluate_tool, arguments)
                assert not evaluated.is_error, evaluated
                assert "konden-browser-ready" in evaluated.model_dump_json()
        finally:
            await manager.aclose()
    asyncio.run(scenario())


@pytest.mark.skipif(
    sys.platform == "linux" and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="Headed Chrome requires a display server on Linux.",
)
def test_interactive_browser_persists_storage_and_supports_devtools_comments(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<!doctype html><html><body><button id='cta'>Review Me</button></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/"

    async def scenario():
        home = KondenHome(tmp_path / "home")
        record = next(
            item for item in browser_servers(tmp_path, interactive_profile=home.browser_profile_dir)
            if item.id == INTERACTIVE_BROWSER_SERVER_ID
        )

        def selected_page_id(result) -> int:
            text = "\n".join(block.text for block in result.content if block.type == "text")
            match = re.search(r"(?m)^(\d+):.*\[selected\]", text)
            assert match is not None, text
            return int(match[1])

        manager1 = McpClientManager(McpSecretStore.from_home(home), runtime_root=tmp_path / "runtime-1")
        try:
            async with asyncio.timeout(90):
                names = {tool.name for tool in await manager1.list_tools(record)}
                assert {
                    "new_page", "evaluate_script", "open_devtools",
                    "get_devtools_comments", "resolve_devtools_comment", "reveal_in_devtools",
                } <= names
                opened = await manager1.call_tool(record, "new_page", {"url": url})
                assert not opened.is_error, opened
                page_id = selected_page_id(opened)
                saved = await manager1.call_tool(record, "evaluate_script", {
                    "pageId": page_id,
                    "function": "() => { localStorage.setItem('konden_auth', 'ok'); return localStorage.getItem('konden_auth'); }",
                })
                assert not saved.is_error and "ok" in saved.model_dump_json()

                devtools = await manager1.call_tool(record, "open_devtools", {"pageId": page_id})
                assert not devtools.is_error, devtools
                comments = await manager1.call_tool(record, "get_devtools_comments", {"pageId": page_id, "timeout": 0})
                assert not comments.is_error, comments
                comments_text = comments.model_dump_json()
                assert "not supported" not in comments_text.lower(), comments_text
        finally:
            await manager1.aclose()

        manager2 = McpClientManager(McpSecretStore.from_home(home), runtime_root=tmp_path / "runtime-2")
        try:
            async with asyncio.timeout(90):
                opened = await manager2.call_tool(record, "new_page", {"url": url})
                assert not opened.is_error, opened
                page_id = selected_page_id(opened)
                restored = await manager2.call_tool(record, "evaluate_script", {
                    "pageId": page_id,
                    "function": "() => localStorage.getItem('konden_auth')",
                })
                assert not restored.is_error, restored
                assert "ok" in restored.model_dump_json()
        finally:
            await manager2.aclose()

    try:
        asyncio.run(scenario())
    finally:
        server.shutdown()
        server.server_close()

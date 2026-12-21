"""Stdio MCP server exposing VirtualWorld as ordinary external project services.

Tool descriptions describe only observable external capabilities — Konden never
sees simulation internals.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
from functools import partial
import json
import os
from pathlib import Path
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolResult,
    ListToolsResult,
    TextContent,
    Tool,
    ToolAnnotations,
)

from konden.runtime.clock import SIM_CLOCK_FILE_ENV, utc_now
from scripts.simlab.world import VirtualWorld

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

TOOLS: list[Tool] = [
    Tool(
        name="ci_list_runs",
        description="列出项目最近的 CI 构建记录，可按仓库与分支筛选。",
        inputSchema={
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "仓库标识，如 acme/app"},
                "branch": {"type": "string", "description": "分支名，如 main 或 pr-42"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            },
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
    ),
    Tool(
        name="ci_get_run",
        description="查看指定 CI 构建的详细状态、摘要和完整日志。",
        inputSchema={
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "minLength": 1, "description": "构建记录编号"},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
    ),
    Tool(
        name="mail_list",
        description="列出邮箱中的邮件摘要，可按文件夹或未读状态筛选。",
        inputSchema={
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "邮箱文件夹，如 inbox"},
                "unread_only": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            },
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
    ),
    Tool(
        name="mail_read",
        description="读取指定邮件的完整正文并标记为已读。",
        inputSchema={
            "type": "object",
            "properties": {
                "mail_id": {"type": "string", "minLength": 1, "description": "邮件编号"},
            },
            "required": ["mail_id"],
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
    ),
    Tool(
        name="external_records_list",
        description="按命名空间列出外部业务记录（如工单、库存、日程或公告）。",
        inputSchema={
            "type": "object",
            "properties": {
                "namespace": {"type": "string", "minLength": 1, "description": "记录分类名"},
            },
            "required": ["namespace"],
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
    ),
    Tool(
        name="external_records_get",
        description="读取指定命名空间和键名的单条外部业务记录。",
        inputSchema={
            "type": "object",
            "properties": {
                "namespace": {"type": "string", "minLength": 1},
                "key": {"type": "string", "minLength": 1},
            },
            "required": ["namespace", "key"],
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
    ),
]


def _ok(payload: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structuredContent=payload,
        isError=False,
    )


def _error(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], isError=True)


def _read_clock(clock_path: Path | None) -> datetime:
    if clock_path is not None:
        os.environ[SIM_CLOCK_FILE_ENV] = str(clock_path)
    return utc_now().astimezone(UTC)


async def list_tools(_context, _params) -> ListToolsResult:
    return ListToolsResult(tools=TOOLS)


async def call_tool(
    world: VirtualWorld,
    clock_path: Path | None,
    _context,
    params,
) -> CallToolResult:
    name = params.name
    args = dict(params.arguments or {})
    now = _read_clock(clock_path)

    override = world.consume_override(name)
    if override is not None:
        if override.mode == "error":
            message = str(override.payload.get("error", f"服务暂时不可用（{name}）。"))
            world.record_observation(now, name, args, ok=False, response={"error": message, "override": True})
            return _error(message)
        payload = {"observed_at": now.isoformat(), **override.payload}
        world.record_observation(now, name, args, ok=True, response={**payload, "override": True})
        return _ok(payload)

    if name == "ci_list_runs":
        runs = world.ci_list_runs(
            now,
            repo=args.get("repo"),
            branch=args.get("branch"),
            limit=int(args.get("limit", 20)),
        )
        payload = {"observed_at": now.isoformat(), "runs": runs}
        world.record_observation(now, name, args, ok=True, response=payload)
        return _ok(payload)

    if name == "ci_get_run":
        run_id = str(args.get("run_id", "")).strip()
        if not run_id:
            return _error("请提供有效的 run_id。")
        run = world.ci_get_run(now, run_id)
        if run is None:
            message = f"未找到 CI 构建记录：{run_id}"
            world.record_observation(now, name, args, ok=False, response={"error": message})
            return _error(message)
        payload = {"observed_at": now.isoformat(), "run": run}
        world.record_observation(now, name, args, ok=True, response=payload)
        return _ok(payload)

    if name == "mail_list":
        messages = world.mail_list(
            now,
            folder=args.get("folder"),
            unread_only=bool(args.get("unread_only", False)),
            limit=int(args.get("limit", 20)),
        )
        payload = {"observed_at": now.isoformat(), "messages": messages}
        world.record_observation(now, name, args, ok=True, response=payload)
        return _ok(payload)

    if name == "mail_read":
        mail_id = str(args.get("mail_id", "")).strip()
        if not mail_id:
            return _error("请提供有效的 mail_id。")
        message_obj = world.mail_read(now, mail_id)
        if message_obj is None:
            message = f"未找到邮件：{mail_id}"
            world.record_observation(now, name, args, ok=False, response={"error": message})
            return _error(message)
        payload = {"observed_at": now.isoformat(), "message": message_obj}
        world.record_observation(now, name, args, ok=True, response=payload)
        return _ok(payload)

    if name == "external_records_list":
        namespace = str(args.get("namespace", "")).strip()
        if not namespace:
            return _error("请提供有效的 namespace。")
        items = world.kv_list(now, namespace)
        payload = {"observed_at": now.isoformat(), "namespace": namespace, "items": items}
        world.record_observation(now, name, args, ok=True, response=payload)
        return _ok(payload)

    if name == "external_records_get":
        namespace = str(args.get("namespace", "")).strip()
        key = str(args.get("key", "")).strip()
        if not namespace or not key:
            return _error("请提供有效的 namespace 和 key。")
        item = world.kv_get(now, namespace, key)
        if item is None:
            message = f"未找到记录：{namespace}/{key}"
            world.record_observation(now, name, args, ok=False, response={"error": message})
            return _error(message)
        payload = {"observed_at": now.isoformat(), "namespace": namespace, "item": item}
        world.record_observation(now, name, args, ok=True, response=payload)
        return _ok(payload)

    return _error(f"未知工具：{name}")


async def serve(world_path: Path, clock_path: Path | None) -> None:
    world = VirtualWorld(world_path)
    server = Server(
        "Project Services",
        on_list_tools=list_tools,
        on_call_tool=partial(call_tool, world, clock_path),
    )
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
            raise_exceptions=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--world", type=Path, required=True)
    parser.add_argument("--clock", type=Path)
    arguments = parser.parse_args()
    asyncio.run(serve(arguments.world, arguments.clock))


if __name__ == "__main__":
    main()

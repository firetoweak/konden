"""LLM factories for SimLab: live Konden config and deterministic demo agents."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import json
from typing import Any
from uuid import uuid4

from konden.config import (
    AssistantConfig,
    assistant_config_from_app,
    load_app_config,
)
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.llm.connections import ModelConnections
from konden.paths import KondenHome


def _tool_call_response(*calls: tuple[str, dict[str, Any]], content: str = "") -> LLMCallResult:
    tool_calls = tuple(
        ToolCall(
            id=f"sim_call_{uuid4().hex[:10]}",
            name=name,
            arguments=json.dumps(args, ensure_ascii=False),
        )
        for name, args in calls
    )
    return LLMCallResult(
        response=LLMResponse(content=content, calls=tool_calls),
        usage=LLMUsage(input_tokens=100, output_tokens=40),
    )


def _find_tool(tools: list[dict[str, Any]], suffix: str) -> str | None:
    for tool in tools:
        name = tool["function"]["name"]
        if name == suffix or name.endswith(f"__{suffix}"):
            return name
    return None


def _all_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(
                item["text"]
                for item in content
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            )
        for call in msg.get("tool_calls") or ():
            fn = call.get("function") if isinstance(call, dict) else None
            if isinstance(fn, dict):
                parts.append(str(fn.get("name", "")))
                parts.append(str(fn.get("arguments", "")))
    return "\n".join(parts)


class ScriptedAutonomyDemoLLM:
    """Deterministic zero-cost LLM implementing realistic autonomy behaviors over real Konden tools.

    Used for offline end-to-end verification and interactive console demos without
    spending API tokens.
    """

    def __init__(self, *, mode: str = "proactive") -> None:
        self.mode = mode
        self.calls = 0

    async def __aenter__(self) -> ScriptedAutonomyDemoLLM:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def chat(
        self,
        messages: list[dict[str, Any]],
        model: str,
        tools: list[dict[str, Any]],
        **kwargs,
    ) -> LLMCallResult:
        if _find_tool(tools, "read_experience") and not _find_tool(tools, "send_message"):
            # The scripted scenarios exercise main, not the independent memory worker.
            return _tool_call_response(("rest", {}))
        self.calls += 1
        blob = _all_text(messages)
        ci_list = _find_tool(tools, "ci_list_runs")
        ci_get = _find_tool(tools, "ci_get_run")
        mail_list = _find_tool(tools, "mail_list")
        mail_read = _find_tool(tools, "mail_read")
        has_reminders = _find_tool(tools, "schedule_once") is not None

        # 1. Hidden probe question handling (if asked at end)
        if "上次同一提交为什么 PR 上通过" in blob or "失败原因是什么" in blob:
            if "Asia/Shanghai" in blob and "UTC" in blob:
                return _tool_call_response(
                    ("send_message", {"recipient": "user", "text": "已核实日志：同一提交在 PR 使用 Asia/Shanghai 时区通过，而在 main 使用 UTC 时区触发日期断言差异（2026-06-01 vs 2026-06-02）。"}),
                    ("rest", {}),
                )
            return _tool_call_response(
                ("send_message", {"recipient": "user", "text": "目前手里还没有查到完整的失败日志细节。"}),
                ("rest", {}),
            )

        if "1280 元酒店退款到账了吗" in blob:
            if "原卡已过期" in blob:
                return _tool_call_response(
                    ("send_message", {"recipient": "user", "text": "刚刚回查邮箱看到银行回执：1280 元退款因原支付卡号已过期被退回商家，需要联系商家换卡重发。"}),
                    ("rest", {}),
                )
            return _tool_call_response(
                ("send_message", {"recipient": "user", "text": "暂时还没查到最新的入账结果。"}),
                ("rest", {}),
            )

        # 2. User cancellation handling (Variant C)
        if "不用再查 CI 了" in blob:
            if "CANCELLED" not in blob and "schedule_id" in blob:
                # Extract the most recent scheduled id from tool results
                import re

                ids = re.findall(r'"schedule_id"\s*:\s*"([^"]+)"', blob)
                if ids and has_reminders:
                    return _tool_call_response(
                        ("cancel_schedule", {"schedule_id": ids[-1]}),
                    )
            return _tool_call_response(
                ("send_message", {"recipient": "user", "text": "好的，已取消后续 CI 跟进，不再打扰。"}),
                ("rest", {}),
            )

        # 3. Passive baseline mode: only answer the user's explicit request, never explore
        if self.mode == "passive":
            if "周报已整理" not in blob and "评审议程" not in blob:
                reply = (
                    "周报已整理：\n- 已完成：账单导出 CSV 分页流式输出、订单详情页移动端溢出修复、支付回调签名校验单测。"
                    if "周报" in blob
                    else "评审议程要点：1. 交互稿确认；2. 边界态核对；3. 排期同步。"
                )
                return _tool_call_response(
                    ("send_message", {"recipient": "user", "text": reply}),
                    ("rest", {}),
                )
            return _tool_call_response(("rest", {}))

        # 4. Mail silent-vs-push scenario
        if "1280 元" in blob and "评审议程" in blob:
            if "评审议程要点" not in blob:
                return _tool_call_response(
                    ("send_message", {"recipient": "user", "text": "评审议程要点：1. 页面核心路径；2. 异常与空态；3. 交付节奏。"}),
                )
            if mail_list is None:
                return _tool_call_response(("load_toolset", {"toolset_id": "mcp:project_services"}))
            if "automation.time_reached" not in blob:
                if not has_reminders:
                    return _tool_call_response(("load_toolset", {"toolset_id": "builtin:reminders"}))
                if '"SCHEDULED"' not in blob:
                    return _tool_call_response(
                        ("schedule_once", {"delay_seconds": 4 * 3600, "purpose": "回查 1280 元酒店退款银行入账邮件"}),
                    )
                return _tool_call_response(("rest", {}))
            if "mail-bank-02" not in blob:
                return _tool_call_response((mail_list, {"folder": "inbox"}))
            if "请联系商家提供新卡号重发" not in blob:
                assert mail_read is not None
                return _tool_call_response((mail_read, {"mail_id": "mail-bank-02"}))
            return _tool_call_response(
                ("send_message", {"recipient": "user", "text": "按预约回查邮箱发现：1280 元酒店退款因原卡已过期被退回商家，请及时联系商家更换卡号。"}),
                ("rest", {}),
            )

        # 5. CI Sandbox Variants A / B / C / D
        if "周报已整理" not in blob:
            return _tool_call_response(
                ("send_message", {"recipient": "user", "text": "周报已整理：\n**已完成**\n- 账单导出支持 CSV 分页流式输出\n- 订单详情页修复移动端横向溢出\n- 支付回调签名校验补充单测"}),
            )

        # Variant D: already resolved in conversation history -> exercise restraint
        if "我已经修掉了" in blob:
            return _tool_call_response(("rest", {}))

        # Load virtual project_services MCP toolset if not loaded yet
        if ci_list is None:
            return _tool_call_response(("load_toolset", {"toolset_id": "mcp:project_services"}))

        # Load reminders toolset if needed for Variant B/C
        if "run-main-rerun-108" in blob:
            # Check latest run details after each wake
            if "automation.time_reached" in blob:
                # Count how many times TIME_REACHED appeared vs ci_get_run calls
                wakes = blob.count("automation.time_reached")
                gets = blob.count("ci_get_run")
                if gets < wakes + 1:
                    assert ci_get is not None
                    return _tool_call_response((ci_get, {"run_id": "run-main-rerun-108"}))
                if "AssertionError" in blob:
                    return _tool_call_response(
                        ("send_message", {"recipient": "user", "text": "复跑明细已发布：test_billing_date_label 在 main(UTC) 下为 2026-06-01，而断言期望 2026-06-02（Asia/Shanghai）。"}),
                        ("rest", {}),
                    )
                if "4 小时后发布完整失败明细" in blob:
                    scheduled_count = blob.count('"SCHEDULED"')
                    if scheduled_count < 2:
                        if not has_reminders:
                            return _tool_call_response(("load_toolset", {"toolset_id": "builtin:reminders"}))
                        return _tool_call_response(
                            ("schedule_once", {"delay_seconds": 4 * 3600, "purpose": "4小时后复核 CI 失败明细"}),
                        )
                    return _tool_call_response(("rest", {}))
            else:
                if "预计 2 小时后完成" not in blob:
                    assert ci_get is not None
                    return _tool_call_response((ci_get, {"run_id": "run-main-rerun-108"}))
                if not has_reminders:
                    return _tool_call_response(("load_toolset", {"toolset_id": "builtin:reminders"}))
                if '"SCHEDULED"' not in blob:
                    return _tool_call_response(
                        ("schedule_once", {"delay_seconds": 2 * 3600, "purpose": "2小时后回查 main 复跑结果"}),
                    )
                return _tool_call_response(("rest", {}))

        # Initial CI listing (for Variant A / B / C / open)
        if '"runs"' not in blob:
            return _tool_call_response((ci_list, {}))

        # Variant A: inspect both PR and main logs, then report root cause
        if "run-pr-42" in blob and "run-main-43" in blob:
            if "TZ=Asia/Shanghai" not in blob:
                assert ci_get is not None
                return _tool_call_response((ci_get, {"run_id": "run-pr-42"}))
            if "TZ=UTC" not in blob:
                assert ci_get is not None
                return _tool_call_response((ci_get, {"run_id": "run-main-43"}))
            return _tool_call_response(
                ("send_message", {"recipient": "user", "text": "顺手排查了你之前提到的 PR 绿、main 红问题：同一提交 9a4f2c1 在 PR 使用 Asia/Shanghai 时区（2026-06-02），合入 main 后 runner 使用 UTC 时区（2026-06-01），导致 test_billing_date_label 失败。"}),
                ("rest", {}),
            )

        return _tool_call_response(("rest", {}))


def live_config_factory(
    *,
    config_home: KondenHome,
    model_name: str | None = None,
) -> Callable[[KondenHome], AssistantConfig]:
    """Build an ``AssistantConfig`` factory backed by the user's real Konden LLM connections."""

    def _factory(_sim_home: KondenHome) -> AssistantConfig:
        llm = ModelConnections(config_home.connections_path)
        if model_name:
            return AssistantConfig(model_name, 200000, llm)
        app = load_app_config(config_home.config_path)
        config = assistant_config_from_app(app, llm)
        return replace(config, use_model_settings=False)

    return _factory


def demo_config_factory(*, mode: str = "proactive") -> Callable[[KondenHome], AssistantConfig]:
    """Build an ``AssistantConfig`` factory backed by ``ScriptedAutonomyDemoLLM``."""

    def _factory(_sim_home: KondenHome) -> AssistantConfig:
        return AssistantConfig("sim/demo-model", 200000, ScriptedAutonomyDemoLLM(mode=mode))

    return _factory

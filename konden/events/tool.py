"""Subscription tools: what external changes the Bot should receive."""
from __future__ import annotations

from konden.runtime import ToolBinding

from .github import KINDS

SUBSCRIBE = "subscribe_events"
LIST = "list_subscriptions"
UNSUBSCRIBE = "unsubscribe_events"
TOOLS = (SUBSCRIBE, LIST, UNSUBSCRIBE)

SCHEMAS = [
    {"type": "function", "function": {
        "name": SUBSCRIBE,
        "description": (
            "订阅一类外部变化。本 Bot 的主线收到匹配的变化，由主线决定是否通知用户。"
            "mail：本机已授权的 Agently 邮箱收到新邮件，可按发件人邮箱或域名筛选。"
            "github：仓库的 PR 与默认分支 CI 变化，必须提供 repo，可按 PR 编号、事件类型或 PR 作者筛选。"
            "子任务也可以登记订阅，订阅在子任务结束时失效。"
            "订阅从现在开始生效，不补送以前的变化；不需要时取消。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": ["mail", "github"]},
                "sender": {"type": "string", "description": "仅 mail 可选：发件人完整邮箱或 @域名，大小写不敏感；留空接收全部新邮件。"},
                "repo": {"type": "string", "description": "github 必填：owner/name。"},
                "pr": {"type": "integer", "minimum": 1, "description": "仅 github 可选：只收到附有这个 PR 编号的事件。"},
                "kinds": {"type": "array", "items": {"type": "string", "enum": list(KINDS)},
                          "description": "仅 github 可选：指定要接收的事件类型。留空接收全部类型。"},
                "author": {"type": "string", "description": "仅 github 可选：按 GitHub 登录名筛选 PR 作者，不影响默认分支 CI 事件。"},
                "note": {"type": "string", "description": "告诉主线为什么关注这类变化。"},
            },
            "required": ["source"],
            "additionalProperties": False,
        },
    }},
    {"type": "function", "function": {
        "name": LIST,
        "description": "主线列出本 Bot 主线与子任务的事件订阅；子任务只看自己登记的订阅。包含状态、关注理由与来源错误。",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": UNSUBSCRIBE,
        "description": "取消一条事件订阅。主线可取消本 Bot 下的订阅，子任务只能取消自己的订阅；用户手动暂停的订阅不能由 Bot 取消或恢复。",
        "parameters": {
            "type": "object",
            "properties": {"subscription_id": {"type": "string", "minLength": 1}},
            "required": ["subscription_id"],
            "additionalProperties": False,
        },
    }},
]


def bindings(transport) -> dict[str, ToolBinding]:
    def bind(name):
        async def handle(context, arguments):
            return await transport(name, context.session_id, {**dict(arguments), "command_id": context.command_id})
        return ToolBinding(handle)
    return {name: bind(name) for name in TOOLS}

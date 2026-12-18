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
            "仅主线管理订阅。匹配的变化送回主线，由主线决定是否通知用户。"
            "mail：本机已授权的 Agently 邮箱收到新邮件，可按发件人邮箱或域名筛选。"
            "github：仓库的 PR 与默认分支 CI 变化，必须提供 repo，可按 PR 编号、事件类型或 PR 作者筛选。"
            "飞书机器人消息用 feishu。其他已登记来源用 list_subscriptions 查看来源名和可筛选字段。"
            "分身请用 send 向 main 说明背景和关注理由，由主线决定是否订阅。"
            "订阅从现在开始生效，不补送以前的变化；不需要时取消。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "mail、github、feishu 或已登记的事件来源名。"},
                "match": {"type": "object", "additionalProperties": {"type": "string"},
                          "description": "仅飞书和其他登记来源可用。各字段均须精确匹配。飞书可用 chat_type（p2p 或 group）、chat_id、sender_id、message_type。省略接收全部匹配来源的事件。"},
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
        "description": "仅主线可查看事件订阅。包含已登记来源、筛选字段、状态、关注理由与来源错误。",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": UNSUBSCRIBE,
        "description": "取消一条事件订阅。仅主线可取消订阅。用户手动暂停的订阅不能由主线取消或恢复。",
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

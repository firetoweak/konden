"""Subscription tools: what changes should wake this Session."""
from __future__ import annotations

from konden.runtime import ToolBinding

SUBSCRIBE = "subscribe_events"
LIST = "list_subscriptions"
UNSUBSCRIBE = "unsubscribe_events"
TOOLS = (SUBSCRIBE, LIST, UNSUBSCRIBE)

SCHEMAS = [
    {"type": "function", "function": {
        "name": SUBSCRIBE,
        "description": (
            "订阅一类外部变化，变化发生时会叫醒你，不必自己反复去查。"
            "github：某个仓库的 PR 变化（opened、pushed、checks_finished、conflicting、merged、closed），可只看一个 PR；"
            "git：已挂载项目某个本地分支有新提交（branch_updated）。"
            "这条工作线自己分支上的 PR 变化会自动送到这里，不需要订阅；你自己的推送不会叫醒你。"
            "订阅从现在开始生效，不补送以前的变化；不需要时取消。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": ["github", "git"]},
                "repo": {"type": "string", "description": "github 用：owner/name。"},
                "pr": {"type": "integer", "minimum": 1, "description": "github 可选：只看这个 PR。"},
                "project": {"type": "string", "description": "git 用：已挂载的项目名称。"},
                "branch": {"type": "string", "description": "git 用：分支名，例如 main。"},
                "kinds": {"type": "array", "items": {"type": "string"}, "description": "可选：只要这些变化。"},
                "note": {"type": "string", "description": "给以后的自己：为什么订阅、收到后打算做什么。"},
            },
            "required": ["source"],
            "additionalProperties": False,
        },
    }},
    {"type": "function", "function": {
        "name": LIST,
        "description": "列出你当前的事件订阅，以及来源暂时读取失败的原因。",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": UNSUBSCRIBE,
        "description": "取消一条你的事件订阅。",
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

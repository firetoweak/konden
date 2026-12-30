"""External event tools, loaded on demand or exposed by a received event."""
from __future__ import annotations

from konden.assistant.builtin_tools import current_command_id
from konden.assistant.host.inbox import INBOX_BATCH_FACT
from konden.assistant.toolsets import LoadedTool, LoadedToolset, ToolsetDescriptor
from konden.events.ingress import EVENT_FACT
from konden.events.tool import LIST, SCHEMAS
from konden.runtime import DomainFactCommitted

TOOLSET = "builtin:events"


def first_event_sequence(events) -> int | None:
    for event in events:
        if isinstance(event.payload, DomainFactCommitted) and (
            event.payload.fact_type == EVENT_FACT
            or (event.payload.fact_type == INBOX_BATCH_FACT and bool(event.payload.data.get("has_external")))
        ):
            return event.sequence
    return None


def schemas(events):
    return SCHEMAS if first_event_sequence(events) is not None else []


class EventToolsetProvider:
    def __init__(self, transport, session_id):
        self.transport, self.session_id = transport, session_id

    def descriptors(self):
        return (ToolsetDescriptor(TOOLSET, "按条件订阅外部事件，匹配时主动唤醒。可检索待送达和已合并的事件原文，查看全局订阅、管理自己的订阅。"),)

    def handles(self, toolset_id):
        return toolset_id == TOOLSET

    def _execute(self, name):
        async def execute(arguments):
            request = dict(arguments)
            if name != LIST:
                request["command_id"] = current_command_id()
            return await self.transport(name, self.session_id, request)
        return execute

    async def load(self, toolset_id, revision):
        tools = tuple(LoadedTool(**schema["function"], execute=self._execute(schema["function"]["name"])) for schema in SCHEMAS)
        return LoadedToolset(tools)

    def restore(self, toolset_id, revision, tools):
        return tuple(LoadedTool(tool.name, tool.description, dict(tool.parameters), self._execute(tool.name),
                                tool.provider_data) for tool in tools)

"""External event tools, loaded on demand or exposed by a received event."""
from __future__ import annotations

from konden.assistant.builtin_tools import current_command_id
from konden.assistant.toolsets import LoadedTool, ToolsetDescriptor
from konden.events.ingress import EVENT_FACT
from konden.events.tool import LIST, SCHEMAS
from konden.runtime import DomainFactCommitted

TOOLSET = "builtin:events"


def schemas(events):
    return SCHEMAS if any(isinstance(event.payload, DomainFactCommitted)
                         and event.payload.fact_type == EVENT_FACT for event in events) else []


class EventToolsetProvider:
    def __init__(self, transport, session_id):
        self.transport, self.session_id = transport, session_id

    def descriptors(self):
        return (ToolsetDescriptor(TOOLSET, "主线订阅飞书消息、邮箱、GitHub PR 与 CI 变化或其他登记来源，查看或取消订阅。分身用 send 向 main 提建议。", revision=2),)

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
        return tuple(LoadedTool(**schema["function"], execute=self._execute(schema["function"]["name"])) for schema in SCHEMAS)

    def restore(self, toolset_id, revision, tools):
        return tuple(LoadedTool(tool.name, tool.description, dict(tool.parameters), self._execute(tool.name),
                                tool.provider_data) for tool in tools)

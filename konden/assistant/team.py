"""Built-in team tools, loaded explicitly or made visible by collaboration facts."""
from __future__ import annotations

from copy import deepcopy

from konden.assistant.agent_messages import (
    CREATE_GROUP,
    LIST_COLLEAGUES,
    MESSAGE_SCHEMAS,
    SEND_COLLEAGUE_MESSAGE,
    SEND_GROUP_MESSAGE,
    _send,
    record_limit,
)
from konden.assistant.agents import (
    GROUP_CREATED,
    GROUP_DISSOLVED,
    GROUP_MESSAGE,
    PRIVATE_MESSAGE,
)
from konden.assistant.builtin_tools import current_command_id
from konden.assistant.context.prompt import TEAM_PROMPT
from konden.assistant.toolsets import LoadedTool, ToolsetDescriptor
from konden.runtime import DomainFactCommitted

TOOLSET = "builtin:team"
TOOLS = (LIST_COLLEAGUES, SEND_COLLEAGUE_MESSAGE, CREATE_GROUP, SEND_GROUP_MESSAGE)
SCHEMAS = deepcopy([schema for schema in MESSAGE_SCHEMAS if schema["function"]["name"] in TOOLS])
next(schema["function"] for schema in SCHEMAS if schema["function"]["name"] == LIST_COLLEAGUES)["description"] += "\n\n" + TEAM_PROMPT


def schemas(events):
    groups = set()
    for event in events:
        fact = event.payload
        if not isinstance(fact, DomainFactCommitted):
            continue
        if fact.fact_type in (PRIVATE_MESSAGE, GROUP_MESSAGE):
            return SCHEMAS
        if fact.fact_type == GROUP_CREATED:
            groups.add(fact.data["group"])
        elif fact.fact_type == GROUP_DISSOLVED:
            groups.discard(fact.data["group"])
    return SCHEMAS if groups else []


class TeamToolsetProvider:
    def __init__(self, transport, journal, session_id):
        self.transport, self.journal, self.session_id = transport, journal, session_id

    def descriptors(self):
        return (ToolsetDescriptor(TOOLSET, "团队协作：查同事、发同事私信、创建群聊和群发言，含协作约定。"),)

    def handles(self, toolset_id):
        return toolset_id == TOOLSET

    def _execute(self, name):
        async def execute(arguments):
            if name == LIST_COLLEAGUES:
                if arguments:
                    return {"ok": False, "code": "INVALID_ARGUMENT", "error": "list_colleagues 不接受参数。"}
                return await self.transport(name, self.session_id, {})
            command_id = current_command_id()
            result = await _send(name, self.transport, self.session_id, command_id, arguments)
            await record_limit(self.journal, self.session_id, command_id, result)
            return result
        return execute

    async def load(self, toolset_id, revision):
        return tuple(LoadedTool(**schema["function"], execute=self._execute(schema["function"]["name"])) for schema in SCHEMAS)

    def restore(self, toolset_id, revision, tools):
        return tuple(LoadedTool(tool.name, tool.description, dict(tool.parameters), self._execute(tool.name),
                                tool.provider_data) for tool in tools)

"""Team capabilities must be discoverable without bloating every Bot request."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from konden.assistant import team
from konden.assistant.agent_messages import SEND_COLLEAGUE_MESSAGE, SEND_MESSAGE, _send
from konden.assistant.agents import (
    AgentCreated,
    GroupCreated,
    GroupDissolved,
    PrivateMessage,
    Speaker,
    fact_arguments,
)
from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.context.prompt import TEAM_PROMPT
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from konden.runtime import AgentRuntime
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.workspaces import workspace_record


class TeamTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.journal = MemoryJournal()
        self.llm = AsyncMock()
        self.transport = AsyncMock(return_value={"ok": True, "code": "DELIVERED"})
        self.runtime = AgentRuntime(self.journal, None, {})
        await self.runtime.create_session("bot")
        await self.runtime.receive_domain_fact("bot", "session.directory", {"directory": str(self.root)},
                                               source="workspace", delivery_id="directory")
        await self.fact(AgentCreated(name="Ada", directory=str(self.root)))
        self.assembly = await build_assistant_assembly(
            AssistantConfig(model_name="test", compact_threshold_tokens=200000, llm=self.llm),
            None, self.journal, session_id="bot", workspace=workspace_record(self.root),
            session_transport=self.transport, home=KondenHome(self.root / "home"))
        self.runtime = self.assembly.runtime
        await self.assembly.catalog.sync(self.runtime, "bot")
        self.transport.reset_mock()

    async def asyncTearDown(self):
        await self.assembly.scheduler.close()
        self.directory.cleanup()

    async def fact(self, fact):
        await self.runtime.receive_domain_fact("bot", **fact_arguments(
            fact, delivery_id=str(len(await self.journal.snapshot("bot")))))

    async def schemas(self):
        decision = self.runtime.step_runner._decision_maker
        schemas = decision.schemas_for(await self.runtime.state("bot"), await self.runtime.snapshot("bot"))
        self.assertEqual(len(schemas), len({schema["function"]["name"] for schema in schemas}))
        return {schema["function"]["name"]: schema["function"] for schema in schemas}

    async def test_membership_and_received_messages_expose_team_tools(self):
        initial = await self.schemas()
        self.assertTrue(set(team.TOOLS).isdisjoint(initial))
        self.assertEqual(initial[SEND_MESSAGE]["parameters"]["properties"]["recipient"]["enum"], ["user"])
        decision = self.runtime.step_runner._decision_maker
        self.assertNotIn(TEAM_PROMPT, decision.prompt_for(await self.runtime.state("bot")))
        await self.fact(GroupCreated(group="开发", members=["Ada", "Lin"]))
        self.assertTrue(set(team.TOOLS) <= (await self.schemas()).keys())
        await self.fact(GroupDissolved(group="开发"))
        self.assertTrue(set(team.TOOLS).isdisjoint(await self.schemas()))
        await self.fact(PrivateMessage(message_id="peer", sender=Speaker(kind="agent", name="Lin"),
            recipient="Ada", reply_to=None, thread_id="peer", hop=0, origin="origin", text="有新结果"))
        self.assertTrue(set(team.TOOLS) <= (await self.schemas()).keys())

    async def test_explicit_load_executes_and_restores_without_duplicate_automatic_tools(self):
        self.llm.chat.side_effect = [LLMCallResult(LLMResponse(calls=(call,)), LLMUsage(input_tokens=1, output_tokens=1))
            for call in (ToolCall("load", "load_toolset", '{"toolset_id":"builtin:team"}'),
                         ToolCall("send", SEND_COLLEAGUE_MESSAGE, '{"recipient":"Lin","text":"请核对"}'))]
        await self.runtime.receive_user_message("bot", "联系 Lin", delivery_id="user")
        for _ in range(2):
            await self.runtime.advance("bot")
            while self.runtime.dispatcher.active_count:
                await asyncio.sleep(0)
        sends = [call for call in self.transport.await_args_list if call.args[0] == SEND_MESSAGE]
        self.assertEqual(len(sends), 1)
        operation, session_id, request = sends[0].args
        self.assertEqual((operation, session_id, request["recipient"]), (SEND_MESSAGE, "bot", "Lin"))
        self.assertTrue(request["command_id"])
        await self.assembly.surface.rehydrate("bot", await self.journal.snapshot("bot"))
        await self.fact(GroupCreated(group="开发", members=["Ada", "Lin"]))
        schemas = await self.schemas()
        self.assertTrue(set(team.TOOLS) <= schemas.keys())
        self.assertIn(TEAM_PROMPT, schemas["list_colleagues"]["description"])

    async def test_private_message_tools_cannot_exchange_recipient_scopes(self):
        for name, recipient in ((SEND_MESSAGE, "Lin"), (SEND_COLLEAGUE_MESSAGE, "user")):
            result = await _send(name, self.transport, "bot", "command", {"recipient": recipient, "text": "text"})
            self.assertEqual(result["code"], "INVALID_RECIPIENT")
        self.transport.assert_not_awaited()

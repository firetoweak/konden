from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from konden.assistant.agent_messages import (
    LIST_COLLEAGUES,
    SEND_COLLEAGUE_MESSAGE,
    SEND_MESSAGE,
    message_bindings,
    recover_message_attempts,
    send_colleague_message,
)
from konden.assistant.agents import (
    COMMUNICATION_LIMIT_REACHED,
    PRIVATE_MESSAGE,
    AgentCreated,
    AgentRecord,
    PrivateMessage,
    Speaker,
    fact_arguments,
    parse_agent_fact,
)
from konden.assistant.commands import COMMAND_FINISHED
from konden.assistant.conversations import project_conversation
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.assistant.host.agent_messages import AgentMessages
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.assistant.sessions import session_view
from konden.filesystem.registry import WorkspaceRegistry
from konden.paths import KondenHome
from konden.runtime import (
    AgentRuntime,
    CommandPhase,
    DomainFactCommitted,
    InvokeTool,
    ModelDecision,
    SqliteJournal,
    ToolBinding,
    replay,
)
from konden.runtime.dispatcher import AttemptContext
from tests.assistant.test_runner import ScriptedDecisionMaker
from tests.fixtures.memory_journal import MemoryJournal


class AgentMessagesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = TemporaryDirectory()
        self.root = Path(self.directory.name).resolve()
        self.home = KondenHome(self.root / "home")
        self.store = SessionStore(self.home.runtime_sessions_root)
        project = self.root / "project"
        project.mkdir()
        registry = WorkspaceRegistry.load(self.home.workspaces_path)
        self.workspace = registry.register_path(project)
        other = self.root / "other"
        other.mkdir()
        self.other = registry.register_path(other)
        self.host = HostSupervisor(self.store, None, self.home, None, llm=None, workspaces=registry)
        for session_id, _workspace in (("Ada", self.workspace), ("Lin", self.workspace),
                                      ("Third", self.workspace), ("Elsewhere", self.other)):
            await self.store.create(session_id, directory=project, initial_fact=fact_arguments(
                AgentCreated(name=session_id, directory=str(project)), delivery_id="created"))

        async def deliver(operation, session_id, arguments):
            self.assertEqual(operation, "fact")
            await AgentRuntime(self.journal(session_id), None, {}).receive_domain_fact(session_id, **arguments)

        self.deliver = AsyncMock(side_effect=deliver)
        self.request_patch = patch.object(self.host, "request", self.deliver)
        self.request_patch.start()
        self.commands = {}

    async def asyncTearDown(self):
        self.request_patch.stop()
        await self.host.close()
        self.directory.cleanup()

    def journal(self, session_id):
        return SqliteJournal(self.store.require(session_id))

    async def transport(self, operation, session_id, arguments):
        return await self.host._route(operation, session_id, arguments)

    async def command(self, sender, label):
        """A real Command in the sender's Journal; the same label reuses it."""
        key = (sender, label)
        if key not in self.commands:
            runtime = AgentRuntime(self.journal(sender), ScriptedDecisionMaker((lambda _: ModelDecision(
                command_requests=(InvokeTool(SEND_COLLEAGUE_MESSAGE, (("recipient", "x"), ("text", "t"))),)),)),
                {SEND_COLLEAGUE_MESSAGE: ToolBinding(AsyncMock(return_value={
                    "ok": False, "code": "RECIPIENT_NOT_FOUND", "error": "没有这位同事。",
                }))})
            await runtime.receive_user_message(sender, label, delivery_id=label)
            self.commands[key] = (await runtime.advance(sender)).step.commands[0].command_id
            # Settle it so the sender's next decision is not held behind it.
            await runtime.dispatcher.start_pending(sender)
            while runtime.dispatcher.active_count:
                await asyncio.sleep(0)
        return self.commands[key]

    async def send(self, sender="Ada", recipient="Lin", command="one", reply_to=None):
        return await send_colleague_message(self.transport, sender, await self.command(sender, command),
                                  {"recipient": recipient, "text": "请核对接口", "reply_to": reply_to})

    async def messages(self, session_id):
        return [parse_agent_fact(event.payload) for event in await self.journal(session_id).snapshot(session_id)
                if isinstance(event.payload, DomainFactCommitted) and event.payload.fact_type == PRIVATE_MESSAGE]

    async def test_delivery_identity_is_stable_and_reply_inherits_thread(self):
        first = await self.send()
        again = await self.send()
        self.assertEqual(first, again)
        self.deliver.assert_awaited_once()
        reply = await self.send("Lin", "Ada", "reply", first["data"]["message_id"])
        received, = await self.messages("Lin")
        response, = await self.messages("Ada")
        self.assertEqual(received.hop, 0)
        self.assertEqual(response.hop, 1)
        self.assertEqual(response.thread_id, received.thread_id)
        self.assertEqual(response.message_id, reply["data"]["message_id"])
        self.assertEqual(response.sender.name, "Lin")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            await send_colleague_message(self.transport, "Ada", await self.command("Ada", "one"),
                               {"recipient": "Lin", "text": "different"})

    async def test_child_sends_as_bot_and_replies_return_to_the_original_line_after_restart(self):
        from konden.assistant.subtasks import (
            DelegateIntent,
            task_fact_arguments,
        )
        child = "Ada/sub-work"
        await self.store.create(child, directory=self.root / "project", initial_fact=task_fact_arguments(
            DelegateIntent("work", "Ada", child, "核对接口", handoff="只读核对")))
        first = await self.send(child, "Lin", "question")
        message, = await self.messages("Lin")
        self.assertEqual((message.sender.name, message.sender_session_id), ("Ada", child))
        self.assertEqual((await self.send(child, "Ada", "self"))["code"], "SELF_MESSAGE")
        reply = await self.send("Lin", "Ada", "answer", first["data"]["message_id"])
        self.assertEqual(await self.messages("Ada"), [])
        self.assertEqual(len(await self.messages(child)), 1)
        self.host.agent_messages = AgentMessages(self.host)
        self.assertEqual(await self.send("Lin", "Ada", "answer", first["data"]["message_id"]), reply)
        self.assertEqual(len(await self.messages(child)), 1)

    async def test_renamed_peer_keeps_replies_and_delivery_receipts(self):
        first = await self.send()
        await self.host.rename_agent("Lin", "小林")
        retried = await self.send()
        self.assertEqual(retried["data"]["message_id"], first["data"]["message_id"])
        self.assertEqual(retried["data"]["recipient"], "小林")
        self.assertEqual(len(await self.messages("Lin")), 1)
        self.assertEqual((await self.send(recipient="Lin", command="old-address"))["code"], "RECIPIENT_NOT_FOUND")
        reply = await self.send(sender="Lin", recipient="Ada", command="reply", reply_to=first["data"]["message_id"])
        self.assertEqual(reply["code"], "DELIVERED")
        response, = await self.messages("Ada")
        self.assertEqual(response.sender.name, "小林")
        self.assertEqual(response.hop, 1)

    async def test_reused_name_separates_retries_replies_and_new_mail_after_restart(self):
        first = await self.send()
        # The old sender's name is all that pre-upgrade incoming messages recorded.
        old = PrivateMessage(message_id="legacy", sender=Speaker(kind="agent", name="Lin"), recipient="Ada",
                             reply_to=None, thread_id="legacy", hop=0, origin="origin", text="旧私信")
        await AgentRuntime(self.journal("Ada"), None, {}).receive_domain_fact(
            "Ada", **fact_arguments(old, delivery_id="legacy"))
        await self.host.delete_agent("Lin")
        new = await self.host.create_agent(name="Lin")
        self.host.agent_messages = AgentMessages(self.host)
        self.assertEqual(await self.send(), first)
        # An interrupted attempt with only a name and no receipt cannot target the replacement.
        unresolved = await self.transport(SEND_MESSAGE, "Ada", {
            "command_id": await self.command("Ada", "interrupted"), "recipient": "Lin",
            "text": "旧任务", "reply_to": None, "recovering": True})
        self.assertEqual(unresolved["code"], "RECIPIENT_UNCONFIRMED")
        for ref in ("legacy", first["data"]["message_id"]):
            self.assertEqual((await self.send(command="quote-" + ref, reply_to=ref))["code"], "INVALID_REPLY")
        self.assertEqual(await self.messages(new.session_id), [])
        fresh = await self.send(command="fresh")
        received, = await self.messages(new.session_id)
        self.assertEqual((received.sender_session_id, received.message_id), ("Ada", fresh["data"]["message_id"]))
        self.assertEqual(len(await self.messages("Lin")), 1)

    async def test_known_address_errors_and_same_pair_reply_validation(self):
        for name, code in (("Nobody", "RECIPIENT_NOT_FOUND"), ("Ada", "SELF_MESSAGE")):
            self.assertEqual((await self.send(recipient=name))["code"], code)
        foreign = await self.send("Third", "Lin", "foreign")
        for reference in ("missing", foreign["data"]["message_id"]):
            self.assertEqual((await self.send(reply_to=reference))["code"], "INVALID_REPLY")
        self.assertEqual(len(await self.messages("Lin")), 1)
        colleagues = await self.transport(LIST_COLLEAGUES, "Ada", {})
        self.assertEqual([entry["name"] for entry in colleagues["data"]["colleagues"]],
                         ["Elsewhere", "Lin", "Third"])
        self.assertEqual({entry["directory"] for entry in colleagues["data"]["colleagues"]},
                         {str((await self.host.agents.resolve(name)).directory)
                          for name in ("Elsewhere", "Lin", "Third")})

    async def test_colleague_status_follows_host_facts_without_internal_identifiers(self):
        async def statuses():
            colleagues = (await self.transport(LIST_COLLEAGUES, "Ada", {}))["data"]["colleagues"]
            for entry in colleagues:
                self.assertEqual(set(entry), {"name", "directory", "projects", "status", "since"})
                last = (await self.journal(entry["name"]).snapshot(entry["name"]))[-1]
                self.assertEqual(entry["since"], last.occurred_at.astimezone().isoformat(timespec="minutes"))
            return {entry["name"]: entry["status"] for entry in colleagues}

        self.assertEqual(await statuses(), {"Elsewhere": "idle", "Lin": "idle", "Third": "idle"})
        with patch.object(self.host, "activity", lambda session_id: "running" if session_id == "Lin" else "idle"):
            self.assertEqual(await statuses(), {"Elsewhere": "idle", "Lin": "working", "Third": "idle"})

    async def test_external_arguments_cannot_supply_sender_thread_or_count(self):
        for extra in ({"sender": "Third"}, {"hop": 0}, {"thread_id": "new"}, {"text": " "}):
            result = await send_colleague_message(self.transport, "Ada", "one", {"recipient": "Lin", "text": "hi", **extra})
            self.assertEqual(result["code"], "INVALID_ARGUMENT")
        self.assertEqual(await self.messages("Lin"), [])

    async def test_tenth_reply_is_allowed_next_is_reported_durably_to_human(self):
        first = await self.send()
        reference = first["data"]["message_id"]
        for hop in range(1, 11):
            sender, recipient = ("Lin", "Ada") if hop % 2 else ("Ada", "Lin")
            result = await self.send(sender, recipient, f"reply-{hop}", reference)
            self.assertTrue(result["ok"])
            reference = result["data"]["message_id"]
        binding = message_bindings(self.transport, self.journal("Lin"))[SEND_COLLEAGUE_MESSAGE]
        args = {"recipient": "Ada", "text": "继续", "reply_to": reference}
        runtime = AgentRuntime(self.journal("Lin"), ScriptedDecisionMaker((lambda _: ModelDecision(
            command_requests=(InvokeTool(SEND_COLLEAGUE_MESSAGE, tuple(args.items())),)),)),
            {SEND_COLLEAGUE_MESSAGE: binding})
        await runtime.receive_user_message("Lin", "继续", delivery_id="limit")
        advanced = await runtime.advance("Lin")
        async with asyncio.timeout(3):
            while runtime.dispatcher.active_count:
                await asyncio.sleep(0)
        command = (await runtime.state("Lin")).command(advanced.step.commands[0].command_id)
        attempt, = command.attempts
        self.assertEqual(command.outcome.value["code"], "HOP_LIMIT_REACHED")
        context = AttemptContext("Lin", command.command.command_id, attempt.attempt_id, 1)
        for _ in range(2):
            result = await binding.handler(context, args)
            self.assertEqual(result["code"], "HOP_LIMIT_REACHED")
            self.assertNotIn("另起", result["error"])
        self.assertEqual(len(await self.messages("Ada")), 5)
        events = await self.journal("Lin").snapshot("Lin")
        notices = [event for event in events if isinstance(event.payload, DomainFactCommitted)
                   and event.payload.fact_type == COMMUNICATION_LIMIT_REACHED]
        self.assertEqual(len(notices), 1)
        self.assertFalse(notices[0].payload.requests_decision)
        state = replay("Lin", events)
        view = project_conversation("Lin", events, state.state.steps, session=session_view(state.state))
        self.assertIn("需要你判断", view.items[-1].text)

    async def test_narrow_recovery_resolves_original_command_with_or_without_prior_delivery(self):
        for delivered in (True, False):
            session_id = f"Sender-{delivered}"
            identity = AgentCreated(name=session_id, directory=str(self.root))
            await self.store.create(session_id, directory=self.root,
                                    initial_fact=fact_arguments(identity, delivery_id="created"))
            await self.host.agents.add(AgentRecord(session_id, identity))
            entered = asyncio.Event()

            async def interrupted(context, arguments):
                if delivered:
                    await send_colleague_message(self.transport, context.session_id, context.command_id, arguments)
                entered.set()
                await asyncio.Event().wait()

            journal = self.journal(session_id)
            runtime = AgentRuntime(journal, ScriptedDecisionMaker((lambda _: ModelDecision(command_requests=(
                InvokeTool(SEND_COLLEAGUE_MESSAGE, (("recipient", "Lin"), ("text", "recover me"))),)),)),
                {SEND_COLLEAGUE_MESSAGE: ToolBinding(interrupted)})
            await runtime.advance(session_id)
            await runtime.dispatcher.start_pending(session_id)
            await asyncio.wait_for(entered.wait(), 3)
            await runtime.dispatcher.close()
            await journal.prepare_recovery(session_id)
            self.assertEqual(replay(session_id, await journal.snapshot(session_id)).state.commands[0].phase, CommandPhase.UNKNOWN)
            await recover_message_attempts(journal, session_id, self.transport)
            await recover_message_attempts(journal, session_id, self.transport)
            state = replay(session_id, await journal.snapshot(session_id)).state
            command, = state.commands
            self.assertIsNotNone(command.outcome)
            self.assertEqual(command.outcome.value["code"], "DELIVERED")
            self.assertIsNot(command.phase, CommandPhase.UNKNOWN)
            matching = [message for message in await self.messages("Lin") if message.sender.name == session_id]
            self.assertEqual(len(matching), 1)
            self.assertEqual(command.outcome.value["data"]["message_id"], matching[0].message_id)

    async def test_lost_user_receipt_preserves_one_visible_message(self):
        journal = self.journal("Ada")
        delivered = asyncio.Event()

        async def interrupted_sink(*_):
            delivered.set()
            await asyncio.Event().wait()

        runtime = AgentRuntime(journal, ScriptedDecisionMaker((lambda _: ModelDecision(
            content="工作记录", command_requests=(InvokeTool(SEND_MESSAGE, (("recipient", "user"), ("text", "报价已到"))),)),)),
            message_bindings(self.transport, journal, interrupted_sink))
        await runtime.advance("Ada")
        await runtime.dispatcher.start_pending("Ada")
        await asyncio.wait_for(delivered.wait(), 3)
        await runtime.dispatcher.close()
        await journal.prepare_recovery("Ada")
        await recover_message_attempts(journal, "Ada", self.transport)
        events = await journal.snapshot("Ada")
        state = replay("Ada", events).state
        command, = state.commands
        assert command.outcome.value["code"] == "USER_MESSAGE_SENT"
        view = project_conversation("Ada", events, state.steps, session=session_view(state))
        assert [(i.output_id, i.text) for i in view.items if i.kind == "step" and i.text] == [
            (command.command.command_id, "报价已到")]

    async def test_background_reports_are_delivered_regardless_of_input_order(self):
        reports = ("复制已完成", "校验一致", "切换受阻，原件保留", "最终结果：未删除原件")
        for inputs in (("background",), ("background", "user"), ("user", "background")):
            with self.subTest(inputs=inputs):
                journal = MemoryJournal()
                sink = AsyncMock()
                runtime = AgentRuntime(journal, ScriptedDecisionMaker((
                    lambda _: ModelDecision(content="开始处理用户交办的迁移"),
                    lambda _: ModelDecision(command_requests=tuple(
                        InvokeTool(SEND_MESSAGE, (("recipient", "user"), ("text", text))) for text in reports)),
                )), message_bindings(None, journal, sink))
                await runtime.create_session("bot")
                await runtime.receive_user_message("bot", "迁移后告诉我结果", delivery_id="request")
                await runtime.advance("bot")
                for source in inputs:
                    if source == "user":
                        await runtime.receive_user_message("bot", "进展如何？", delivery_id="follow-up")
                    else:
                        await runtime.receive_domain_fact("bot", COMMAND_FINISHED, {}, source="commands",
                                                          delivery_id="finished", requests_decision=True)
                step = (await runtime.advance("bot")).step
                await runtime.dispatcher.start_pending("bot")
                while runtime.dispatcher.active_count:
                    await asyncio.sleep(0)
                state = await runtime.state("bot")
                self.assertEqual([state.command(command.command_id).outcome.value["code"]
                                  for command in step.commands], ["USER_MESSAGE_SENT"] * len(reports))
                events = await journal.snapshot("bot")
                self.assertCountEqual([event.payload.data["text"] for event in events
                                       if isinstance(event.payload, DomainFactCommitted)
                                       and event.payload.fact_type == USER_MESSAGE_SENT], reports)
                self.assertCountEqual([call.args[2] for call in sink.await_args_list], reports)

    async def test_one_origin_bounds_new_chains_and_the_replies_it_drives(self):
        async def decide(session_id, *decisions):
            runtime = AgentRuntime(self.journal(session_id), ScriptedDecisionMaker(decisions),
                                   {SEND_COLLEAGUE_MESSAGE: ToolBinding(AsyncMock(return_value=None))})
            for _ in decisions:
                step = (await runtime.advance(session_id)).step
            while runtime.dispatcher.active_count:
                await asyncio.sleep(0)
            return step.commands

        def tasks(_):
            return ModelDecision(command_requests=tuple(
                    InvokeTool(SEND_COLLEAGUE_MESSAGE, (("recipient", "Lin"), ("text", f"任务{index}"))) for index in range(4)))
        await AgentRuntime(self.journal("Ada"), None, {}).receive_user_message("Ada", "分头去做", delivery_id="human")
        commands = await decide("Ada", lambda _: ModelDecision(content="你好"), tasks)
        with patch("konden.assistant.host.agent_messages.MAX_MESSAGES_PER_ORIGIN", 3):
            codes = [(await send_colleague_message(self.transport, "Ada", command.command_id,
                                         {"recipient": recipient, "text": "新话题"}))["code"]
                     for command, recipient in zip(commands, ("Lin", "Third", "Lin", "Third"), strict=True)]
            # New chains cannot escape the budget of the human message that drove them.
            self.assertEqual(codes, ["DELIVERED"] * 3 + ["ORIGIN_LIMIT_REACHED"])
            reply, = await decide("Lin", lambda _: ModelDecision(content="你好"), lambda _: ModelDecision(
                command_requests=(InvokeTool(SEND_COLLEAGUE_MESSAGE, (("recipient", "Ada"), ("text", "收到"))),)))
            result = await send_colleague_message(self.transport, "Lin", reply.command_id, {"recipient": "Ada", "text": "收到"})
            self.assertEqual(result["code"], "ORIGIN_LIMIT_REACHED")
            await AgentRuntime(self.journal("Third"), None, {}).receive_user_message("Third", "问问 Ada", delivery_id="human")
            # The human input overtakes Ada's pending message and has its own budget.
            fresh, = await decide("Third", lambda _: ModelDecision(
                command_requests=(InvokeTool(SEND_COLLEAGUE_MESSAGE, (("recipient", "Ada"), ("text", "在吗"))),)))
            result = await send_colleague_message(self.transport, "Third", fresh.command_id, {"recipient": "Ada", "text": "在吗"})
            self.assertEqual(result["code"], "DELIVERED")

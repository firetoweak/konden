from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from konden.assistant.agent_messages import SEND_GROUP_MESSAGE
from konden.assistant.agents import (
    GROUP_ATTENTION,
    GROUP_CREATED,
    GROUP_MESSAGE,
    AgentCreated,
    GroupCreated,
    GroupMessage,
    Speaker,
    fact_arguments,
    identity_for_model,
    parse_agent_fact,
)
from konden.assistant.host.agent_groups import (
    AgentGroups,
    GroupDissolvedError,
    GroupNameTaken,
)
from konden.assistant.host.agent_roster import AgentNotFound
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.filesystem.registry import WorkspaceRegistry
from konden.paths import KondenHome
from konden.runtime import (
    AgentRuntime,
    DomainFactCommitted,
    InvokeTool,
    ModelDecision,
    SqliteJournal,
    ToolBinding,
)
from tests.assistant.test_runner import ScriptedDecisionMaker

MEMBERS = ("Ada", "Lin", "Third")
# A scripted speech quoting the message its speaker was last called to answer.
ANSWER = object()


class AgentGroupsTest(unittest.IsolatedAsyncioTestCase):
    """Exercise group delivery independently of members' ongoing work."""

    async def asyncSetUp(self):
        self.directory = TemporaryDirectory()
        self.root = Path(self.directory.name).resolve()
        self.home = KondenHome(self.root / "home")
        self.store = SessionStore(self.home.runtime_sessions_root)
        registry = WorkspaceRegistry.load(self.home.workspaces_path)
        project, other = self.root / "project", self.root / "other"
        project.mkdir()
        other.mkdir()
        self.workspace, self.other = registry.register_path(project), registry.register_path(other)
        self.host = HostSupervisor(self.store, None, self.home, None, llm=None, workspaces=registry)
        for name, _workspace in (*((name, self.workspace) for name in MEMBERS), ("Elsewhere", self.other)):
            await self.store.create(name, directory=project, initial_fact=fact_arguments(
                AgentCreated(name=name, directory=str(project)), delivery_id="created"))
            # Each Agent has already introduced itself; later decisions answer group facts.
            await AgentRuntime(self.journal(name), ScriptedDecisionMaker((lambda _: ModelDecision(content="你好"),)),
                               {}).advance(name)

        async def deliver(operation, session_id, arguments):
            self.assertEqual(operation, "fact")
            event = await AgentRuntime(self.journal(session_id), None, {}).receive_domain_fact(session_id, **arguments)
            if arguments["fact_type"] == GROUP_ATTENTION and event.event_id not in self.delivered:
                self.delivered.add(event.event_id)
                self.calls.append(session_id)
                self.work.append(asyncio.create_task(self.attend(session_id, arguments["data"]["message_id"])))

        self.calls = []
        self.speeches = {}
        self.work = []
        self.delivered = set()
        self.replying = {}
        self.member_locks = {}
        self.next_speech = 0
        self.model = AsyncMock(side_effect=self.turn)
        patcher = patch.object(self.host, "request", AsyncMock(side_effect=deliver))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        for task in self.work:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.work, return_exceptions=True)
        await self.host.close()
        self.directory.cleanup()

    def journal(self, session_id):
        return SqliteJournal(self.store.require(session_id))

    async def test_existing_group_keeps_its_sidebar_entry_and_original_invitations_on_recovery(self):
        groups = self.host.agent_groups
        invitation = {"fact_type": "bot.group_created", "data": {"group": "旧组", "members": ["Ada", "Lin"]},
                          "source": "coding_bot", "requests_decision": False}
        await groups.store.create("old-group", initial_fact={**invitation, "delivery_id": "created"})
        for name in invitation["data"]["members"]:
            await AgentRuntime(self.journal(name), None, {}).receive_domain_fact(
                name, **invitation, delivery_id="joined:old-group")
        await groups.recover()
        self.assertTrue((await groups.view("old-group"))["favorite"])
        self.assertEqual(len(await self.facts("Ada", "bot.group_created")), 1)

    async def test_bot_creation_replay_keeps_the_same_group_members_and_favorite(self):
        args = {"name": "对照实验", "colleagues": ["Lin"], "command_id": "start", "favorite": False}
        groups = self.host.agent_groups
        result = await self.host._route("create_group", "Ada", args)
        group, = await groups.list()
        self.assertEqual(result["data"]["group_path"], f"/groups/{group.group_id}")
        self.assertEqual(group.members, ["Ada", "Lin"])
        self.assertFalse(group.favorite)
        await groups.set_favorite(group.group_id, True)
        self.host.agent_groups = AgentGroups(self.host)
        self.assertEqual(await self.host._route("create_group", "Ada", args), result)
        restored, = await self.host.agent_groups.list()
        self.assertTrue(restored.favorite)
        self.assertEqual(restored.last_activity, group.last_activity)
        self.assertEqual(len(await self.facts("Lin", "bot.group_created")), 1)
        for updates, code in [({"command_id": "another"}, "GROUP_NAME_TAKEN"),
                              ({"name": "另一组", "colleagues": ["Nobody"], "command_id": "bad"}, "RECIPIENT_NOT_FOUND"),
                              ({"colleagues": ["Ada"]}, "INVALID_ARGUMENT")]:
            rejected = await self.host._route("create_group", "Ada", {**args, **updates})
            self.assertEqual(rejected["code"], code)

        await self.host.delete_agent("Lin")
        replacement = await self.host.create_agent(name="Lin")
        retried = await self.host._route("create_group", "Ada", args)
        self.assertEqual(retried["data"]["group_path"], result["data"]["group_path"])
        self.assertEqual(retried["data"]["members"], ["Ada"])
        self.assertEqual(await self.facts(replacement.session_id, GROUP_CREATED), [])

    async def test_opening_one_group_reads_its_journal_once_without_reading_other_groups(self):
        groups = [await self.group(name=f"开发组-{index}") for index in range(3)]
        selected = groups[1]
        with patch.object(SqliteJournal, "snapshot", autospec=True,
                          side_effect=SqliteJournal.snapshot) as read:
            view = await self.host.agent_groups.view(selected.group_id)
        self.assertEqual(view["name"], selected.name)
        self.assertEqual(view["members"], list(MEMBERS))
        self.assertEqual([call.args[1] for call in read.call_args_list], [selected.group_id])

    async def test_dissolve_preserves_history_and_does_not_resume_the_pending_calls(self):
        group = await self.host.agent_groups.create(name="开发群", members=["Ada", "Lin"])
        called, release = self.pause_delivery("Ada")
        await self.host.agent_groups.post(group.group_id, "请讨论", [])
        await asyncio.wait_for(called.wait(), 2)
        await self.host.agent_groups.dissolve(group.group_id)
        await self.host.agent_groups.dissolve(group.group_id)
        release.set()
        await self.settled(group)
        recovered = self.host.agent_groups = AgentGroups(self.host)
        await recovered.recover()
        self.assertEqual(await recovered.list(), ())
        view = await recovered.view(group.group_id)
        self.assertTrue(view["dissolved"])
        self.assertEqual(view["calling"], [])
        self.assertEqual([message["text"] for message in view["messages"]], ["请讨论"])
        self.assertEqual(len(await self.facts("Lin", GROUP_ATTENTION)), 0)
        with self.assertRaises(GroupDissolvedError):
            await recovered.post(group.group_id, "还在吗", [])

    async def test_deleted_member_is_not_called_and_surviving_member_still_participates(self):
        group = await self.host.agent_groups.create(name="开发群", members=["Ada", "Lin"])
        await self.host.delete_agent("Ada")
        self.assertEqual((await self.host.agent_groups.view(group.group_id))["members"], ["Lin"])
        await self.host.agent_groups.post(group.group_id, "请继续", [])
        await self.settled(group)
        self.assertEqual(len(await self.facts("Ada", GROUP_ATTENTION)), 0)
        self.assertEqual(len(await self.facts("Lin", GROUP_ATTENTION)), 1)

    async def test_reused_name_does_not_join_old_groups_or_take_credit_for_old_speech(self):
        # A pre-upgrade group and its copies have names only, including its pending turn keys.
        groups = self.host.agent_groups
        legacy = GroupCreated(group="原群", members=["Ada", "Lin"])
        await groups.store.create("legacy", initial_fact=fact_arguments(legacy, delivery_id="created"))
        original = GroupMessage(message_id="old", group="原群", sender=Speaker(kind="agent", name="Ada"),
                                mentioned_agents=[], reply_to=None, origin="origin", text="旧发言")
        await AgentRuntime(groups.store.journal("legacy"), None, {}).receive_domain_fact(
            "legacy", **fact_arguments(original, delivery_id="old"))
        await groups.recover()
        await self.host.rename_agent("Ada", "旧名")
        await self.host.delete_agent("Ada")
        new = await self.host.create_agent(name="Ada")
        await self.host.rename_agent(new.session_id, "旧名")
        later = await self.group(("旧名", "Lin"), name="新群")
        self.host.agent_groups = groups = AgentGroups(self.host)
        await groups.recover()
        old = await groups.view("legacy")
        self.assertEqual(old["member_sessions"], {"Lin": "Lin"})
        self.assertEqual(old["messages"][0]["sender_session_id"], "Ada")
        self.assertEqual((await groups.view(later.group_id))["member_sessions"]["旧名"], new.session_id)
        result = await groups.send(new.session_id, {"group": "原群"}, "origin", AsyncMock())
        self.assertEqual(result["code"], "NOT_A_MEMBER")
        await groups.post("legacy", "旧群继续", [])
        await self.settled(await groups.get("legacy"))
        self.assertEqual(await self.facts(new.session_id, GROUP_MESSAGE), [])
        shown = identity_for_model(await self.journal("Lin").snapshot("Lin"))
        self.assertEqual(shown["groups"], [{"group": "原群", "members": ["Lin"]},
                                           {"group": "新群", "members": ["旧名", "Lin"],
                                            "group_path": f"/groups/{later.group_id}"}])

    async def facts(self, session_id, fact_type):
        return [event.payload for event in await self.journal(session_id).snapshot(session_id)
                if isinstance(event.payload, DomainFactCommitted) and event.payload.fact_type == fact_type]

    async def speak(self, name, *speeches):
        """A member's scripted output enters the real group boundary."""
        results = []
        for speech in speeches:
            if speech.get("reply_to") is ANSWER:
                speech = {**speech, "reply_to": self.replying[name]}
            self.next_speech += 1
            results.append(await self.host.agent_groups.send(name, {
                "message_id": f"speech-{self.next_speech}",
                "mention": [], "reply_to": None, **speech}, self.replying[name], AsyncMock(return_value=None)))
        return results

    async def attend(self, session_id, message_id):
        async with self.member_locks.setdefault(session_id, asyncio.Lock()):
            self.replying[session_id] = message_id
            return await self.model(session_id)

    async def turn(self, session_id):
        speeches = self.speeches.get(session_id, list)()
        return await self.speak(session_id, *speeches) if speeches else []

    def pause_delivery(self, name):
        """Pause one transport acknowledgement, without pausing its member's work."""
        entered, release = asyncio.Event(), asyncio.Event()
        deliver = self.host.request.side_effect

        async def paused(operation, session_id, arguments):
            result = await deliver(operation, session_id, arguments)
            if arguments["fact_type"] == GROUP_ATTENTION and session_id == name:
                entered.set()
                await release.wait()
            return result

        self.host.request.side_effect = paused
        self.addCleanup(release.set)
        return entered, release

    async def group(self, members=MEMBERS, name="开发组"):
        return await self.host.agent_groups.create(name=name,
                                                   members=list(members))

    async def settled(self, group):
        # A speech finishing after its call ended can start the drive again.
        while True:
            while self.host.agent_groups._drives[group.group_id].running:
                await asyncio.sleep(0.01)
            count = len(self.work)
            await asyncio.gather(*self.work)
            if not self.host.agent_groups._drives[group.group_id].running and len(self.work) == count:
                return

    async def test_creation_checks_members_and_tells_only_them(self):
        notified = AsyncMock()
        self.host.group_changed_sink = notified
        group = await self.group(("Ada", "Lin"))
        await asyncio.gather(*self.host.watchers)
        notified.assert_awaited_once_with(group.group_id)
        for name, count in (("Ada", 1), ("Lin", 1), ("Third", 0)):
            created = await self.facts(name, GROUP_CREATED)
            self.assertEqual(len(created), count)
            self.assertFalse(any(fact.requests_decision for fact in created))
        self.assertEqual(parse_agent_fact((await self.facts("Ada", GROUP_CREATED))[0]).members, ["Ada", "Lin"])
        with self.assertRaises(GroupNameTaken):
            await self.group(("Ada", "Third"))
        for members, error in ((("Ada", "Nobody"), AgentNotFound),
                               (("Ada",), ValidationError), (("Ada", "Ada"), ValidationError)):
            with self.assertRaises(error):
                await self.group(members, name=f"组-{members}")
        self.assertEqual([item.group_id for item in await self.host.agent_groups.list()], [group.group_id])

    async def test_rename_preserves_queued_group_turn_and_current_mentions_after_restart(self):
        group = await self.group(("Ada", "Lin"))
        entered, release = self.pause_delivery("Ada")
        await self.host.agent_groups.post(group.group_id, "大家看看", [])
        await entered.wait()
        await self.host.rename_agent("Lin", "小林")
        self.assertEqual((await self.host.agent_groups.view(group.group_id))["members"], ["Ada", "小林"])
        release.set()
        await self.settled(group)
        self.assertEqual(self.calls, ["Ada", "Lin"])
        self.host.agent_groups = AgentGroups(self.host)
        await self.host.agent_groups.recover()
        await self.settled(group)
        self.assertEqual(self.calls, ["Ada", "Lin"])
        await self.host.agent_groups.post(group.group_id, "请小林回复", ["小林"])
        await self.settled(group)
        self.assertEqual(self.calls, ["Ada", "Lin", "Lin"])

    async def test_restart_completes_partial_delivery_and_preserves_human_request_identity(self):
        group = await self.group()
        deliver = self.host.request.side_effect

        async def lost(operation, session_id, arguments):
            if session_id == "Lin" and arguments["fact_type"] == GROUP_MESSAGE:
                raise EOFError("recipient unavailable")
            return await deliver(operation, session_id, arguments)

        self.host.request.side_effect = lost
        with self.assertRaises(EOFError):
            await self.host.agent_groups.post(group.group_id, "大家看看", [], delivery_id="original")
        await self.settled(group)
        self.host.request.side_effect = deliver
        self.host.agent_groups = AgentGroups(self.host)
        await self.host.agent_groups.recover()
        await self.settled(group)
        self.assertEqual(self.calls, list(MEMBERS))
        await self.host.agent_groups.post(group.group_id, "大家看看", [], delivery_id="original")
        await self.settled(group)
        self.assertEqual(self.calls, list(MEMBERS))
        self.assertEqual(len(await self.host.agent_groups.messages(group.group_id)), 1)
        for name in MEMBERS:
            self.assertEqual(len(await self.facts(name, GROUP_MESSAGE)), 1)
            self.assertEqual(len(await self.facts(name, GROUP_ATTENTION)), 1)
        with self.assertRaisesRegex(ValueError, "conflicts"):
            await self.host.agent_groups.post(group.group_id, "改过的正文", [], delivery_id="original")

    async def test_restart_preserves_waiting_batch_without_recalling_completed_members(self):
        group = await self.group()
        original = self.host.agent_groups
        call = original._call

        async def die_before_lin(drive, name, request):
            if name == "Lin":
                raise EOFError("Host exited")
            await call(drive, name, request)

        with patch.object(original, "_call", side_effect=die_before_lin):
            await original.post(group.group_id, "大家看看", [])
            await self.settled(group)
        self.assertEqual(self.calls, ["Ada"])
        self.host.agent_groups = AgentGroups(self.host)
        await self.host.agent_groups.recover()
        await self.settled(group)
        self.assertEqual(self.calls, list(MEMBERS))
        self.host.agent_groups = AgentGroups(self.host)
        await self.host.agent_groups.recover()
        await self.settled(group)
        self.assertEqual(self.calls, list(MEMBERS))

    async def test_human_mentions_choose_who_is_called_and_in_what_order(self):
        group = await self.group()
        await self.host.agent_groups.post(group.group_id, "请两位看看", ["Third", "Ada"])
        await self.settled(group)
        self.assertEqual(self.calls, ["Third", "Ada"])
        for name in MEMBERS:
            self.assertEqual(len(await self.facts(name, GROUP_MESSAGE)), 1)
            self.assertEqual(len(await self.facts(name, GROUP_ATTENTION)), name != "Lin")
        self.calls.clear()
        await self.host.agent_groups.post(group.group_id, "大家好", [])
        await self.settled(group)
        self.assertEqual(self.calls, list(MEMBERS))
        with self.assertRaisesRegex(ValueError, "不在这个群"):
            await self.host.agent_groups.post(group.group_id, "喂", ["Elsewhere"])

    async def test_speeches_open_rounds_until_silence_or_the_round_limit(self):
        group = await self.group()
        self.speeches = {name: (lambda name=name: [{"group": "开发组", "text": f"{name} 收到", "reply_to": ANSWER}]) for name in MEMBERS}
        await self.host.agent_groups.post(group.group_id, "大家各说一句", [])
        await self.settled(group)
        calls = list(self.calls)
        results = [result for work in self.work for result in work.result()]
        delivered = [result for result in results if result["code"] == "DELIVERED"]
        self.assertTrue(any("轮数上限" in result["data"]["notice"] for result in delivered))
        messages = await self.host.agent_groups.messages(group.group_id)
        self.assertEqual(len(messages), 1 + len(delivered))
        depth = {messages[0].message_id: 0}
        for message in messages[1:]:
            depth[message.message_id] = depth[message.reply_to] + 1
        self.assertEqual(max(depth.values()), 3)
        # A speaker never receives its own speech; others receive every one.
        self.assertEqual(len(await self.facts("Ada", GROUP_MESSAGE)),
                         len([message for message in messages if message.sender.name != "Ada"]))
        last = messages[-1]
        original, = (result for result in delivered if result["data"]["message_id"] == last.message_id)
        self.host.agent_groups = AgentGroups(self.host)
        await self.host.agent_groups.recover()
        await self.settled(group)
        repeated = await self.host.agent_groups.send(last.sender.name, {
            "group": last.group, "text": last.text, "mention": last.mentioned_agents,
            "reply_to": last.reply_to, "message_id": last.message_id}, last.origin, AsyncMock())
        self.assertEqual(repeated, original)
        self.assertEqual(self.calls, calls)
        self.calls.clear()
        self.speeches = {}
        await self.host.agent_groups.post(group.group_id, "这次不用回", [])
        await self.settled(group)
        self.assertEqual(self.calls, list(MEMBERS))

    async def test_reply_limit_returns_a_known_result(self):
        group = await self.group(("Ada", "Lin"))
        ada = iter(([{"group": "开发组", "text": "补充", "mention": ["Lin"], "reply_to": ANSWER}],
                    [{"group": "开发组", "text": "再补充", "mention": ["Lin"], "reply_to": ANSWER}]))
        lin = iter(([{"group": "开发组", "text": "收到", "mention": ["Ada"], "reply_to": ANSWER}],))
        self.speeches = {"Ada": lambda: next(ada, []), "Lin": lambda: next(lin, [])}
        with patch("konden.assistant.host.agent_groups.MAX_GROUP_REPLIES", 2):
            await self.host.agent_groups.post(group.group_id, "Ada 先说", ["Ada"])
            await self.settled(group)
        self.assertEqual([[result["code"] for result in work.result()] for work in self.work],
                         [["DELIVERED"], ["DELIVERED"], ["GROUP_LIMIT_REACHED"]])
        self.assertEqual(self.calls, ["Ada", "Lin", "Ada"])
        self.assertEqual(len(await self.host.agent_groups.messages(group.group_id)), 3)

    async def test_a_later_speech_calls_whom_it_names_after_its_discussion_ran_out(self):
        # A tester acknowledges the call, keeps working, then reports to the coordinator.
        group = await self.group()
        lin = iter(([{"group": "开发组", "text": "开工", "reply_to": ANSWER},
                     {"group": "开发组", "text": "报告：通过", "mention": ["Ada"]}],))
        self.speeches = {"Lin": lambda: next(lin, [])}
        with patch("konden.assistant.host.agent_groups.MAX_GROUP_ROUNDS", 1):
            await self.host.agent_groups.post(group.group_id, "Lin 去跑测试", ["Lin"])
            await self.settled(group)
        acknowledged, reported = self.work[0].result()
        self.assertIn("轮数上限", acknowledged["data"]["notice"])
        self.assertIn("分别处理", reported["data"]["notice"])
        self.assertEqual(self.calls, ["Lin", "Ada"])

    async def say(self, name, text, *, origin, reply_to=None, mention=()):
        """A speech straight from a member's own work, bypassing how its source is derived."""
        async def admit(_group):
            return None
        return await self.host.agent_groups.send(name, {
            "group": "开发组", "text": text, "mention": list(mention), "reply_to": reply_to,
            "message_id": f"{name}-{text}"}, origin, admit)

    async def running(self, name):
        """The member decides on what it has pending and starts a command that runs until released."""
        finished = asyncio.Event()

        async def run(_context, _arguments):
            await finished.wait()
            return {"ok": True}

        runtime = AgentRuntime(self.journal(name), ScriptedDecisionMaker(
            (lambda _: ModelDecision(command_requests=(InvokeTool("run_command"),)),)),
            {"run_command": ToolBinding(run)})
        self.assertIsNotNone((await runtime.advance(name)).step)
        await runtime.dispatcher.start_pending(name)

        async def finish():
            finished.set()
            while runtime.dispatcher.active_count:
                await asyncio.sleep(0)

        self.addAsyncCleanup(finish)
        return finish

    async def test_a_busy_member_blocks_no_one_and_its_unquoting_report_calls_whom_it_names(self):
        group = await self.group()
        task = await self.host.agent_groups.post(group.group_id, "Lin 去跑 #A", ["Lin"])
        await self.settled(group)
        # Lin takes up #A and is still running it when Third's own question calls Lin and then Ada.
        await self.running("Lin")
        self.calls.clear()
        await self.say("Third", "谁有空", origin="routine", mention=["Lin", "Ada"])
        await self.settled(group)
        self.assertEqual(self.calls, ["Lin", "Ada"])
        self.assertEqual(len(await self.facts("Lin", GROUP_ATTENTION)), 2)
        # Lin finishes #A and reports without quoting Third's call: a speech of its own.
        report = await self.say("Lin", "#A 报告", origin=task.message_id, mention=["Third"])
        await self.settled(group)
        self.assertIn("分别处理", report["data"]["notice"])
        self.assertEqual(self.calls, ["Lin", "Ada", "Third"])

    async def test_a_member_working_without_acknowledging_blocks_neither_peers_nor_later_calls(self):
        group = await self.group()
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow(session_id):
            if session_id == "Ada":
                entered.set()
                await release.wait()
            return []

        self.model.side_effect = slow
        async def quiescent(session_id):
            if session_id == "Ada":
                await release.wait()

        patcher = patch.object(self.host, "wait_quiescent", AsyncMock(side_effect=quiescent))
        patcher.start()
        self.addCleanup(patcher.stop)
        await self.host.agent_groups.post(group.group_id, "大家验收这一版", [])
        await asyncio.wait_for(entered.wait(), 2)
        async with asyncio.timeout(2):
            while self.calls != list(MEMBERS):
                await asyncio.sleep(.01)
        await self.say("Third", "下一版也到了", origin="next-delivery", mention=["Ada", "Lin"])
        async with asyncio.timeout(2):
            while self.calls != [*MEMBERS, "Ada", "Lin"]:
                await asyncio.sleep(.01)
        self.assertFalse(release.is_set())
        self.assertEqual(len(await self.facts("Ada", GROUP_ATTENTION)), 2)
        self.assertEqual(len(await self.facts("Lin", GROUP_ATTENTION)), 2)
        release.set()
        await self.settled(group)

    async def test_a_persons_new_message_replaces_the_discussion_in_progress(self):
        group = await self.group()
        entered, release = self.pause_delivery("Ada")
        old = await self.host.agent_groups.post(group.group_id, "大家看看", [])
        await entered.wait()
        await self.host.agent_groups.post(group.group_id, "先别管了，Third 看这个", ["Third"])
        release.set()
        await self.settled(group)
        # Lin was never called for the replaced message; the new one calls only Third.
        self.assertEqual(self.calls, ["Ada", "Third"])
        lin_called_for = [parse_agent_fact(fact).message_id for fact in await self.facts("Lin", GROUP_ATTENTION)]
        self.assertNotIn(old.message_id, lin_called_for)

    async def test_a_speech_answers_a_call_only_by_quoting_it_and_only_once(self):
        group = await self.group()
        with patch("konden.assistant.host.agent_groups.MAX_GROUP_ROUNDS", 1):
            asked = await self.host.agent_groups.post(group.group_id, "Lin 看看", ["Lin"])
            await self.settled(group)
            other = await self.say("Third", "顺便一提", origin="routine", mention=["Ada"])
            await self.settled(group)
            self.calls.clear()
            # Quoting a message Lin was not called to answer is a plain quote.
            quoted = await self.say("Lin", "引用", origin=asked.message_id, reply_to=other["data"]["message_id"],
                                    mention=["Ada"])
            answered = await self.say("Lin", "回应", origin=asked.message_id, reply_to=asked.message_id,
                                      mention=["Ada"])
            again = await self.say("Lin", "再回应", origin=asked.message_id, reply_to=asked.message_id,
                                   mention=["Third"])
            await self.settled(group)
        self.assertIn("分别处理", quoted["data"]["notice"])
        self.assertIn("轮数上限", answered["data"]["notice"])
        self.assertIn("分别处理", again["data"]["notice"])
        self.assertEqual(self.calls, ["Ada", "Third"])

    async def test_another_speech_joins_the_queue_without_dropping_it(self):
        group = await self.group()
        entered, release = self.pause_delivery("Ada")
        await self.host.agent_groups.post(group.group_id, "大家看看", [])
        await entered.wait()
        await self.say("Third", "顺便说一句", origin="routine", mention=["Ada"])
        release.set()
        await self.settled(group)
        self.assertEqual(self.calls, ["Ada", "Lin", "Third", "Ada"])

    async def test_observers_hear_when_the_drive_ends(self):
        group = await self.group(("Ada", "Lin"))
        seen = []

        async def changed(group_id):
            view = await self.host.agent_groups.view(group_id)
            seen.append((view["calling"], len(view["messages"])))

        self.host.group_changed_sink = changed
        await self.host.agent_groups.post(group.group_id, "大家好", [])
        await self.settled(group)
        await asyncio.gather(*self.host.watchers)
        # The last notice comes after the drive ended, so a page reading it is never left "calling".
        self.assertEqual(seen[-1], ([], 1))

    async def test_agent_speech_is_idempotent_and_checks_its_addressing(self):
        group = await self.group(("Ada", "Lin"))
        await self.host.agent_groups.post(group.group_id, "Ada 说说", ["Ada"])
        await self.settled(group)
        commands = {}
        for name in ("Ada", "Third"):
            runtime = AgentRuntime(self.journal(name), ScriptedDecisionMaker((lambda _: ModelDecision(
                command_requests=(InvokeTool(SEND_GROUP_MESSAGE, (("group", "开发组"), ("text", "好"))),)),)),
                {SEND_GROUP_MESSAGE: ToolBinding(AsyncMock())})
            if name == "Third":
                await runtime.receive_user_message(name, "去群里说一声", delivery_id="human")
            commands[name] = (await runtime.advance(name)).step.commands[0].command_id
        def send(name="Ada", **extra):
            return self.host._route(SEND_GROUP_MESSAGE, name, {
                    "command_id": commands[name], "group": "开发组", "text": "好", "mention": [], "reply_to": None, **extra})
        for extra, code in (({"group": "测试组"}, "GROUP_NOT_FOUND"), ({"mention": ["Ada"]}, "INVALID_MENTION"),
                            ({"mention": ["Third"]}, "INVALID_MENTION"), ({"reply_to": "missing"}, "INVALID_REPLY")):
            self.assertEqual((await send(**extra))["code"], code)
        self.assertEqual((await send("Third"))["code"], "NOT_A_MEMBER")
        first, again = await send(), await send()
        self.assertEqual(first, again)
        await self.settled(group)
        self.assertEqual(len(await self.host.agent_groups.messages(group.group_id)), 2)
        self.assertEqual(len(await self.facts("Lin", GROUP_MESSAGE)), 2)
        with self.assertRaisesRegex(ValueError, "conflicts"):
            await send(text="改了")

    async def test_failed_group_delivery_still_consumes_origin_budget(self):
        group = await self.group(("Ada", "Lin"))
        deliver = self.host.request.side_effect
        for lost_ack in (False, True):
            with self.subTest(lost_ack=lost_ack):
                runtime = AgentRuntime(self.journal("Ada"), ScriptedDecisionMaker((lambda _: ModelDecision(
                    command_requests=tuple(InvokeTool(SEND_GROUP_MESSAGE, (
                        ("group", "开发组"), ("text", str(index)),
                    )) for index in range(3)),
                ),)), {SEND_GROUP_MESSAGE: ToolBinding(AsyncMock())})
                await runtime.receive_user_message("Ada", "发言", delivery_id=f"budget-{lost_ack}")
                commands = (await runtime.advance("Ada")).step.commands
                failed = False

                async def fail_once(operation, session_id, arguments):
                    nonlocal failed
                    if not failed and session_id == "Lin" and arguments["fact_type"] == GROUP_MESSAGE:
                        failed = True
                        if lost_ack:
                            await deliver(operation, session_id, arguments)
                        raise EOFError("delivery acknowledgement lost")
                    return await deliver(operation, session_id, arguments)

                async def send(index):
                    return await self.host._route(SEND_GROUP_MESSAGE, "Ada", {
                        "command_id": commands[index].command_id, "group": "开发组",
                        "text": str(index), "mention": [], "reply_to": None,
                    })

                with patch("konden.assistant.host.agent_messages.MAX_MESSAGES_PER_ORIGIN", 2), \
                        patch.object(self.host, "request", AsyncMock(side_effect=fail_once)):
                    with self.assertRaisesRegex(EOFError, "acknowledgement lost"):
                        await send(0)
                    self.assertEqual((await send(1))["code"], "DELIVERED")
                    self.assertEqual((await send(2))["code"], "ORIGIN_LIMIT_REACHED")
                    replay = await send(0)
                    self.assertEqual(replay["code"], "DELIVERED")
                    message = next(message for message in await self.host.agent_groups.messages(group.group_id)
                                   if message.message_id == replay["data"]["message_id"])
                    self.assertEqual(await self.host.agent_messages.origins.count(message.origin), 2)
                    self.host.agent_messages.origins.invalidate()
                    self.assertEqual(await self.host.agent_messages.origins.count(message.origin), 2)
                await self.settled(group)
        # A failed delivery and its replay have only one durable message per identity.
        self.assertEqual(len(await self.host.agent_groups.messages(group.group_id)), 4)
        self.assertEqual(len(await self.facts("Lin", GROUP_MESSAGE)), 4)

    async def test_group_receipt_replays_after_speaker_and_mentioned_member_rename(self):
        group = await self.group(("Ada", "Lin"))
        first = await self.say("Ada", "请核对", origin="human", mention=["Lin"])
        await self.settled(group)
        await self.host.rename_agent("Lin", "小林")
        await self.host.rename_agent("Ada", "艾达")
        again = await self.say("Ada", "请核对", origin="human", mention=["Lin"])
        self.assertEqual(first, again)
        self.assertEqual(len(await self.host.agent_groups.messages(group.group_id)), 1)
        self.assertEqual((await self.say("Ada", "新发言", origin="human", mention=["Lin"]))["code"],
                         "INVALID_MENTION")

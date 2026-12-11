import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from konden.assistant.subtasks import (
    FINISH_REQUESTED,
    RETURN_FACT,
    TASK_FACT,
    persist_return,
    project_finish,
    record_interrupted_return,
    return_data,
)
from konden.runtime import (
    AgentRuntime,
    CommandPhase,
    DomainFactCommitted,
    InvokeTool,
    ModelDecision,
    SqliteJournal,
    StateProjector,
    ToolBinding,
)
from tests.assistant.test_runner import ScriptedDecisionMaker
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.projection import project_chat_messages

PARENT = "parent"
COMMAND = "command-1"
CHILD = f"{PARENT}/sub-{COMMAND}"


class SubtaskRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_pending_finish_keeps_its_stopped_operation_unknown_for_host_recovery(self):
        journal = await self.interrupted_journal()
        runtime = AgentRuntime(journal, None, {})
        await runtime.receive_domain_fact(CHILD, FINISH_REQUESTED, {"command_id": "finish"}, source="subtask", delivery_id="finish")
        for kind in ("worktree", "finish_blocked", "finish_pause_requested"):
            await runtime.receive_domain_fact(CHILD, f"subtask.{kind}", {"command_id": "finish", "legacy": kind},
                source="subtask", delivery_id=kind, requests_decision=False)
        before = await journal.snapshot(CHILD)
        self.assertEqual(project_finish(before)["command_id"], "finish")
        shown = json.dumps(project_chat_messages(before, StateProjector().project_visible(CHILD, before)))
        self.assertNotIn("legacy", shown)
        await record_interrupted_return(journal, CHILD)
        self.assertEqual(await journal.snapshot(CHILD), before)
        self.assertEqual(StateProjector().project(CHILD, before).state.commands[0].phase, CommandPhase.UNKNOWN)

    async def interrupted_journal(self, *, child=True, orphaned=True):
        async def read(context, arguments):
            await asyncio.Event().wait()

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        journal = SqliteJournal(Path(directory.name) / "journal.sqlite")
        await journal.create_session(CHILD)
        runtime = AgentRuntime(
            journal,
            ScriptedDecisionMaker((lambda _: ModelDecision(
                command_requests=(InvokeTool("read_file"),),
            ),)),
            {"read_file": ToolBinding(read)},
        )
        if child:
            await runtime.receive_domain_fact(
                CHILD, TASK_FACT,
                {
                    "task": "read",
                    "parent_session_id": PARENT,
                    "delegate_command_id": COMMAND,
                    "cwd": None,
                    "handoff": "只读核对", "parent_upto": 0,
                },
                source="subtask",
                delivery_id=f"{COMMAND}:task",
                requests_decision=True,
            )
        else:
            await runtime.receive_user_message(CHILD, "read", delivery_id="task")
        await runtime.advance(CHILD)
        await runtime.dispatcher.close()
        if orphaned:
            await journal.prepare_recovery(CHILD)
        return journal

    async def test_recovery_does_not_reclaim_a_command_started_by_the_current_worker(self):
        journal = await self.interrupted_journal(orphaned=False)
        before = await journal.snapshot(CHILD)
        await record_interrupted_return(journal, CHILD)
        self.assertEqual(await journal.snapshot(CHILD), before)

    async def test_recovery_appends_one_return_without_changing_execution_history(self):
        journal = await self.interrupted_journal()
        before = await journal.snapshot(CHILD)
        await record_interrupted_return(journal, CHILD)
        after = await journal.snapshot(CHILD)
        self.assertEqual(after[:-1], before)
        self.assertIsInstance(after[-1].payload, DomainFactCommitted)
        self.assertEqual(after[-1].payload.fact_type, RETURN_FACT)
        self.assertIn("执行中断", after[-1].payload.data["failure"])
        state = StateProjector().project(CHILD, after).state
        self.assertEqual(state.commands[0].phase, CommandPhase.UNKNOWN)
        await record_interrupted_return(journal, CHILD)
        self.assertEqual(await journal.snapshot(CHILD), after)

    async def test_existing_return_wins_over_unknown_attempt(self):
        journal = await self.interrupted_journal()
        await persist_return(journal, CHILD, return_data(
            CHILD, failure=None, reason="验收完成",
        ))
        before = await journal.snapshot(CHILD)
        await record_interrupted_return(journal, CHILD)
        self.assertEqual(await journal.snapshot(CHILD), before)

    async def test_top_level_unknown_attempt_is_not_reclaimed(self):
        journal = await self.interrupted_journal(child=False)
        before = await journal.snapshot(CHILD)
        await record_interrupted_return(journal, CHILD)
        self.assertEqual(await journal.snapshot(CHILD), before)

    async def test_fresh_child_is_not_reclaimed(self):
        journal = MemoryJournal()
        runtime = AgentRuntime(journal, None, {})
        await runtime.receive_domain_fact(
            CHILD,
            TASK_FACT,
            {
                "task": "read",
                "parent_session_id": PARENT,
                "delegate_command_id": COMMAND,
                "cwd": None,
                "handoff": "只读核对", "parent_upto": 0,
            },
            source="subtask",
            delivery_id=f"{COMMAND}:task",
            requests_decision=True,
        )
        before = await journal.snapshot(CHILD)
        await record_interrupted_return(journal, CHILD)
        self.assertEqual(await journal.snapshot(CHILD), before)

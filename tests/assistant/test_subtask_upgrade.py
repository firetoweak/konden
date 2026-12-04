"""Historical creation and delivery must survive a tool rename without a second child."""

import asyncio

import pytest

from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.subtask_upgrade import upgrade_subtask_journals
from konden.assistant.subtasks import (
    SubtaskTools,
    child_session_id,
    project_delegate_intents,
    project_task,
    task_fact_arguments,
)
from konden.runtime import (
    AgentRuntime,
    InvokeTool,
    ModelDecision,
    SqliteJournal,
    ToolBinding,
)
from tests.assistant.test_runner import ScriptedDecisionMaker
from tests.session_scheduler import settle_session


@pytest.mark.parametrize("explicit_handoff", [False, True])
def test_upgrade_preserves_identity_evidence_and_retry(tmp_path, explicit_handoff):
    async def scenario():
        store = SessionStore(tmp_path)
        await store.create("parent")
        text = "用户原话包含 delegate 和 subagent.task"
        args = {"task": text}
        if explicit_handoff:
            args["handoff"] = "交接中保留 reclaim 原文"

        async def created(context, _args):
            child = child_session_id("parent", context.command_id)
            return {"ok": True, "code": "DELEGATED", "data": {"child_session_id": child}}

        parent = AgentRuntime(store.journal("parent"), ScriptedDecisionMaker((
            lambda _: ModelDecision(command_requests=(InvokeTool("delegate", tuple(args.items())),)),
        )), {"delegate": ToolBinding(created, decision_on_outcome=False)})
        await parent.receive_user_message("parent", text, delivery_id="original-input")
        settled = await settle_session(parent, "parent")
        step = settled.state.steps[0]
        command_id = step.commands[0].command.command_id
        child = child_session_id("parent", command_id)
        data = {"parent_session_id": "parent", "delegate_command_id": command_id, "cwd": None, "task": text}
        if explicit_handoff:
            data.update(handoff=args["handoff"], parent_upto=step.sequence)
        await store.create(child, initial_fact={
            "fact_type": "subagent.task", "source": "subagent", "delivery_id": f"{command_id}:task",
            "data": data, "requests_decision": True,
        })
        await parent.dispatcher.close()
        upgrade_subtask_journals(store)
        upgrade_subtask_journals(store)
        reopened = SessionStore(tmp_path)
        original = SqliteJournal(reopened.require(child).with_name("journal.before-subtasks.sqlite"))
        original_task, = await original.snapshot(child)
        assert original_task.payload.fact_type == "subagent.task"
        assert dict(original_task.payload.data) == data
        history = await reopened.journal("parent").snapshot("parent")
        intent, = project_delegate_intents(history)
        assert history[0].payload.content == text
        assert (intent.command_id, intent.child_session_id, intent.parent_upto) == (command_id, child, step.sequence)
        assert intent.handoff == args.get("handoff", text)
        assert {schema["function"]["name"] for schema in SubtaskTools().schemas("parent", history)} == {
            "start_subtask", "instruct_subtask", "list_subtasks", "stop_subtask",
        }
        restored = AgentRuntime(reopened.journal(child), None, {})
        await restored.receive_domain_fact(child, **task_fact_arguments(intent))
        facts = await restored.snapshot(child)
        assert len(facts) == 1
        assert project_task(facts).handoff == intent.handoff
    asyncio.run(scenario())

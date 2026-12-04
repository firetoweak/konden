"""A child can recover evidence before delegation, never later parent evidence."""
import asyncio
import json

from konden.assistant.compact.core import CompactContext
from konden.assistant.context.projection import ModelContextProjector
from konden.assistant.subtasks import (
    project_delegate_intents,
    project_task,
    task_fact_arguments,
)
from konden.runtime import AgentRuntime, InvokeTool, ModelDecision, ToolBinding
from tests.assistant.test_runner import ScriptedDecisionMaker
from tests.fixtures.artifacts import MemoryArtifactGateway
from tests.fixtures.memory_journal import MemoryJournal


def test_handoff_recovery_keeps_cutoff_and_limits_parent_references():
    async def scenario():
        gateway = MemoryArtifactGateway()
        projector = ModelContextProjector(gateway=gateway)
        journal = MemoryJournal()
        earlier = gateway.for_session("parent").save("verified before delegation")
        later = gateway.for_session("parent").save("private future evidence")
        handoff = "用户只授权读取。已核对材料，修改尚未开始。" * 900
        async def evidence(_context, arguments):
            return {"ok": True, "code": "EVIDENCE", "data": {"reference": arguments["reference"]}}
        async def start_subtask(_context, _arguments):
            return "created"
        runtime = AgentRuntime(journal, ScriptedDecisionMaker((
            lambda _: ModelDecision(command_requests=(InvokeTool("evidence", (("reference", earlier.artifact_id),)),)),
            lambda _: ModelDecision(command_requests=(InvokeTool("start_subtask", (("task", "核对"), ("handoff", handoff))),)),
            lambda _: ModelDecision(command_requests=(InvokeTool("evidence", (("reference", later.artifact_id),)),)),
        )), {"evidence": ToolBinding(evidence, decision_on_outcome=False), "start_subtask": ToolBinding(start_subtask, decision_on_outcome=False)})
        await runtime.create_session("parent")
        await runtime.receive_user_message("parent", "before delegation", delivery_id="first")
        await runtime.advance("parent")
        await runtime.dispatcher.start_pending("parent")
        while runtime.dispatcher.active_count:
            await asyncio.sleep(0)
        await runtime.receive_user_message("parent", "请分出任务", delivery_id="start_subtask")
        await runtime.advance("parent")
        original, = project_delegate_intents(await runtime.snapshot("parent"))
        await runtime.dispatcher.start_pending("parent")
        while runtime.dispatcher.active_count:
            await asyncio.sleep(0)
        await runtime.receive_user_message("parent", "future parent message", delivery_id="future")
        # The later evidence is real but outside the handoff's history boundary.
        await runtime.advance("parent")
        await runtime.dispatcher.start_pending("parent")
        while runtime.dispatcher.active_count:
            await asyncio.sleep(0)
        restored, = project_delegate_intents(await runtime.snapshot("parent"))
        assert restored == original and restored.handoff == handoff
        child = original.child_session_id
        await runtime.create_session(child)
        await runtime.receive_domain_fact(child, **task_fact_arguments(restored))
        task = project_task(await runtime.snapshot(child))
        inherited = tuple(e for e in await runtime.snapshot("parent") if e.sequence <= task.parent_upto)
        context = CompactContext(child, await runtime.snapshot(child), projector, None, inherited=("parent", inherited))
        context.runtime = runtime
        found = await context.find_history(None, {"conversation": "main"})
        assert "before delegation" in json.dumps(found)
        assert "future parent message" not in json.dumps(found)
        assert found["data"]["upto"] == original.parent_upto
        assert (await context.find_history(None, {"conversation": "main", "upto": original.parent_upto + 1}))["code"] == "HISTORY_POSITION_OUT_OF_RANGE"
        assert (await context.read_content(None, {"reference": earlier.artifact_id}))["ok"]
        assert (await context.read_content(None, {"reference": later.artifact_id}))["code"] == "CONTENT_NOT_FOUND"
        record = found["data"]["records"][0]
        assert (await context.read_content(None, {"reference": record["reference"]}))["ok"]
        await runtime.dispatcher.close()
    asyncio.run(scenario())

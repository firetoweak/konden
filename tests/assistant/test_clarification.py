import asyncio
from datetime import datetime, timedelta

import pytest

from konden.assistant.clarification import (
    ASK_USER,
    QUESTION_SENT,
    TimedQuestion,
    clarification_binding,
    questions_by_id,
    recover_clarification_attempts,
)
from konden.automation.once import OneShotSchedules
from konden.runtime import (
    AgentRuntime,
    CommandOutcomeReceived,
    InvokeTool,
    ModelDecision,
    SqliteJournal,
)
from tests.assistant.test_runner import ScriptedDecisionMaker
from tests.session_scheduler import SettlingScheduler


def test_recovery_after_timer_registration_keeps_original_deadline_and_one_receipt(tmp_path):
    asyncio.run(recover_registered_timer(tmp_path))


async def recover_registered_timer(root):
    sid = "report"
    journal = SqliteJournal(root / "journal.sqlite")
    clock = OneShotSchedules(root / "clock.sqlite")
    args = {"question": "图表放哪里？", "deadline": {"after_seconds": 30, "plan": "先放附录"}}
    decision = ModelDecision(command_requests=(InvokeTool(ASK_USER, tuple(args.items())),))
    registrations = []

    async def register(_operation, session_id, request):
        start = datetime.fromisoformat(request["started_at"])
        schedule = clock.register(request["schedule_id"], session_id, request["delay_seconds"], request["purpose"], started_at=start)
        registrations.append((schedule.schedule_id, start, schedule.due_at))
        return {"planned_at": schedule.due_at.isoformat()}

    async def interrupted(*request):
        await register(*request)
        raise RuntimeError("lost receipt")

    runtime = AgentRuntime(journal, ScriptedDecisionMaker((lambda _: decision,)),
                           {ASK_USER: clarification_binding(journal, TimedQuestion, interrupted, None)})
    scheduler = SettlingScheduler(runtime, sid)
    await runtime.create_session(sid)
    await runtime.receive_user_message(sid, "整理周报", delivery_id="start")
    try:
        await scheduler.wake(sid)
        with pytest.raises(RuntimeError, match="lost receipt"):
            await scheduler.join()
    finally:
        await scheduler.close()
    await recover_clarification_attempts(journal, sid, register, None)
    await recover_clarification_attempts(journal, sid, register, None)
    assert len(registrations) == 2 and registrations[0] == registrations[1]
    _, started, due = registrations[0]
    assert due == started + timedelta(seconds=30)
    events = await journal.snapshot(sid)
    (question_id,) = questions_by_id(events)
    (outcome,) = (e.payload for e in events if isinstance(e.payload, CommandOutcomeReceived))
    assert outcome.outcome.value["code"] == "QUESTION_SENT"
    assert question_id == outcome.command_id
    assert sum(getattr(e.payload, "fact_type", None) == QUESTION_SENT for e in events) == 1

"""Project human decisions from their owner's Journal, independently of residency."""
import asyncio
from weakref import WeakValueDictionary

from konden.assistant.clarification import (
    ANSWER_SOURCE,
    DEADLINE_REACHED,
    SCHEDULE_PREFIX,
    ClarificationView,
    questions_by_id,
)
from konden.assistant.control import ControlDecisionConflict, project_control
from konden.assistant.host.activity import activity, activity_facts
from konden.assistant.inputs import InputConflict
from konden.assistant.rest import stopped_commands
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.runtime import DomainFactCommitted, UserMessageReceived


def pending(events):
    stopped = stopped_commands(events)
    owner = events[0].session_id
    controls = []
    for state in project_control(events).states:
        request = state.request
        if state.phase == "proposed":
            item = {"owner": owner, "request": request.id, "summary": request.summary, "risk": request.risk}
            if request.credential_transport:
                item["credential_transport"] = request.credential_transport
            controls.append(item)
    if owner != MAIN_SESSION_ID:
        return controls, []
    answered = {e.delivery.delivery_id for e in events if isinstance(e.payload, UserMessageReceived)
                and e.delivery is not None and e.delivery.source == ANSWER_SOURCE}
    reached = {e.payload.data["question_id"] for e in events if isinstance(e.payload, DomainFactCommitted)
               and e.payload.fact_type == DEADLINE_REACHED}
    questions = []
    for key, event in questions_by_id(events).items():
        if key in answered or key in stopped:
            continue
        view = ClarificationView.from_event(event, None, key in reached)
        deadline = view.deadline
        data = event.payload.data
        questions.append({
            "owner": owner, "id": key, "question": data["question"], "options": view.options,
            "in_inbox": bool(data.get("in_inbox", False)),
            "title": data.get("title"),
            "at": event.occurred_at.isoformat(),
            "deadline": None if deadline is None else {
                "at": deadline.at.isoformat(), "plan": deadline.plan, "reached": deadline.reached,
            },
        })
    return controls, questions


class Interactions:
    def __init__(self, host):
        self.host = host
        self._watch = {MAIN_SESSION_ID}
        self._cache = {}
        self._answers = WeakValueDictionary()

    def track(self, owner):
        if owner.startswith(MAIN_SESSION_ID + "/"):
            self._watch.add(owner)

    def answer_lock(self, owner, question):
        return self._answers.setdefault((owner, question), asyncio.Lock())

    async def view(self, main_events):
        controls, questions = [], []
        agents = []
        for owner in sorted(self._watch | {key for key, _ in self.host.external.live}):
            events = main_events if owner == MAIN_SESSION_ID else await self.host.store.journal(owner).snapshot(owner)
            cached = self._cache.get(owner)
            if cached is None or cached[0] is not events:
                cached = self._cache[owner] = (events, pending(events), activity_facts(events))
            proposals, asks = cached[1]
            controls.extend(proposals)
            questions.extend(asks)
            indicators = list(activity(self.host, owner, cached[2], bool(proposals or asks)))
            agents.extend(indicators)
            if not indicators and not proposals and not asks and owner != MAIN_SESSION_ID and owner not in self.host.workers.live:
                self._watch.discard(owner)
                del self._cache[owner]
        return {"controls": controls, "questions": questions, "agents": agents}

    async def _current(self, owner):
        if not self.host.address(owner):
            raise InputConflict("找不到这项请求。")
        return pending(await self.host.store.journal(owner).snapshot(owner))

    async def decide(self, owner, request, approved, *, credentials=None):
        proposals, _ = await self._current(owner)
        if not any(p["request"] == request for p in proposals):
            raise InputConflict("这项扩展操作已处理或失效。")
        try:
            await self.host.workers.request(
                owner, "resolve_control", request_id=request, approved=approved, credentials=credentials,
            )
        except ControlDecisionConflict as error:
            raise InputConflict(str(error)) from error

    async def answer(self, owner, question, text):
        async with self.answer_lock(owner, question):
            _, questions = await self._current(owner)
            if not any(q["id"] == question for q in questions):
                raise InputConflict("这个问题已回答或失效。")
            await self.host.workers.request(
                owner, "accept_input", source=ANSWER_SOURCE, delivery_id=question, content=text,
            )
            self.cancel_deadline(owner, question)

    def cancel_deadline(self, owner, question):
        schedule = SCHEDULE_PREFIX + question
        if self.host.clock.schedules.registered(schedule):
            self.host.clock.cancel("answered:" + schedule, owner, schedule)

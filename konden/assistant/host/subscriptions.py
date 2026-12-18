"""External subscriptions belong to the main Session, including after restart."""
from datetime import UTC, datetime

from konden.assistant.host.event_workers import EventWorkerCapacityError
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.events.ingress import EventIngress, SessionInfo
from konden.events.push import PushTokenStore
from konden.events.tool import LIST, SUBSCRIBE, TOOLS, UNSUBSCRIBE
from konden.events.types import DeliveryUnavailable, TargetDeleted
from konden.runtime import (
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    EventDraft,
    OutcomeStatus,
    replay,
)


async def _describe(identity):
    if identity == MAIN_SESSION_ID:
        return SessionInfo(MAIN_SESSION_ID, finished=False)
    return None


class Subscriptions:
    def __init__(self, host):
        self.host = host
        self.push_tokens = PushTokenStore(host.home.state_root)
        self.ingress = EventIngress(host.home.state_root, self._deliver, _describe)

    async def _deliver(self, identity, fact):
        if identity != MAIN_SESSION_ID:
            raise TargetDeleted()
        if fact.get("delivery_target") == "worker":
            try:
                await self.host.deliver_to_event_worker(
                    fact["subscription_id"],
                    fact["group_key"],
                    task=fact.get("worker_task", ""),
                    cwd=fact.get("worker_cwd"),
                    fact_type=fact["fact_type"],
                    data=fact["data"],
                    source=fact["source"],
                    delivery_id=fact["delivery_id"],
                )
            except EventWorkerCapacityError as error:
                raise DeliveryUnavailable(str(error)) from error
            return
        await self.host.deliver(
            identity,
            fact["fact_type"],
            fact["data"],
            source=fact["source"],
            delivery_id=fact["delivery_id"],
            urgency=fact.get("urgency", "normal"),
        )

    async def route(self, operation, identity, arguments):
        if identity != MAIN_SESSION_ID:
            return {"ok": False, "code": "MAIN_ONLY",
                    "error": "订阅由主线管理。请用 send 向 main 说明关注对象、前因后果和建议。"}
        request = dict(arguments)
        command = request.pop("command_id", None)
        if operation == SUBSCRIBE:
            return await self.ingress.subscribe(command, identity, request)
        if operation == LIST and not request:
            return await self.ingress.list(identity)
        if operation == UNSUBSCRIBE and set(request) == {"subscription_id"}:
            ref = request["subscription_id"]
            if isinstance(ref, str) and ref.strip():
                return await self.ingress.unsubscribe(identity, ref, command_id=command)
        return {"ok": False, "code": "INVALID_ARGUMENT", "error": "查看订阅无需参数，取消时只填写 subscription_id。"}

    async def recover(self, journal, identity):
        events = await journal.snapshot(identity)
        for item in replay(identity, events).state.commands:
            command = item.command
            if item.phase is not CommandPhase.UNKNOWN or command.effect.name not in TOOLS:
                continue
            # Never start a new external observation just to recover a lost receipt.
            result = self.ingress.store.result(identity, command.command_id)
            if result is None:
                result = {"ok": False, "code": "INTERRUPTED", "error": "操作中断，未变更订阅。请按需重新查看。"}
            attempt, = item.attempts
            await journal.record_attempt_fact(EventDraft(
                event_id=f"subscription-recovered:{command.command_id}", session_id=identity,
                payload=CommandOutcomeReceived(command.command_id, attempt.attempt_id,
                                               CommandOutcome(OutcomeStatus.SUCCEEDED, value=result)),
                occurred_at=datetime.now(UTC), causation_id=attempt.started_event_id,
            ))

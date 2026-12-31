from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol
from uuid import uuid4

from konden.runtime.clock import utc_now
from konden.runtime.events import Event, EventDraft, StepCommitted
from konden.runtime.journal.api import Journal, StepLease
from konden.runtime.model import (
    Command,
    ModelDecision,
    Step,
    argument_rejection,
)
from konden.runtime.state import DecisionFrame, StateProjector

IdFactory = Callable[[str], str]
EndRule = bool | Callable[[Mapping[str, object]], bool]


def random_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


class DecisionMaker(Protocol):
    async def decide(
        self,
        frame: DecisionFrame,
    ) -> ModelDecision | RecordedDecision: ...


@dataclass(frozen=True, slots=True)
class RecordedDecision:
    """Adapter 提供的决策、不透明证据引用及原子提交元数据。"""

    decision: ModelDecision
    artifact_refs: tuple[str, ...] = ()
    decision_metadata: object = None

    def __post_init__(self) -> None:
        if type(self.decision) is not ModelDecision:
            raise TypeError("recorded decision is invalid")
        if type(self.artifact_refs) is not tuple or any(
            type(item) is not str or not item for item in self.artifact_refs
        ):
            raise ValueError("decision artifact refs are invalid")
        if len(self.artifact_refs) != len(set(self.artifact_refs)):
            raise ValueError("decision artifact refs contain duplicates")


class StepRunner:
    def __init__(
        self,
        journal: Journal,
        projector: StateProjector,
        decision_maker: DecisionMaker,
        id_factory: IdFactory = random_id,
        decision_on_outcome: Mapping[str, bool] | None = None,
        ends_step: Mapping[str, EndRule] | None = None,
    ) -> None:
        self._journal = journal
        self._projector = projector
        self._decision_maker = decision_maker
        self._decision_on_outcome = dict(
            {} if decision_on_outcome is None else decision_on_outcome
        )
        self._ends_step = dict(ends_step or {})
        self._id_factory = id_factory

    def bind(
        self,
        name: str,
        *,
        decision_on_outcome: bool,
        ends_step: EndRule = False,
    ) -> None:
        self._decision_on_outcome[name] = decision_on_outcome
        self._ends_step[name] = ends_step

    def _ends_batch(self, request) -> bool:
        if argument_rejection(request) is not None:
            return False
        rule = self._ends_step.get(request.name, False)
        return rule(request.argument_dict()) if callable(rule) else rule

    async def commit(
        self,
        frame: DecisionFrame,
        lease: StepLease,
    ) -> Event:
        result = await self._decision_maker.decide(frame)
        if type(result) is RecordedDecision:
            decision = result.decision
            artifact_refs = result.artifact_refs
            decision_metadata = result.decision_metadata
        else:
            decision = result
            artifact_refs = ()
            decision_metadata = None
        commands: list[Command] = []
        ends_step = any(self._ends_batch(request) for request in decision.command_requests)
        for request in decision.command_requests:
            command_id = self._id_factory("command")
            if argument_rejection(request) is not None:
                decision_on_outcome = True
            elif self._decision_on_outcome[request.name] and ends_step:
                decision_on_outcome = "rejected"
            else:
                decision_on_outcome = self._decision_on_outcome[request.name]
            command = Command(
                command_id=command_id,
                effect=request,
                decision_on_outcome=decision_on_outcome,
            )
            commands.append(command)
        command_tuple = tuple(commands)
        step = Step(
            step_id=self._id_factory("step"),
            trigger_event_ids=frame.trigger_event_ids,
            decision_cursor=frame.decision_cursor,
            basis_state_version=frame.basis_state_version,
            observed_journal_position=frame.observed_journal_position,
            decision=decision,
            commands=command_tuple,
            observed_notice_ids=frame.observed_notice_ids,
        )
        return await self._journal.commit_step(
            lease,
            EventDraft(
                event_id=self._id_factory("event"),
                session_id=frame.trigger_event.session_id,
                payload=StepCommitted(step, decision_metadata),
                occurred_at=utc_now(),
                causation_id=frame.trigger_event.event_id,
                artifact_refs=artifact_refs,
            ),
        )

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
import json

from konden.runtime.codec import EVENT_SCHEMA_VERSION
from konden.runtime.events import (
    AttemptOrphaned,
    CommandOutcomeReceived,
    DecisionCancelled,
    DispatchAttemptStarted,
    DomainFactCommitted,
    Event,
    StepCommitted,
    StepContinuationCancelled,
    UserMessageReceived,
)
from konden.runtime.model import (
    AttemptPhase,
    AttemptState,
    CanonicalState,
    CommandPhase,
    CommandState,
    DecisionState,
    OutcomeStatus,
    RuntimeStatus,
    StepState,
)

TURN_STOPPED = "runtime.turn_stopped"


def priority_input(payload) -> bool:
    return isinstance(payload, UserMessageReceived) or (
        isinstance(payload, DomainFactCommitted) and payload.urgent
    )


def stops_turn(payload) -> bool:
    return isinstance(payload, DomainFactCommitted) and payload.fact_type == TURN_STOPPED


def last_stop(events: tuple[Event, ...]) -> int:
    return next((event.sequence for event in reversed(events) if stops_turn(event.payload)), 0)


@dataclass(frozen=True, slots=True)
class DecisionFrame:
    trigger_events: tuple[Event, ...]
    state: DecisionState
    decision_cursor: int
    basis_state_version: str
    observed_journal_position: int

    @property
    def trigger_event(self) -> Event:
        return self.trigger_events[0]

    @property
    def trigger_event_ids(self) -> tuple[str, ...]:
        return tuple(event.event_id for event in self.trigger_events)


@dataclass(frozen=True, slots=True)
class RuntimeProjection:
    state: CanonicalState
    next_decision: DecisionFrame | None


class _StateBuilder:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.user_messages: list[str] = []
        self.commands: dict[str, CommandState] = {}
        self.step_events: list[Event] = []
        self.step_ids: set[str] = set()
        self.visible_event_ids: list[str] = []
        self.attempt_event_ids: dict[tuple[str, str], str] = {}
        self.dispatch_command_ids: dict[str, str] = {}
        self.canonical_outcome_event_ids: set[str] = set()
        self._digest = sha256(b"[")
        self.max_visible_sequence = 0
        self.scanned = 0

    def fork(self) -> _StateBuilder:
        # CommandState, AttemptState and committed events are immutable.
        other = _StateBuilder(self.session_id)
        other.user_messages = self.user_messages.copy()
        other.commands = self.commands.copy()
        other.step_events = self.step_events.copy()
        other.step_ids = self.step_ids.copy()
        other.visible_event_ids = self.visible_event_ids.copy()
        other.attempt_event_ids = self.attempt_event_ids.copy()
        other.dispatch_command_ids = self.dispatch_command_ids.copy()
        other.canonical_outcome_event_ids = self.canonical_outcome_event_ids.copy()
        other._digest = self._digest.copy()
        other.max_visible_sequence = self.max_visible_sequence
        other.scanned = self.scanned
        return other

    def _record(self, event: Event) -> None:
        if self.visible_event_ids:
            self._digest.update(b",")
        self._digest.update(json.dumps(event.event_id, ensure_ascii=False).encode("utf-8"))
        self.visible_event_ids.append(event.event_id)
        self.max_visible_sequence = max(self.max_visible_sequence, event.sequence)

    def version(self) -> str:
        digest = self._digest.copy()
        digest.update(b"]")
        return digest.hexdigest()

    def step_states(
        self,
        commands: Mapping[str, CommandState],
    ) -> tuple[StepState, ...]:
        """按提交顺序把回合装配成聚合根。

        命令来源必须显式给出：冻结帧看到的命令可能停在触发点之前，而
        CanonicalState 报告的是最新终局。同一份状态里混用两者，同一个
        命令会带着两个 phase 出现在两个地方。
        """

        return tuple(
            StepState(
                step=event.payload.step,
                committed_event_id=event.event_id,
                sequence=event.sequence,
                decision_metadata=event.payload.decision_metadata,
                commands=tuple(
                    commands[command.command_id]
                    for command in event.payload.step.commands
                ),
            )
            for event in self.step_events
        )

    def decision_state(
        self,
        consumed_trigger_event_ids: tuple[str, ...],
    ) -> DecisionState:
        return DecisionState(
            session_id=self.session_id,
            version=self.version(),
            user_messages=tuple(self.user_messages),
            commands=tuple(self.commands.values()),
            steps=self.step_states(self.commands),
            visible_event_ids=tuple(self.visible_event_ids),
            consumed_trigger_event_ids=consumed_trigger_event_ids,
        )

    def apply_regular(self, event: Event) -> None:
        payload = event.payload
        if isinstance(payload, UserMessageReceived):
            self.user_messages.append(payload.content)
        elif isinstance(payload, DispatchAttemptStarted):
            self._apply_dispatch_started(event, payload)
        elif isinstance(payload, CommandOutcomeReceived):
            self._apply_outcome(event, payload)
        elif isinstance(payload, AttemptOrphaned):
            self._apply_orphaned(event, payload)
        elif isinstance(payload, (DecisionCancelled, StepContinuationCancelled, DomainFactCommitted)):
            pass
        else:
            raise TypeError(f"not a regular event: {type(payload).__name__}")
        self._record(event)

    def _apply_dispatch_started(
        self,
        event: Event,
        payload: DispatchAttemptStarted,
    ) -> None:
        state = self.commands[payload.command_id]
        if state.phase is not CommandPhase.PENDING:
            raise ValueError(f"command is not pending: {payload.command_id}")
        if event.causation_id != state.issued_by_event_id:
            raise ValueError(f"dispatch causation mismatch: {payload.attempt_id}")
        attempt_key = (payload.command_id, payload.attempt_id)
        if attempt_key in self.attempt_event_ids:
            raise ValueError(f"duplicate command attempt: {payload.attempt_id}")
        if payload.attempt_number != len(state.attempts) + 1:
            raise ValueError(f"attempt number mismatch: {payload.attempt_id}")
        attempt = AttemptState(
            attempt_id=payload.attempt_id,
            attempt_number=payload.attempt_number,
            started_event_id=event.event_id,
        )
        self.attempt_event_ids[attempt_key] = event.event_id
        self.dispatch_command_ids[event.event_id] = payload.command_id
        self.commands[payload.command_id] = replace(
            state,
            phase=CommandPhase.UNKNOWN,
            attempts=(*state.attempts, attempt),
        )

    def _apply_outcome(
        self,
        event: Event,
        payload: CommandOutcomeReceived,
    ) -> None:
        state = self.commands[payload.command_id]
        attempts = state.attempts
        if payload.attempt_id is None:
            raise ValueError(f"outcome has no attempt: {payload.command_id}")
        attempt = self._attempt(state, payload.attempt_id)
        if event.causation_id != attempt.started_event_id:
            raise ValueError(f"attempt fact causation mismatch: {payload.command_id}")
        if attempt.outcome is not None:
            raise ValueError(f"attempt already terminal: {payload.attempt_id}")
        attempts = self._replace_attempt(
            state,
            replace(
                attempt,
                phase=AttemptPhase.TERMINAL,
                outcome=payload.outcome,
            ),
        )
        if state.outcome is None:
            self.canonical_outcome_event_ids.add(event.event_id)
            self.commands[payload.command_id] = replace(
                state,
                phase=CommandPhase.TERMINAL,
                attempts=attempts,
                outcome=payload.outcome,
                canonical_outcome_event_id=event.event_id,
            )
        else:
            self.commands[payload.command_id] = replace(
                state,
                attempts=attempts,
            )

    def _apply_orphaned(
        self,
        event: Event,
        payload: AttemptOrphaned,
    ) -> None:
        state = self.commands[payload.command_id]
        attempt = self._attempt(state, payload.attempt_id)
        if event.causation_id != attempt.started_event_id:
            raise ValueError(f"orphaned causation mismatch: {payload.attempt_id}")
        if attempt.phase is not AttemptPhase.UNKNOWN:
            raise ValueError(f"attempt is not in flight: {payload.attempt_id}")
        self.commands[payload.command_id] = replace(
            state,
            attempts=self._replace_attempt(
                state,
                replace(attempt, phase=AttemptPhase.ORPHANED),
            ),
        )

    @staticmethod
    def _attempt(state: CommandState, attempt_id: str) -> AttemptState:
        for attempt in state.attempts:
            if attempt.attempt_id == attempt_id:
                return attempt
        raise ValueError(
            f"unknown attempt for {state.command.command_id}: {attempt_id}"
        )

    @staticmethod
    def _replace_attempt(
        state: CommandState,
        updated: AttemptState,
    ) -> tuple[AttemptState, ...]:
        return tuple(
            updated if attempt.attempt_id == updated.attempt_id else attempt
            for attempt in state.attempts
        )

    def apply_step(
        self,
        event: Event,
        *,
        expected_basis_state_version: str | None = None,
    ) -> None:
        payload = event.payload
        if not isinstance(payload, StepCommitted):
            raise TypeError(f"not a step event: {type(payload).__name__}")
        step = payload.step
        if step.step_id in self.step_ids:
            raise ValueError(f"duplicate step id: {step.step_id}")
        if (
            expected_basis_state_version is not None
            and step.basis_state_version != expected_basis_state_version
        ):
            raise ValueError(f"step basis mismatch: {step.step_id}")
        for command in step.commands:
            if command.command_id in self.commands:
                raise ValueError(f"duplicate command id: {command.command_id}")
            self.commands[command.command_id] = CommandState(
                command=command,
                phase=CommandPhase.PENDING,
                issued_by_event_id=event.event_id,
            )
        self.step_events.append(event)
        self.step_ids.add(step.step_id)
        self._record(event)


def _is_external_decision_fact(payload: object) -> bool:
    """External arrival that can become the next decision trigger."""

    if isinstance(payload, UserMessageReceived):
        return True
    return isinstance(payload, DomainFactCommitted) and payload.requests_decision


@dataclass(frozen=True, slots=True)
class _Prefix:
    events: tuple[Event, ...]
    operational: _StateBuilder
    decision: _StateBuilder
    consumed: tuple[str, ...]
    result: RuntimeProjection


class StateProjector:
    """Keep only this projector's last successful replay. A divergent history starts over."""

    def __init__(self) -> None:
        self._prefix: _Prefix | None = None

    def project(
        self,
        session_id: str,
        events: tuple[Event, ...],
    ) -> RuntimeProjection:
        prefix = self._prefix
        if prefix is not None and prefix.decision.session_id == session_id:
            if events is prefix.events:
                return prefix.result
            if events[:len(prefix.events)] != prefix.events:
                prefix = None
        else:
            prefix = None
        self._validate_session(session_id, events)
        self._validate_consumptions(events)
        by_id = {event.event_id: event for event in events}
        continuation_cancellations = self._index_continuation_cancellations(events)
        issuing_observed = {
            event.event_id: event.payload.step.observed_journal_position
            for event in events if isinstance(event.payload, StepCommitted)
        }
        handled = {
            trigger for event in events if isinstance(event.payload, StepCommitted)
            for trigger in event.payload.step.trigger_event_ids
        }
        additions = events[len(prefix.events):] if prefix else events
        operational = prefix.operational.fork() if prefix else _StateBuilder(session_id)
        for event in additions:
            if isinstance(event.payload, StepCommitted):
                operational.apply_step(event)
            else:
                operational.apply_regular(event)

        # 按实际提交顺序回放决策；输入集合是事实，不重跑今天的选取政策。
        decision = prefix.decision.fork() if prefix else _StateBuilder(session_id)
        consumed = list(prefix.consumed) if prefix else []
        cursor = prefix.result.state.decision_cursor if prefix else 0
        for event in additions:
            payload = event.payload
            if isinstance(payload, StepCommitted):
                step = payload.step
                minimum_observed = max(decision.max_visible_sequence,
                                       max(by_id[item].sequence for item in step.trigger_event_ids))
                if not minimum_observed <= step.observed_journal_position < event.sequence:
                    raise ValueError(f"step observed position mismatch: {step.step_id}")
                self._include_frame_events(
                    decision, events, tuple(by_id[key] for key in step.trigger_event_ids), step.observed_journal_position,
                )
                if step.decision_cursor != cursor + 1:
                    raise ValueError(f"step decision cursor mismatch: {step.step_id}")
                decision.apply_step(event, expected_basis_state_version=decision.version())
                consumed.extend(step.trigger_event_ids)
                cursor += 1
            elif isinstance(payload, DecisionCancelled):
                self._include_frame_events(
                    decision, events, tuple(by_id[key] for key in payload.trigger_event_ids), event.sequence - 1,
                )
                decision.apply_regular(event)
                consumed.extend(payload.trigger_event_ids)
                cursor += 1

        # A prospective frame can be preempted. Cache only committed decision boundaries.
        committed = decision
        decision = committed.fork()
        journal_position = events[-1].sequence if events else 0
        self._include_frame_events(decision, events, (), journal_position)
        cutoff = last_stop(events)
        consumed_ids = set(consumed)
        pending = tuple(
            event for event in events
            if event.sequence > cutoff and event.event_id not in consumed_ids
            and priority_input(event.payload)
        )
        if not pending:
            unhandled_external = tuple(
                event for event in events
                if event.sequence > cutoff and event.event_id not in consumed_ids
                and _is_external_decision_fact(event.payload)
            )
            if unhandled_external:
                # 非抢占外部事实须等在途工具结束，就绪后一次性合批进入下一帧。
                pending = tuple(
                    event for event in unhandled_external
                    if not self._blocked_by_in_flight(event, operational, issuing_observed, cutoff)
                )
            else:
                pending = next((
                    (event,) for event in events
                    if event.sequence > cutoff and event.event_id not in consumed_ids
                    and self._requires_decision(
                        event, decision, operational, events,
                        issuing_observed, continuation_cancellations, handled, cutoff,
                    )
                ), ())
        if pending:
            self._include_frame_events(
                decision, events, pending, journal_position,
            )
        decision_state = decision.decision_state(tuple(consumed)) if pending else None
        next_frame = (
            DecisionFrame(
                trigger_events=pending,
                state=decision_state,
                decision_cursor=cursor + 1,
                basis_state_version=decision_state.version,
                observed_journal_position=journal_position,
            ) if pending else None
        )
        command_states = tuple(operational.commands.values())
        waiting_command_ids = tuple(
            state.command.command_id for state in command_states
            if not _settled(state) and issuing_observed[state.issued_by_event_id] >= cutoff
        )
        waiting_for = (
            () if next_frame is not None
            else tuple(f"command:{command_id}" for command_id in waiting_command_ids)
            or ("external_fact",)
        )
        state = CanonicalState(
            session_id=session_id,
            journal_position=journal_position,
            decision_cursor=cursor,
            status=(
                RuntimeStatus.RUNNABLE
                if next_frame is not None
                else RuntimeStatus.WAITING
            ),
            commands=command_states,
            steps=decision.step_states(operational.commands),
            next_trigger_event_ids=tuple(event.event_id for event in pending),
            waiting_command_ids=waiting_command_ids,
            waiting_for=waiting_for,
        )
        result = RuntimeProjection(state=state, next_decision=next_frame)
        self._prefix = _Prefix(events, operational, committed, tuple(consumed), result)
        return result

    def project_visible(
        self,
        session_id: str,
        events: tuple[Event, ...],
        visible_event_ids: tuple[str, ...] | None = None,
    ) -> DecisionState:
        """把一个已经选定的可见集合归约成结构化视图，默认全可见。

        哪个 Step 发起了哪个 Command、Command 终局没有，是确定性的事实
        归约，归 Runtime。下游若自己从事件流重建，得到的是一份没有这些
        约束的复制品：可见集合里出现一个 Step 不可见的 Outcome 时，这里
        会当场炸，重建版本只会安静地少一条消息。
        """

        visible = None if visible_event_ids is None else set(visible_event_ids)
        builder = _StateBuilder(session_id)
        for event in events:
            if visible is not None and event.event_id not in visible:
                continue
            if isinstance(event.payload, StepCommitted):
                builder.apply_step(event)
            else:
                builder.apply_regular(event)
        return builder.decision_state(())

    @staticmethod
    def _validate_session(session_id: str, events: tuple[Event, ...]) -> None:
        event_ids: set[str] = set()
        previous_sequence = 0
        for event in events:
            if event.session_id != session_id:
                raise ValueError(f"event belongs to another session: {event.event_id}")
            if event.sequence <= previous_sequence:
                raise ValueError(f"invalid event sequence: {event.event_id}")
            previous_sequence = event.sequence
            if event.schema_version != EVENT_SCHEMA_VERSION:
                raise ValueError(
                    f"unsupported event schema version: {event.schema_version}"
                )
            if event.event_id in event_ids:
                raise ValueError(f"duplicate event id: {event.event_id}")
            event_ids.add(event.event_id)

    @staticmethod
    def _validate_consumptions(events: tuple[Event, ...]) -> None:
        events_by_id = {event.event_id: event for event in events}
        consumed: set[str] = set()
        for event in events:
            payload = event.payload
            if isinstance(payload, StepCommitted):
                input_ids = payload.step.trigger_event_ids
            elif isinstance(payload, DecisionCancelled):
                input_ids = payload.trigger_event_ids
            else:
                continue
            if event.causation_id != input_ids[0]:
                raise ValueError(f"decision causation mismatch: {event.event_id}")
            previous_sequence = 0
            for input_id in input_ids:
                trigger = events_by_id.get(input_id)
                if trigger is None:
                    raise ValueError(f"decision trigger does not exist: {input_id}")
                if not previous_sequence < trigger.sequence < event.sequence:
                    raise ValueError(f"decision input order mismatch: {event.event_id}")
                previous_sequence = trigger.sequence
                if len(input_ids) > 1 and not _is_external_decision_fact(trigger.payload):
                    raise ValueError("only external decision inputs may be batched")
                if input_id in consumed:
                    raise ValueError(f"decision event consumed twice: {input_id}")
                consumed.add(input_id)

    @staticmethod
    def _index_continuation_cancellations(
        events: tuple[Event, ...],
    ) -> dict[str, Event]:
        events_by_id = {event.event_id: event for event in events}
        result: dict[str, Event] = {}
        for event in events:
            payload = event.payload
            if not isinstance(payload, StepContinuationCancelled):
                continue
            step_event = events_by_id.get(payload.step_event_id)
            if step_event is None:
                raise ValueError(
                    f"cancelled continuation step does not exist: {payload.step_event_id}"
                )
            if not isinstance(step_event.payload, StepCommitted):
                raise ValueError(
                    f"cancelled continuation target is not a step: {payload.step_event_id}"
                )
            if step_event.sequence >= event.sequence:
                raise ValueError(
                    f"continuation cancellation precedes its step: {event.event_id}"
                )
            if event.causation_id != payload.step_event_id:
                raise ValueError(
                    f"continuation cancellation causation mismatch: {event.event_id}"
                )
            if payload.step_event_id in result:
                raise ValueError(
                    f"step continuation cancelled twice: {payload.step_event_id}"
                )
            result[payload.step_event_id] = event
        return result

    @staticmethod
    def _requires_decision(
        event: Event,
        state: _StateBuilder,
        operational: _StateBuilder,
        events: tuple[Event, ...],
        issuing_observed: dict[str, int],
        continuation_cancellations: dict[str, Event],
        handled: set[str],
        cutoff: int,
    ) -> bool:
        payload = event.payload
        if _is_external_decision_fact(payload):
            return True
        if isinstance(payload, CommandOutcomeReceived):
            if event.event_id not in state.canonical_outcome_event_ids:
                return False
        elif isinstance(payload, AttemptOrphaned):
            # 恢复协议随后补交了确定结果时，由那条 Outcome 续步。
            if (
                operational.commands[payload.command_id].phase
                is CommandPhase.TERMINAL
            ):
                return False
        else:
            return False
        command_state = state.commands[payload.command_id]
        if not (
            _requests_decision(command_state)
            and issuing_observed[command_state.issued_by_event_id] >= cutoff
            and command_state.issued_by_event_id not in continuation_cancellations
            and _parallel_decision_group_closed(state, command_state)
        ):
            return False
        # 收齐后只用最后一条需要续步的结果，其后可能还有不触发续步的成功回执。
        for later in events:
            if later.sequence <= event.sequence:
                continue
            fact = later.payload
            if not isinstance(fact, (CommandOutcomeReceived, AttemptOrphaned)):
                continue
            sibling = operational.commands[fact.command_id]
            if (sibling.issued_by_event_id == command_state.issued_by_event_id
                    and _requests_decision(sibling)
                    and (later.event_id == sibling.canonical_outcome_event_id
                         or (isinstance(fact, AttemptOrphaned)
                         and sibling.phase is CommandPhase.UNKNOWN))):
                return False
        # 一个会话只有一条决策链。结果只在没有别的判断会带上它时才单独续步，
        # 否则插话后发出的新工作会与旧结果各自续步，互相看不到对方的进展。
        observed = issuing_observed[command_state.issued_by_event_id]
        for item in events:
            if _is_external_decision_fact(item.payload):
                if item.sequence > observed and item.event_id not in handled:
                    return False
            elif isinstance(item.payload, StepCommitted):
                step = item.payload.step
                if step.observed_journal_position >= event.sequence:
                    return False
                if (
                    step.observed_journal_position > observed
                    and item.event_id not in continuation_cancellations
                    and any(
                        command.decision_on_outcome is True
                        and not _settled(operational.commands[command.command_id])
                        for command in step.commands
                    )
                ):
                    return False
        return True

    @staticmethod
    def _blocked_by_in_flight(
        message: Event,
        operational: _StateBuilder,
        issuing_observed: dict[str, int],
        cutoff: int,
    ) -> bool:
        """Whether this external fact must wait for Commands that precede it.

        Deliberately asymmetric with `_is_waited_follow_up`. This asks
        whether the trigger should wait, so it compares journal positions:
        a Step committed after the fact arrived is not that fact's business.
        That one asks what a frozen frame must show, so it follows the
        decision's causal order: the same Step, once visible, still has to
        carry its own Command outcomes. Unifying them would deadlock this
        fact behind a Step it never waited for.
        """

        for command_state in operational.commands.values():
            if not cutoff <= issuing_observed[command_state.issued_by_event_id] < message.sequence:
                continue
            if not command_state.attempts:
                continue
            if _settled(command_state):
                continue
            return True
        return False

    @staticmethod
    def _include_frame_events(
        decision: _StateBuilder,
        events: tuple[Event, ...],
        inputs: tuple[Event, ...],
        until_sequence: int,
    ) -> None:
        # Observed positions never go backwards. A command always follows its issuing
        # Step. Only external triggers wait for explicit selection by a later frame.
        while decision.scanned < len(events):
            event = events[decision.scanned]
            if event.sequence > until_sequence:
                break
            decision.scanned += 1
            if not isinstance(event.payload, (StepCommitted, DecisionCancelled)) and not _is_external_decision_fact(event.payload):
                decision.apply_regular(event)
        for event in inputs:
            if _is_external_decision_fact(event.payload):
                decision.apply_regular(event)


def _requests_decision(state: CommandState) -> bool:
    rule = state.command.decision_on_outcome
    return rule is True or (
        rule == "rejected" and state.outcome is not None and state.outcome.status is OutcomeStatus.REJECTED
    )


def _parallel_decision_group_closed(
    state: _StateBuilder,
    command_state: CommandState,
) -> bool:
    """Return whether an unordered parallel command group is terminal.

    A rejection-only call belongs to the group even if it succeeds.
    Unrelated silent commands never delay or trigger a continuation.
    """
    issued_by = command_state.issued_by_event_id
    for sibling in state.commands.values():
        if sibling.issued_by_event_id != issued_by:
            continue
        if sibling.command.decision_on_outcome is False:
            continue
        if not _settled(sibling):
            return False
    return True


def _settled(state: CommandState) -> bool:
    """不会再有执行者为它带回结果：已终局，或开始它的 Worker 已被接管。"""

    if state.phase is CommandPhase.TERMINAL:
        return True
    return (
        state.phase is CommandPhase.UNKNOWN
        and state.attempts[-1].phase is AttemptPhase.ORPHANED
    )

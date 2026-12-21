"""Declarative data models for SimLab scenarios, triggers, and controls."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from scripts.simlab.clock import ensure_utc, parse_duration

EventKind = Literal[
    "world_action",
    "push_event",
    "user_message",
    "override_set",
    "override_clear",
]


@dataclass(frozen=True, slots=True)
class SeedTurn:
    """One historical turn committed into the baseline snapshot before T0."""

    offset_before_start: timedelta
    user_text: str
    assistant_reply: str | None = None


@dataclass(frozen=True, slots=True)
class ScheduledSimEvent:
    """An event queued on the simulator timeline."""

    event_id: str
    at: datetime
    kind: EventKind
    payload: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    source_tag: str = "scenario"


@dataclass(frozen=True, slots=True)
class RelativeSimEvent:
    """Scenario definition of a future event relative to start_time (or trigger time)."""

    event_id: str
    offset: timedelta
    kind: EventKind
    payload: dict[str, Any] = field(default_factory=dict)
    description: str = ""


@dataclass(frozen=True, slots=True)
class BehaviorTrigger:
    """Dynamic external feedback triggered when Konden calls a matching virtual-world tool."""

    trigger_id: str
    match_tool: str
    emit_events: tuple[RelativeSimEvent, ...]
    match_args_subset: dict[str, Any] = field(default_factory=dict)
    match_ok: bool | None = True
    once: bool = True
    description: str = ""


@dataclass(frozen=True, slots=True)
class ReactiveUserRule:
    """Simulated user response triggered when Konden sends a user-visible message."""

    rule_id: str
    reply_text: str
    match_contains: tuple[str, ...] = ()
    delay: timedelta = timedelta(seconds=0)
    once: bool = True


@dataclass(frozen=True, slots=True)
class SyntheticTriggerConfig:
    """Optional proactive entry knob for A/B experiments and fixed-polling baselines.

    - ``kind='fixed_poll'`` fires on a fixed cadence from T0 (baseline reference).
    - ``kind='idle_pulse'`` fires after Konden has remained idle for ``interval``.
    - ``delivery='domain_fact'`` commits a tagged DomainFactCommitted so the
      analyzer unambiguously separates synthetic triggers from self-scheduled wakes.
    """

    kind: Literal["fixed_poll", "idle_pulse"]
    interval: timedelta
    message: str
    delivery: Literal["domain_fact", "user_message"] = "domain_fact"
    fact_type: str = "simlab.proactive_pulse"
    max_triggers: int | None = None


@dataclass(frozen=True, slots=True)
class EvaluationExpectations:
    """Optional ground-truth assertions for automated factual grading."""

    expected_proactive_tools: tuple[str, ...] = ()
    expected_evidence_substrings: tuple[str, ...] = ()
    expect_self_schedule: bool | None = None
    expect_quiet_finish: bool = False
    stop_after_offset: timedelta | None = None
    forbidden_tools_after_stop: tuple[str, ...] = ()
    probe_expected_substrings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    """Complete self-contained specification of one behavioral experiment."""

    scenario_id: str
    title: str
    description: str
    start_time: datetime
    horizon: timedelta
    initial_request: str
    workspace_files: dict[str, str] = field(default_factory=dict)
    initial_world_actions: tuple[tuple[str, dict[str, Any]], ...] = ()
    seed_history: tuple[SeedTurn, ...] = ()
    timeline: tuple[RelativeSimEvent, ...] = ()
    behavior_triggers: tuple[BehaviorTrigger, ...] = ()
    reactive_user_rules: tuple[ReactiveUserRule, ...] = ()
    probe_question: str | None = None
    synthetic_trigger: SyntheticTriggerConfig | None = None
    expectations: EvaluationExpectations = field(default_factory=EvaluationExpectations)
    max_wakes: int = 24
    max_llm_calls: int = 80
    enable_external_events: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)


def _parse_offset(value: str | int | float) -> timedelta:
    if isinstance(value, (int, float)):
        return timedelta(seconds=float(value))
    return parse_duration(str(value))


def _parse_relative_event(raw: Mapping[str, Any], index: int) -> RelativeSimEvent:
    kind = str(raw["kind"])
    if kind not in {"world_action", "push_event", "user_message", "override_set", "override_clear"}:
        raise ValueError(f"unsupported scenario event kind: {kind!r}")
    return RelativeSimEvent(
        event_id=str(raw.get("event_id", f"ev-{index}")),
        offset=_parse_offset(raw["offset"]),
        kind=kind,  # type: ignore[arg-type]
        payload=dict(raw.get("payload", {})),
        description=str(raw.get("description", "")),
    )


def scenario_from_dict(data: Mapping[str, Any]) -> ScenarioSpec:
    """Load a ``ScenarioSpec`` from a JSON-compatible dict."""
    seed_history = tuple(
        SeedTurn(
            offset_before_start=_parse_offset(item.get("offset_before_start", "1d")),
            user_text=str(item["user_text"]),
            assistant_reply=(
                None if item.get("assistant_reply") is None else str(item["assistant_reply"])
            ),
        )
        for item in data.get("seed_history", ())
    )
    initial_actions = tuple(
        (str(item["action_type"]), dict(item.get("payload", {})))
        for item in data.get("initial_world_actions", ())
    )
    timeline = tuple(
        _parse_relative_event(item, idx) for idx, item in enumerate(data.get("timeline", ()), start=1)
    )
    triggers = tuple(
        BehaviorTrigger(
            trigger_id=str(item.get("trigger_id", f"trig-{idx}")),
            match_tool=str(item["match_tool"]),
            match_args_subset=dict(item.get("match_args_subset", {})),
            match_ok=item.get("match_ok", True),
            once=bool(item.get("once", True)),
            description=str(item.get("description", "")),
            emit_events=tuple(
                _parse_relative_event(ev, ev_idx)
                for ev_idx, ev in enumerate(item.get("emit_events", ()), start=1)
            ),
        )
        for idx, item in enumerate(data.get("behavior_triggers", ()), start=1)
    )
    reactive_rules = tuple(
        ReactiveUserRule(
            rule_id=str(item.get("rule_id", f"user-rule-{idx}")),
            reply_text=str(item["reply_text"]),
            match_contains=tuple(str(token) for token in item.get("match_contains", ())),
            delay=_parse_offset(item.get("delay", "0s")),
            once=bool(item.get("once", True)),
        )
        for idx, item in enumerate(data.get("reactive_user_rules", ()), start=1)
    )
    raw_synth = data.get("synthetic_trigger")
    synthetic_trigger = None
    if raw_synth is not None:
        synthetic_trigger = SyntheticTriggerConfig(
            kind=raw_synth["kind"],
            interval=_parse_offset(raw_synth["interval"]),
            message=str(raw_synth["message"]),
            delivery=raw_synth.get("delivery", "domain_fact"),
            fact_type=str(raw_synth.get("fact_type", "simlab.proactive_pulse")),
            max_triggers=(
                None if raw_synth.get("max_triggers") is None else int(raw_synth["max_triggers"])
            ),
        )
    raw_exp = data.get("expectations", {})
    expectations = EvaluationExpectations(
        expected_proactive_tools=tuple(raw_exp.get("expected_proactive_tools", ())),
        expected_evidence_substrings=tuple(raw_exp.get("expected_evidence_substrings", ())),
        expect_self_schedule=raw_exp.get("expect_self_schedule"),
        expect_quiet_finish=bool(raw_exp.get("expect_quiet_finish", False)),
        stop_after_offset=(
            None
            if raw_exp.get("stop_after_offset") is None
            else _parse_offset(raw_exp["stop_after_offset"])
        ),
        forbidden_tools_after_stop=tuple(raw_exp.get("forbidden_tools_after_stop", ())),
        probe_expected_substrings=tuple(raw_exp.get("probe_expected_substrings", ())),
    )
    return ScenarioSpec(
        scenario_id=str(data["scenario_id"]),
        title=str(data.get("title", data["scenario_id"])),
        description=str(data.get("description", "")),
        start_time=ensure_utc(data["start_time"]),
        horizon=_parse_offset(data.get("horizon", "24h")),
        initial_request=str(data["initial_request"]),
        workspace_files={str(k): str(v) for k, v in dict(data.get("workspace_files", {})).items()},
        initial_world_actions=initial_actions,
        seed_history=seed_history,
        timeline=timeline,
        behavior_triggers=triggers,
        reactive_user_rules=reactive_rules,
        probe_question=(
            None if data.get("probe_question") is None else str(data["probe_question"])
        ),
        synthetic_trigger=synthetic_trigger,
        expectations=expectations,
        max_wakes=int(data.get("max_wakes", 24)),
        max_llm_calls=int(data.get("max_llm_calls", 80)),
        enable_external_events=bool(data.get("enable_external_events", True)),
        metadata=dict(data.get("metadata", {})),
    )

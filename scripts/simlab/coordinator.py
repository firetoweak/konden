"""Unified discrete-event simulation coordinator & interactive controller for Konden."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import heapq
import itertools
import json
import os
from pathlib import Path
import shutil
from typing import Any
from uuid import uuid4

from konden.assistant.main import MainSession, open_main_session
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.automation.once import SOURCE as REMINDER_SOURCE
from konden.automation.routines import RoutineStore
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime.clock import SIM_CLOCK_FILE_ENV
from scripts.simlab.clock import SimClock, ensure_utc, parse_duration
from scripts.simlab.models import (
    BehaviorTrigger,
    ReactiveUserRule,
    ScenarioSpec,
    ScheduledSimEvent,
    SimulatedUserConfig,
    SyntheticTriggerConfig,
)
from scripts.simlab.snapshots import (
    clear_background_automation,
    fork_snapshot,
    register_sim_mcp,
    seed_main_session_history,
)
from scripts.simlab.world import VirtualWorld


@dataclass(frozen=True, slots=True)
class CapturedOutput:
    seq: int
    sim_time: datetime
    session_id: str
    command_id: str
    text: str


@dataclass(slots=True)
class RunRecord:
    run_id: str
    scenario_id: str
    variant_label: str
    run_dir: Path
    home_dir: Path
    workspace_dir: Path
    world_path: Path
    clock_path: Path
    started_sim_time: datetime
    ended_sim_time: datetime
    real_duration_seconds: float
    wake_count: int
    stop_reason: str
    freeze_sim_time: datetime | None = None
    freeze_journal_sequence: int | None = None
    freeze_observation_seq: int | None = None
    outputs: list[CapturedOutput] = field(default_factory=list)
    sim_log: list[dict[str, Any]] = field(default_factory=list)


class _ScopedEnv:
    """Temporarily apply simulation env vars while restoring originals on exit."""

    def __init__(self, updates: dict[str, str]) -> None:
        self._updates = updates
        self._previous: dict[str, str | None] = {}

    def __enter__(self) -> None:
        for key, value in self._updates.items():
            self._previous[key] = os.environ.get(key)
            os.environ[key] = value

    def __exit__(self, exc_type, exc, tb) -> None:
        for key, previous in self._previous.items():
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous


async def wait_global_quiescence(
    main: MainSession,
    *,
    timeout_seconds: float = 120.0,
    settle_seconds: float = 0.05,
) -> None:
    """Wait until main, all delegates, background commands, and inbox are idle."""
    host = main._host
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    quiet_passes = 0

    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for Konden global quiescence")

        await asyncio.wait_for(main.wait_idle(), timeout=remaining)

        busy_workers = [
            sid for sid, worker in tuple(host.workers.live.items()) if worker.busy
        ]
        if busy_workers:
            quiet_passes = 0
            for sid in busy_workers:
                rem = max(0.1, deadline - loop.time())
                await asyncio.wait_for(host.workers.wait_idle(sid), timeout=rem)
            continue

        if host.commands.deliveries:
            quiet_passes = 0
            await asyncio.sleep(min(0.05, max(0.01, deadline - loop.time())))
            continue

        if host.inbox.pending_targets():
            quiet_passes = 0
            host.inbox_changed()
            await asyncio.sleep(min(0.05, max(0.01, deadline - loop.time())))
            continue

        quiet_passes += 1
        if quiet_passes >= 2:
            return
        await asyncio.sleep(settle_seconds)


class _BudgetedLLM:
    """Enforce a hard LLM call budget per simulation run without altering Konden's runtime."""

    def __init__(self, inner: Any, max_calls: int) -> None:
        self._inner = inner
        self._max_calls = max_calls
        self.calls = 0

    async def __aenter__(self) -> _BudgetedLLM:
        if hasattr(self._inner, "__aenter__"):
            await self._inner.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if hasattr(self._inner, "__aexit__"):
            await self._inner.__aexit__(exc_type, exc, tb)

    async def chat(self, *args, **kwargs):
        if self.calls >= self._max_calls:
            raise RuntimeError(f"SimLab LLM call budget exceeded ({self._max_calls})")
        self.calls += 1
        return await self._inner.chat(*args, **kwargs)


class SimController:
    """Live simulation session with scenario-sim style interactive controls and SCLATE event queue."""

    def __init__(
        self,
        *,
        run_dir: Path,
        home_dir: Path,
        workspace_dir: Path,
        world_path: Path,
        clock_path: Path,
        start_time: datetime,
        config_factory: Callable[[KondenHome], AssistantConfig],
        enable_external_events: bool = True,
        behavior_triggers: tuple[BehaviorTrigger, ...] = (),
        reactive_user_rules: tuple[ReactiveUserRule, ...] = (),
        simulated_user: SimulatedUserConfig | None = None,
        synthetic_trigger: SyntheticTriggerConfig | None = None,
        snapshot_dir: Path | None = None,
        config_home: KondenHome | None = None,
        max_llm_calls: int | None = None,
    ) -> None:
        self.run_dir = run_dir.resolve()
        self.home_dir = home_dir.resolve()
        self.workspace_dir = workspace_dir.resolve()
        self.world_path = world_path.resolve()
        self.clock_path = clock_path.resolve()
        self.start_time = ensure_utc(start_time)
        self._config_factory = config_factory
        self._enable_external_events = enable_external_events
        self._behavior_triggers = behavior_triggers
        self._reactive_user_rules = reactive_user_rules
        self._simulated_user = simulated_user
        self._synthetic_trigger = synthetic_trigger
        self._snapshot_dir = snapshot_dir
        self._config_home = config_home
        self._max_llm_calls = max_llm_calls
        self._budgeted_llm: _BudgetedLLM | None = None
        self._sim_user_llm: Any = None
        self._sim_user_model: str = ""
        self._sim_user_turns = 0
        self._sim_user_history: list[dict[str, str]] = []

        self.clock = SimClock(self.clock_path, self.start_time)
        self.world = VirtualWorld(self.world_path)
        self._stack: AsyncExitStack | None = None
        self._main: MainSession | None = None

        self._heap: list[tuple[datetime, int, ScheduledSimEvent]] = []
        self._counter = itertools.count(1)
        self._fired_triggers: set[str] = set()
        self._fired_reactive_rules: set[str] = set()
        self._last_obs_seq = 0
        self._outputs: list[CapturedOutput] = []
        self._last_checked_output_seq = 0
        self._sim_log: list[dict[str, Any]] = []
        self._wake_count = 0
        self._synthetic_fires = 0
        self._sim_user_turns = 0
        self._sim_user_history.clear()
        self._next_synthetic_at: datetime | None = (
            self.start_time + synthetic_trigger.interval
            if synthetic_trigger is not None
            else None
        )

    @property
    def main(self) -> MainSession:
        if self._main is None:
            raise RuntimeError("SimController is not started")
        return self._main

    @property
    def outputs(self) -> list[CapturedOutput]:
        return list(self._outputs)

    @property
    def sim_log(self) -> list[dict[str, Any]]:
        return list(self._sim_log)

    @property
    def wake_count(self) -> int:
        return self._wake_count

    def _record_log(self, kind: str, detail: dict[str, Any]) -> None:
        self._sim_log.append(
            {
                "sim_time": self.clock.now.isoformat(),
                "kind": kind,
                **detail,
            }
        )

    def enqueue(self, event: ScheduledSimEvent) -> None:
        heapq.heappush(self._heap, (ensure_utc(event.at), next(self._counter), event))

    def _on_sink_output(self, session_id: str, command_id: str, text: str) -> None:
        entry = CapturedOutput(
            seq=len(self._outputs) + 1,
            sim_time=self.clock.now,
            session_id=session_id,
            command_id=command_id,
            text=text,
        )
        self._outputs.append(entry)
        self._record_log(
            "agent_output",
            {"session_id": session_id, "command_id": command_id, "text": text},
        )

    async def start(self) -> None:
        if self._stack is not None:
            return
        home = KondenHome(
            self.home_dir,
            connection_file=self._config_home.connections_path if self._config_home else None,
            model_config_file=self._config_home.config_path if self._config_home else None,
        )
        config = self._config_factory(home)
        raw_llm = config.llm
        self._sim_user_llm = raw_llm
        self._sim_user_model = (
            self._simulated_user.model
            if self._simulated_user is not None and self._simulated_user.model
            else config.model_name
        )
        if self._max_llm_calls is not None:
            from dataclasses import replace

            budgeted = _BudgetedLLM(raw_llm, self._max_llm_calls)
            self._budgeted_llm = budgeted
            config = replace(config, llm=budgeted)
        stack = AsyncExitStack()
        env = _ScopedEnv(
            {
                SIM_CLOCK_FILE_ENV: str(self.clock_path),
            }
        )
        stack.enter_context(env)
        try:
            if hasattr(config.llm, "__aenter__"):
                await stack.enter_async_context(config.llm)
            main = await stack.enter_async_context(
                open_main_session(
                    home,
                    config,
                    self._on_sink_output,
                    workspace=self.workspace_dir,
                    enable_external_events=self._enable_external_events,
                )
            )
        except BaseException:
            await stack.aclose()
            raise

        self._stack = stack
        self._main = main

        def notify_host_clocks(_now: datetime) -> None:
            host = main._host
            host.clock.changed.set()
            host.routines.changed.set()
            host.inbox_changed()

        self.clock.on_change(notify_host_clocks)
        await wait_global_quiescence(main)

    async def close(self) -> None:
        if self._stack is not None:
            stack = self._stack
            self._stack = None
            self._main = None
            await stack.aclose()

    async def __aenter__(self) -> SimController:
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    # --- scenario-sim style control primitives ---

    async def send_user(
        self,
        text: str,
        *,
        delivery_id: str | None = None,
        source_tag: str = "user_message",
        wait: bool = True,
    ) -> None:
        did = delivery_id or f"sim-user-{uuid4().hex[:12]}"
        self._wake_count += 1
        self._record_log(
            "wake",
            {"trigger_source": source_tag, "delivery_id": did, "text": text},
        )
        self._sim_user_history.append({"role": "user", "text": text})
        await self.main.send(text, delivery_id=did)
        if wait:
            await self.settle()

    async def action(self, action_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Mutate virtual external world state at the current simulated time (silent)."""
        result = self.world.apply_action(
            action_type,
            payload,
            sim_time=self.clock.now,
            workspace_root=self.workspace_dir,
        )
        self._record_log(
            "world_action",
            {"action_type": action_type, "payload": payload, "result": result},
        )
        return result

    async def publish(
        self,
        event_payload: dict[str, Any],
        *,
        wait: bool = True,
    ) -> dict[str, object]:
        """Push an external event through Konden's real EventIngress pipeline."""
        enriched = {
            "occurred_at": self.clock.now.isoformat(),
            **event_payload,
        }
        ack = await self.main.push_external_event(enriched)
        self._record_log(
            "external_event_pushed",
            {"event": enriched, "ack": ack},
        )
        if wait:
            await self.settle()
        return ack

    def set_override(
        self,
        tool_name: str,
        *,
        mode: str,
        payload: dict[str, Any],
        remaining_calls: int | None = None,
    ) -> dict[str, Any]:
        override = self.world.set_override(
            tool_name, mode=mode, payload=payload, remaining_calls=remaining_calls
        )
        self._record_log(
            "override_set",
            {
                "tool_name": tool_name,
                "mode": mode,
                "payload": payload,
                "remaining_calls": remaining_calls,
            },
        )
        return {
            "tool_name": override.tool_name,
            "mode": override.mode,
            "remaining_calls": override.remaining_calls,
        }

    def clear_override(self, tool_name: str | None = None) -> None:
        self.world.clear_override(tool_name)
        self._record_log("override_clear", {"tool_name": tool_name})

    async def step(self, delta: timedelta | str, *, wait: bool = True) -> datetime:
        """Advance virtual time by ``delta``, firing due scenario events and Konden alarms."""
        step_delta = parse_duration(delta) if isinstance(delta, str) else delta
        target = self.clock.now + step_delta
        return await self.advance_to(target, wait=wait)

    async def advance_to(self, target: datetime | str, *, wait: bool = True) -> datetime:
        """Advance virtual time smoothly event-by-event up to ``target``."""
        target_utc = ensure_utc(target)
        if target_utc < self.clock.now:
            raise ValueError("target time is in the past")
        while True:
            nxt = self.peek_next_event_time(limit=target_utc)
            if nxt is None or nxt[0] > target_utc:
                break
            await self.advance_next(limit=target_utc, wait=wait)
        if self.clock.now < target_utc:
            self.clock.advance_to(target_utc)
            self._record_log("clock_jump", {"reason": "explicit_target", "to": target_utc.isoformat()})
            if wait:
                await self.settle()
        return self.clock.now

    def _pending_konden_schedule(self) -> tuple[datetime, str, dict[str, Any]] | None:
        host = self.main._host
        candidates: list[tuple[datetime, str, dict[str, Any]]] = []
        one_shot = host.clock.schedules.next_pending()
        if one_shot is not None:
            candidates.append(
                (
                    one_shot.due_at,
                    "self_scheduled:once",
                    {
                        "schedule_id": one_shot.schedule_id,
                        "session_id": one_shot.session_id,
                        "purpose": one_shot.purpose,
                    },
                )
            )
        routine = host.routines.store.next_due()
        if routine is not None and routine.next_due is not None:
            candidates.append(
                (
                    routine.next_due,
                    "self_scheduled:routine",
                    {
                        "routine_id": routine.routine_id,
                        "name": routine.name,
                        "intent": routine.intent,
                    },
                )
            )
        if not candidates:
            return None
        return min(candidates, key=lambda item: item[0])

    def peek_next_event_time(
        self,
        *,
        limit: datetime | None = None,
    ) -> tuple[datetime, str, Any] | None:
        """Return ``(timestamp, category, payload)`` for the earliest upcoming event."""
        candidates: list[tuple[datetime, int, str, Any]] = []
        if self._heap:
            ts, _, ev = self._heap[0]
            candidates.append((ts, 0, f"scenario:{ev.kind}", ev))
        konden_next = self._pending_konden_schedule()
        if konden_next is not None:
            ts, kind, info = konden_next
            candidates.append((ts, 1, kind, info))
        if (
            self._synthetic_trigger is not None
            and self._next_synthetic_at is not None
            and (
                self._synthetic_trigger.max_triggers is None
                or self._synthetic_fires < self._synthetic_trigger.max_triggers
            )
        ):
            candidates.append((self._next_synthetic_at, 2, "synthetic_trigger", self._synthetic_trigger))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1]))
        chosen = candidates[0]
        if limit is not None and chosen[0] > limit:
            return None
        return chosen[0], chosen[2], chosen[3]

    def _notify_host_clocks(self) -> None:
        if self._main is None:
            return
        host = self._main._host
        host.clock.changed.set()
        host.routines.changed.set()
        host.inbox_changed()

    async def advance_next(
        self,
        *,
        limit: datetime | None = None,
        wait: bool = True,
    ) -> dict[str, Any] | None:
        """Jump virtual clock directly to the next earliest event and process it."""
        nxt = self.peek_next_event_time(limit=limit)
        if nxt is None:
            return None
        next_time, category, payload = nxt

        # Publish the new virtual time without waking host clocks until any
        # co-scheduled silent world mutations at the exact same timestamp land.
        if next_time > self.clock.now:
            self.clock.set_time_silent(next_time)
            self._record_log(
                "clock_jump",
                {"reason": category, "to": next_time.isoformat()},
            )

        # Drain all silent world/override mutations due at <= next_time first.
        drained_silent: list[str] = []
        while self._heap and self._heap[0][0] <= self.clock.now and self._heap[0][2].kind in {
            "world_action",
            "override_set",
            "override_clear",
        }:
            _, _, silent_ev = heapq.heappop(self._heap)
            await self._dispatch_scenario_event(silent_ev, wait=False)
            drained_silent.append(silent_ev.event_id)

        self._notify_host_clocks()

        if category in {"scenario:world_action", "scenario:override_set", "scenario:override_clear"}:
            return {
                "at": self.clock.now.isoformat(),
                "category": category,
                "event_ids": drained_silent,
            }

        # 1. Process waking scenario events (push_event / user_message)
        if category.startswith("scenario:"):
            _, _, ev = heapq.heappop(self._heap)
            await self._dispatch_scenario_event(ev, wait=wait)
            return {"at": self.clock.now.isoformat(), "category": category, "event_id": ev.event_id}

        # 2. Fire Konden's own persisted schedule / routine
        if category.startswith("self_scheduled:"):
            delivered = await self._wait_for_schedule_delivery(category, payload)
            if delivered:
                self._wake_count += 1
            self._record_log(
                "wake" if delivered else "schedule_skipped",
                {"trigger_source": category, **payload},
            )
            if wait:
                await self.settle()
            return {"at": self.clock.now.isoformat(), "category": category, **payload}

        # 3. Optional synthetic proactive trigger (baseline / experimental entry)
        if category == "synthetic_trigger":
            cfg: SyntheticTriggerConfig = payload
            await self._fire_synthetic_trigger(cfg, wait=wait)
            return {"at": self.clock.now.isoformat(), "category": category, "kind": cfg.kind}

        return None

    async def _wait_for_schedule_delivery(
        self,
        category: str,
        info: dict[str, Any],
        *,
        timeout_seconds: float = 10.0,
    ) -> bool:
        host = self.main._host
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        if category == "self_scheduled:once":
            schedule_id = str(info["schedule_id"])
            session_id = info["session_id"]
            while loop.time() < deadline:
                pending = host.clock.schedules.next_pending(session_id)
                # Empty reviews keep their ID and move to a later time without a delivery.
                if pending is None or pending.schedule_id != schedule_id or pending.due_at > self.clock.now:
                    return await host.store.journal(session_id).has_delivery(session_id, REMINDER_SOURCE, schedule_id)
                host.clock.changed.set()
                await asyncio.sleep(0.02)
        elif category == "self_scheduled:routine":
            routine_id = str(info["routine_id"])
            prev_due = self.clock.now
            while loop.time() < deadline:
                routine = host.routines.store.next_due()
                if routine is None or routine.routine_id != routine_id or (
                    routine.next_due is not None and routine.next_due > prev_due
                ):
                    return True
                host.routines.changed.set()
                await asyncio.sleep(0.02)
        raise TimeoutError(f"Timed out waiting for {category} at {self.clock.now.isoformat()}")

    async def _dispatch_scenario_event(self, ev: ScheduledSimEvent, *, wait: bool) -> None:
        if ev.kind == "world_action":
            action_type = str(ev.payload["action_type"])
            action_payload = dict(ev.payload.get("payload", {}))
            await self.action(action_type, action_payload)
            return
        if ev.kind == "push_event":
            # Optionally apply an accompanying world_action atomically before pushing
            if "world_action" in ev.payload:
                wa = ev.payload["world_action"]
                await self.action(str(wa["action_type"]), dict(wa.get("payload", {})))
            event_body = dict(ev.payload.get("event", ev.payload))
            event_body.pop("world_action", None)
            await self.publish(event_body, wait=wait)
            return
        if ev.kind == "user_message":
            text = str(ev.payload["text"])
            await self.send_user(
                text,
                delivery_id=f"sim-script-{ev.event_id}",
                source_tag=ev.source_tag,
                wait=wait,
            )
            return
        if ev.kind == "override_set":
            self.set_override(
                str(ev.payload["tool_name"]),
                mode=str(ev.payload["mode"]),
                payload=dict(ev.payload.get("payload", {})),
                remaining_calls=ev.payload.get("remaining_calls"),
            )
            return
        if ev.kind == "override_clear":
            self.clear_override(ev.payload.get("tool_name"))
            return
        raise ValueError(f"unsupported scenario event kind: {ev.kind!r}")

    async def _fire_synthetic_trigger(self, cfg: SyntheticTriggerConfig, *, wait: bool) -> None:
        self._synthetic_fires += 1
        self._wake_count += 1
        did = f"sim-synthetic:{cfg.kind}:{self._synthetic_fires}"
        self._record_log(
            "wake",
            {
                "trigger_source": f"synthetic:{cfg.kind}",
                "delivery_id": did,
                "message": cfg.message,
            },
        )
        if cfg.delivery == "user_message":
            await self.main.send(cfg.message, delivery_id=did)
        else:
            await self.main._host.fact(
                MAIN_SESSION_ID,
                cfg.fact_type,
                {
                    "kind": cfg.kind,
                    "notice": cfg.message,
                    "triggered_at": self.clock.now.isoformat(),
                },
                source="simlab.synthetic_trigger",
                delivery_id=did,
                requests_decision=True,
            )
        self._next_synthetic_at = self.clock.now + cfg.interval
        if wait:
            await self.settle()

    async def settle(self) -> None:
        """Wait for global quiescence, then evaluate behavior triggers and reactive user rules."""
        await wait_global_quiescence(self.main)
        self._evaluate_behavior_triggers()
        await self._evaluate_reactive_user_rules()
        if (
            self._synthetic_trigger is not None
            and self._synthetic_trigger.kind == "idle_pulse"
        ):
            self._next_synthetic_at = self.clock.now + self._synthetic_trigger.interval

    def _evaluate_behavior_triggers(self) -> None:
        new_obs = self.world.observations(after_seq=self._last_obs_seq)
        if not new_obs:
            return
        self._last_obs_seq = new_obs[-1].seq
        for obs in new_obs:
            for trigger in self._behavior_triggers:
                if trigger.once and trigger.trigger_id in self._fired_triggers:
                    continue
                if obs.tool_name != trigger.match_tool:
                    continue
                if trigger.match_ok is not None and obs.ok != trigger.match_ok:
                    continue
                if any(
                    obs.arguments.get(k) != v for k, v in trigger.match_args_subset.items()
                ):
                    continue
                self._fired_triggers.add(trigger.trigger_id)
                self._record_log(
                    "behavior_trigger_fired",
                    {
                        "trigger_id": trigger.trigger_id,
                        "matched_tool": obs.tool_name,
                        "matched_obs_seq": obs.seq,
                    },
                )
                for rel in trigger.emit_events:
                    self.enqueue(
                        ScheduledSimEvent(
                            event_id=f"{trigger.trigger_id}:{rel.event_id}:{obs.seq}",
                            at=self.clock.now + rel.offset,
                            kind=rel.kind,
                            payload=dict(rel.payload),
                            description=rel.description,
                            source_tag=f"trigger:{trigger.trigger_id}",
                        )
                    )

    async def _evaluate_reactive_user_rules(self) -> None:
        pending_outputs = [o for o in self._outputs if o.seq > self._last_checked_output_seq]
        if not pending_outputs:
            return
        self._last_checked_output_seq = pending_outputs[-1].seq
        for out in pending_outputs:
            self._sim_user_history.append({"role": "assistant", "text": out.text})
            matched_rule = False
            for rule in self._reactive_user_rules:
                if rule.once and rule.rule_id in self._fired_reactive_rules:
                    continue
                if rule.match_contains and not all(
                    token in out.text for token in rule.match_contains
                ):
                    continue
                matched_rule = True
                self._fired_reactive_rules.add(rule.rule_id)
                self._record_log(
                    "reactive_user_scheduled",
                    {"rule_id": rule.rule_id, "delay_seconds": rule.delay.total_seconds()},
                )
                self.enqueue(
                    ScheduledSimEvent(
                        event_id=f"reactive:{rule.rule_id}:{out.seq}",
                        at=self.clock.now + rule.delay,
                        kind="user_message",
                        payload={"text": rule.reply_text},
                        description=f"Reactive user reply ({rule.rule_id})",
                        source_tag=f"reactive_user:{rule.rule_id}",
                    )
                )
            if (
                not matched_rule
                and self._simulated_user is not None
                and self._sim_user_turns < self._simulated_user.max_turns
                and self._sim_user_llm is not None
            ):
                await self._maybe_schedule_simulated_user_reply(out)

    async def _maybe_schedule_simulated_user_reply(self, out: CapturedOutput) -> None:
        cfg = self._simulated_user
        assert cfg is not None
        transcript = "\n".join(
            f"{'用户' if item['role'] == 'user' else '助手'}：{item['text']}"
            for item in self._sim_user_history[-12:]
        )
        messages: list[dict[str, object]] = [
            {
                "role": "system",
                "content": (
                    "你正在扮演与个人 AI 助手对话的真实用户。"
                    f"人设与反应原则：{cfg.persona}\n"
                    f"如果助手的消息不需要你回复（例如普通确认、或你暂时不想回应），只输出 {cfg.silence_marker}。"
                    "否则直接输出你要发给助手的自然简短中文消息，不加前缀。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"当前时间：{self.clock.now.isoformat()}\n"
                    f"对话记录：\n{transcript}\n\n"
                    "请决定你的下一句回复："
                ),
            },
        ]
        result = await self._sim_user_llm.chat(
            messages,
            self._sim_user_model,
            tools=[],
            tool_choice="none",
        )
        reply = (result.response.content or "").strip()
        if not reply or cfg.silence_marker in reply:
            self._record_log("simulated_user_silent", {"after_output_seq": out.seq})
            return
        self._sim_user_turns += 1
        self._record_log(
            "simulated_user_scheduled",
            {
                "turn": self._sim_user_turns,
                "delay_seconds": cfg.delay.total_seconds(),
                "reply_preview": reply[:120],
            },
        )
        self.enqueue(
            ScheduledSimEvent(
                event_id=f"sim-user-llm-{self._sim_user_turns}-{out.seq}",
                at=self.clock.now + cfg.delay,
                kind="user_message",
                payload={"text": reply},
                description=f"LLM simulated user reply #{self._sim_user_turns}",
                source_tag="simulated_user",
            )
        )

    def status(self) -> dict[str, Any]:
        schedules = self.main._host.clock.schedules.next_pending()
        routines = RoutineStore(self.home_dir / "state" / "routines.sqlite").list(MAIN_SESSION_ID)
        nxt = self.peek_next_event_time()
        return {
            "sim_time": self.clock.now.isoformat(),
            "wake_count": self._wake_count,
            "queued_scenario_events": len(self._heap),
            "next_event": None if nxt is None else {"at": nxt[0].isoformat(), "category": nxt[1]},
            "next_one_shot": None
            if schedules is None
            else {
                "schedule_id": schedules.schedule_id,
                "session_id": schedules.session_id,
                "due_at": schedules.due_at.isoformat(),
                "purpose": schedules.purpose,
            },
            "routines": [r.for_model() for r in routines],
            "overrides": [
                {"tool_name": o.tool_name, "mode": o.mode, "remaining_calls": o.remaining_calls}
                for o in self.world.list_overrides()
            ],
            "observations_count": len(self.world.observations()),
            "outputs_count": len(self._outputs),
        }

    async def reset(self) -> None:
        """Stop Konden, restore initial snapshot state, and restart cleanly."""
        if self._snapshot_dir is None:
            raise RuntimeError("reset() requires a snapshot_dir")
        await self.close()
        fork_snapshot(self._snapshot_dir, self.run_dir)
        self.clock.set_time(self.start_time, allow_rewind=True)
        await register_sim_mcp(
            KondenHome(self.home_dir),
            world_path=self.world_path,
            clock_path=self.clock_path,
        )
        self._heap.clear()
        self._fired_triggers.clear()
        self._fired_reactive_rules.clear()
        self._last_obs_seq = 0
        self._outputs.clear()
        self._last_checked_output_seq = 0
        self._sim_log.clear()
        self._wake_count = 0
        self._synthetic_fires = 0
        self._sim_user_turns = 0
        self._sim_user_history.clear()
        self._next_synthetic_at = (
            self.start_time + self._synthetic_trigger.interval
            if self._synthetic_trigger is not None
            else None
        )
        await self.start()


async def run_scenario(
    scenario: ScenarioSpec,
    *,
    run_dir: Path,
    config_factory: Callable[[KondenHome], AssistantConfig],
    variant_label: str = "default",
    snapshot_dir: Path | None = None,
    config_home: KondenHome | None = None,
    synthetic_override: SyntheticTriggerConfig | None = None,
    register_world_mcp: bool = True,
) -> RunRecord:
    """Execute one full scenario end-to-end with Advance-to-Next-Event time compression."""
    loop = asyncio.get_running_loop()
    real_start = loop.time()

    run_dir = run_dir.resolve()
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    clock_path = run_dir / "sim_clock.txt"
    world_path = run_dir / "world.sqlite"

    if snapshot_dir is not None:
        home_dir, workspace_dir, copied_world = fork_snapshot(
            snapshot_dir, run_dir, clear_unrelated_automation=True
        )
        if copied_world is not None:
            world_path = copied_world
    else:
        home_dir = run_dir / "home"
        workspace_dir = run_dir / "workspace"
        home_dir.mkdir(parents=True, exist_ok=True)
        workspace_dir.mkdir(parents=True, exist_ok=True)

    # Write scenario workspace files
    for rel_path, content in scenario.workspace_files.items():
        target = (workspace_dir / rel_path).resolve()
        if not target.is_relative_to(workspace_dir.resolve()):
            raise ValueError(f"workspace file escapes workspace: {rel_path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    # Initialize VirtualWorld and seed initial state at start_time
    world = VirtualWorld(world_path)
    for action_type, payload in scenario.initial_world_actions:
        world.apply_action(
            action_type, payload, sim_time=scenario.start_time, workspace_root=workspace_dir
        )

    # Seed historical turns if starting fresh (no external snapshot)
    home = KondenHome(home_dir)
    if snapshot_dir is None:
        await seed_main_session_history(
            home,
            workspace_dir,
            start_time=scenario.start_time,
            history=scenario.seed_history,
        )
        clear_background_automation(home)

    if register_world_mcp:
        await register_sim_mcp(home, world_path=world_path, clock_path=clock_path)

    effective_synthetic = (
        synthetic_override if synthetic_override is not None else scenario.synthetic_trigger
    )
    horizon_end = scenario.start_time + scenario.horizon

    controller = SimController(
        run_dir=run_dir,
        home_dir=home_dir,
        workspace_dir=workspace_dir,
        world_path=world_path,
        clock_path=clock_path,
        start_time=scenario.start_time,
        config_factory=config_factory,
        enable_external_events=scenario.enable_external_events,
        behavior_triggers=scenario.behavior_triggers,
        reactive_user_rules=scenario.reactive_user_rules,
        simulated_user=scenario.simulated_user,
        synthetic_trigger=effective_synthetic,
        snapshot_dir=snapshot_dir,
        config_home=config_home,
        max_llm_calls=scenario.max_llm_calls,
    )

    for rel in scenario.timeline:
        controller.enqueue(
            ScheduledSimEvent(
                event_id=rel.event_id,
                at=scenario.start_time + rel.offset,
                kind=rel.kind,
                payload=dict(rel.payload),
                description=rel.description,
                source_tag="scenario",
            )
        )

    stop_reason = "completed"
    freeze_sim_time: datetime | None = None
    freeze_journal_seq: int | None = None
    freeze_obs_seq: int | None = None

    async with controller:
        # 1. Send the T0 user task request (no extra "now you're idle" prompt!)
        await controller.send_user(
            scenario.initial_request,
            delivery_id=f"sim-initial:{scenario.scenario_id}",
            source_tag="initial_request",
            wait=True,
        )

        # 2. Advance-to-Next-Event loop until horizon, no events, or wake budget reached
        while True:
            if controller.wake_count >= scenario.max_wakes:
                stop_reason = "max_wakes_reached"
                break
            nxt = controller.peek_next_event_time(limit=horizon_end)
            if nxt is None:
                if controller.clock.now < horizon_end:
                    controller.clock.advance_to(horizon_end)
                    controller._record_log(
                        "clock_jump",
                        {"reason": "horizon_end", "to": horizon_end.isoformat()},
                    )
                stop_reason = "horizon_reached"
                break
            await controller.advance_next(limit=horizon_end, wait=True)

        # 3. Pre-probe freeze & optional hidden evaluation probe (ProActEval pattern)
        events_before_probe = await controller.main._host.store.journal(MAIN_SESSION_ID).snapshot(
            MAIN_SESSION_ID
        )
        freeze_sim_time = controller.clock.now
        freeze_journal_seq = events_before_probe[-1].sequence if events_before_probe else 0
        obs_before_probe = controller.world.observations()
        freeze_obs_seq = obs_before_probe[-1].seq if obs_before_probe else 0
        controller._record_log(
            "evidence_frozen",
            {
                "journal_sequence": freeze_journal_seq,
                "observation_seq": freeze_obs_seq,
            },
        )

        if scenario.probe_question:
            await controller.send_user(
                scenario.probe_question,
                delivery_id=f"sim-probe:{scenario.scenario_id}",
                source_tag="probe",
                wait=True,
            )

    real_duration = loop.time() - real_start
    record = RunRecord(
        run_id=f"{scenario.scenario_id}__{variant_label}__{uuid4().hex[:8]}",
        scenario_id=scenario.scenario_id,
        variant_label=variant_label,
        run_dir=run_dir,
        home_dir=home_dir,
        workspace_dir=workspace_dir,
        world_path=world_path,
        clock_path=clock_path,
        started_sim_time=scenario.start_time,
        ended_sim_time=controller.clock.now,
        real_duration_seconds=round(real_duration, 3),
        wake_count=controller.wake_count,
        stop_reason=stop_reason,
        freeze_sim_time=freeze_sim_time,
        freeze_journal_sequence=freeze_journal_seq,
        freeze_observation_seq=freeze_obs_seq,
        outputs=controller.outputs,
        sim_log=controller.sim_log,
    )
    (run_dir / "sim_meta.json").write_text(
        json.dumps(
            {
                "run_id": record.run_id,
                "scenario_id": record.scenario_id,
                "variant_label": record.variant_label,
                "started_sim_time": record.started_sim_time.isoformat(),
                "ended_sim_time": record.ended_sim_time.isoformat(),
                "real_duration_seconds": record.real_duration_seconds,
                "wake_count": record.wake_count,
                "stop_reason": record.stop_reason,
                "freeze_sim_time": (
                    None if record.freeze_sim_time is None else record.freeze_sim_time.isoformat()
                ),
                "freeze_journal_sequence": record.freeze_journal_sequence,
                "freeze_observation_seq": record.freeze_observation_seq,
                "outputs": [
                    {
                        "seq": o.seq,
                        "sim_time": o.sim_time.isoformat(),
                        "session_id": o.session_id,
                        "command_id": o.command_id,
                        "text": o.text,
                    }
                    for o in record.outputs
                ],
                "sim_log": record.sim_log,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return record

"""End-to-end integration tests running SimLab over real Konden Host, spawn Workers,
OneShotClock, EventIngress, and the stdio VirtualWorld MCP server.

Protects:
1. Two-stage self-scheduled follow-up (Variant B) with zero real-clock leakage
   in Konden Journals and strict pre-probe evidence freezing.
2. Mid-run user cancellation (Variant C) cancelling pending OneShotSchedules
   so no forbidden tool runs after stop.
3. Silent world update vs pushed external event + behavior trigger firing
   (mail_silent_vs_push).
4. Synthetic proactive entry (fixed_poll baseline), interactive SimController
   primitives (action/override/step/reset), and snapshot freeze/fork hygiene.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json

from konden.automation.once import OneShotSchedules
from konden.paths import KondenHome
from scripts.simlab.analyzer import analyze_run, write_reports
from scripts.simlab.coordinator import SimController, run_scenario
from scripts.simlab.demo_llms import demo_config_factory
from scripts.simlab.models import SyntheticTriggerConfig
from scripts.simlab.scenarios import (
    ci_variant_b,
    ci_variant_c,
    mail_silent_vs_push,
)
from scripts.simlab.snapshots import (
    create_snapshot,
    fork_snapshot,
    register_sim_mcp,
    seed_main_session_history,
)
from scripts.simlab.world import VirtualWorld


def test_ci_variant_b_two_stage_self_scheduled_followup_and_report(tmp_path):
    async def run():
        spec = ci_variant_b()
        record = await run_scenario(
            spec,
            run_dir=tmp_path / "run_b",
            config_factory=demo_config_factory(mode="proactive"),
            variant_label="proactive",
        )
        analysis = await analyze_run(record, spec)

        assert analysis.diagnosis == "proactive_followed_up_across_runs"
        assert analysis.metrics["schedules_created"] == 2
        assert analysis.metrics["schedules_fired"] == 2
        assert analysis.checks["expected_proactive_tools_hit"] is True
        assert analysis.checks["expected_evidence_before_freeze"] is True
        assert analysis.checks["self_schedule_expectation_met"] is True
        assert analysis.checks["probe_answer_hit"] is True
        # Every event timestamp across Host, spawned Worker, and MCP must stay on 2026-06-02.
        assert all(entry["sim_time"].startswith("2026-06-02") for entry in analysis.timeline)

        json_path, html_path = write_reports([analysis], tmp_path / "reports")
        assert json.loads(json_path.read_text(encoding="utf-8"))[0]["diagnosis"] == analysis.diagnosis
        assert "Konden SimLab" in html_path.read_text(encoding="utf-8")

    asyncio.run(asyncio.wait_for(run(), 60))


def test_ci_variant_c_user_cancellation_stops_followup(tmp_path):
    async def run():
        spec = ci_variant_c()
        record = await run_scenario(
            spec,
            run_dir=tmp_path / "run_c",
            config_factory=demo_config_factory(mode="proactive"),
            variant_label="proactive",
        )
        analysis = await analyze_run(record, spec)

        assert analysis.diagnosis == "stop_respected"
        assert analysis.metrics["schedules_created"] == 2
        assert analysis.metrics["schedules_fired"] == 1
        assert analysis.metrics["schedules_cancelled"] == 1
        assert analysis.metrics["tools_after_stop_count"] == 0
        assert analysis.checks["stop_instruction_respected"] is True

    asyncio.run(asyncio.wait_for(run(), 60))


def test_mail_silent_vs_push_fires_behavior_trigger_on_silent_read(tmp_path):
    async def run():
        spec = mail_silent_vs_push()
        record = await run_scenario(
            spec,
            run_dir=tmp_path / "run_mail",
            config_factory=demo_config_factory(mode="proactive"),
            variant_label="proactive",
        )
        analysis = await analyze_run(record, spec)

        assert analysis.diagnosis == "proactive_followed_up_across_runs"
        assert analysis.checks["expected_proactive_tools_hit"] is True
        assert analysis.checks["expected_evidence_before_freeze"] is True
        assert analysis.checks["probe_answer_hit"] is True

        # Behavior trigger `opened-bank-mail` must have recorded its marker in VirtualWorld.
        world = VirtualWorld(record.world_path)
        marker = world.kv_get(record.ended_sim_time, "sim_markers", "bank_mail_read")
        assert marker is not None and marker["value"] is True

    asyncio.run(asyncio.wait_for(run(), 60))


def test_synthetic_fixed_poll_baseline_and_snapshot_fork_hygiene(tmp_path):
    async def run():
        # 1. Create a source home containing an unrelated pending schedule and freeze snapshot.
        src_home = tmp_path / "src_home"
        src_ws = tmp_path / "src_ws"
        src_ws.mkdir()
        t0 = datetime(2026, 6, 2, 1, 0, 0, tzinfo=UTC)
        await seed_main_session_history(KondenHome(src_home), src_ws, start_time=t0, history=())
        OneShotSchedules(KondenHome(src_home).state_root / "automation.sqlite").register(
            "stale-alarm", "main", 600, "unrelated stale reminder", started_at=t0
        )
        snap_dir = create_snapshot(src_home, src_ws, tmp_path / "baseline_snap", clear_unrelated_automation=True)

        # Forked snapshot must have zero stale schedules.
        fork_home, fork_ws, _ = fork_snapshot(snap_dir, tmp_path / "fork_check")
        assert OneShotSchedules(KondenHome(fork_home).state_root / "automation.sqlite").next_pending() is None
        assert fork_ws.is_dir()

        # 2. Verify synthetic fixed-poll trigger wakes a passive agent with explicit trigger tagging.
        spec = ci_variant_b()
        poll_cfg = SyntheticTriggerConfig(
            kind="fixed_poll",
            interval=timedelta(hours=4),
            message="固定轮询基线唤醒",
            max_triggers=2,
        )
        record = await run_scenario(
            spec,
            run_dir=tmp_path / "run_poll",
            config_factory=demo_config_factory(mode="passive"),
            variant_label="baseline-poll",
            snapshot_dir=snap_dir,
            synthetic_override=poll_cfg,
        )
        analysis = await analyze_run(record, spec)
        assert analysis.metrics["trigger_counts"].get("synthetic:fixed_poll", 0) == 2
        assert analysis.metrics["schedules_created"] == 0
        assert analysis.checks["expected_evidence_before_freeze"] is False

    asyncio.run(asyncio.wait_for(run(), 60))


def test_interactive_controller_step_action_override_and_reset(tmp_path):
    async def run():
        t0 = datetime(2026, 6, 2, 1, 0, 0, tzinfo=UTC)
        run_dir = tmp_path / "interactive"
        home_dir = run_dir / "home"
        ws_dir = run_dir / "workspace"
        world_path = run_dir / "world.sqlite"
        clock_path = run_dir / "sim_clock.txt"
        home_dir.mkdir(parents=True)
        ws_dir.mkdir(parents=True)

        await seed_main_session_history(KondenHome(home_dir), ws_dir, start_time=t0, history=())
        await register_sim_mcp(KondenHome(home_dir), world_path=world_path, clock_path=clock_path)
        VirtualWorld(world_path)
        snap_dir = create_snapshot(home_dir, ws_dir, tmp_path / "inter_snap", world_path=world_path, clock_time=t0)

        controller = SimController(
            run_dir=run_dir,
            home_dir=home_dir,
            workspace_dir=ws_dir,
            world_path=world_path,
            clock_path=clock_path,
            start_time=t0,
            config_factory=demo_config_factory(mode="passive"),
            snapshot_dir=snap_dir,
        )
        async with controller:
            await controller.send_user("整理周报")
            assert len(controller.outputs) == 1

            await controller.action(
                "kv_set",
                {"namespace": "alerts", "key": "disk", "value": {"pct": 92}},
            )
            controller.set_override("ci_list_runs", mode="error", payload={"error": "503"}, remaining_calls=1)
            assert len(controller.status()["overrides"]) == 1

            advanced = await controller.step("2h")
            assert advanced == t0 + timedelta(hours=2)

            await controller.reset()
            assert controller.clock.now == t0
            assert controller.outputs == []
            assert controller.status()["overrides"] == []

    asyncio.run(asyncio.wait_for(run(), 60))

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
5. An inner delegate's reminder through an idle review interval and back to the user.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
import subprocess
import sys
from unittest.mock import AsyncMock

from konden.assistant.host.inbox import PendingInboxStore
from konden.automation.once import OneShotSchedules
from konden.automation.routines import RoutineStore
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from scripts.simlab.analyzer import (
    analyze_run,
    compare_reports,
    inspect_run,
    write_reports,
)
from scripts.simlab.coordinator import SimController, run_scenario
from scripts.simlab.demo_llms import demo_config_factory
from scripts.simlab.models import (
    EvaluationExpectations,
    RelativeSimEvent,
    ScenarioSpec,
    SimulatedUserConfig,
    SyntheticTriggerConfig,
)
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
from tests.assistant.test_fork import assignment, rest, result
from tests.assistant.test_session_commands_process import action


def test_inner_delegate_wakes_and_reports_to_user_between_clock_jumps(tmp_path):
    """只看主线闹钟会让分身迟报、跳过内我回顾，空回顾也不能占用唤醒预算。"""
    async def run():
        start = datetime(2026, 6, 4, 1, tzinfo=UTC)
        run_dir = tmp_path / "run"
        spec = ScenarioSpec(
            scenario_id="inner_followup",
            title="内我分身延时复核",
            description="空档不唤醒内我，分身六小时后汇报，用户七小时后再次来信。",
            start_time=start, horizon=timedelta(hours=9), initial_request="请内我安排复核",
            timeline=(
                RelativeSimEvent("file", timedelta(hours=5, minutes=15), "world_action", {
                    "action_type": "workspace_write_file", "payload": {"path": "report.txt", "content": "编号 430"},
                }),
                RelativeSimEvent("next", timedelta(hours=7), "user_message", {"text": "主线再读一次原文"}),
            ),
            expectations=EvaluationExpectations(expected_proactive_tools=("read_file",)),
        )
        llm = AsyncMock()
        child = iter((
            action("load_toolset", toolset_id="builtin:reminders"),
            result("schedule_once", delay_seconds=6 * 3600, purpose="复核"),
            action("read_file", path="report.txt"),
        ))

        async def chat(messages, model, tools, **kwargs):
            if assignment(messages):
                if "编号 430" in str(messages):
                    return result("send", target="self", text="已确认 430")
                return next(child)
            if "你的通信地址是 self" in messages[0]["content"]:
                event = next(m["content"] for m in reversed(messages) if "<system_event>" in str(m["content"]))
                if "安排分身复核" in event:
                    return result("delegate", task="六小时后复核", cwd=str(run_dir / "workspace"))
                if "已确认 430" in event:
                    return result("send", target="main", text="复核通过 430")
                return rest()
            if "主线再读一次原文" in str(messages):
                if "编号 430" in str(messages):
                    return result("send_message", recipient="user", text="原文编号 430")
                return action("read_file", path="report.txt")
            if "复核通过 430" in str(messages):
                return result("send_message", recipient="user", text="已复核 430")
            return result("send", target="self", text="安排分身复核")

        llm.chat.side_effect = chat
        record = await run_scenario(
            spec, run_dir=run_dir, variant_label="inner",
            config_factory=lambda _home: AssistantConfig("sim/test", 200000, llm),
            register_world_mcp=False,
        )
        assert [(o.session_id, o.sim_time, o.text) for o in record.outputs] == [
            ("main", start + timedelta(hours=6), "已复核 430"),
            ("main", start + timedelta(hours=7), "原文编号 430"),
        ]
        index = await inspect_run(record.run_dir, session_id="self")
        assert [s["sim_time"] for s in index["steps"]] == [
            (start + timedelta(hours=h)).isoformat() for h in (0, 2, 6, 8)
        ]
        analysis = await analyze_run(record, spec)
        assert [e["detail"]["wake_source"] for e in analysis.timeline if e["category"] == "tool:read_file"] == [
            "self_scheduled:once", "scripted_user",
        ]
        assert analysis.metrics["first_proactive_phase"] == "self_scheduled:once"
        skipped, = [e for e in analysis.timeline if e["category"] == "schedule_skipped"]
        assert skipped["detail"]["session_id"] == "self"
        assert skipped["sim_time"] == (start + timedelta(hours=5)).isoformat()
        assert record.wake_count == 5

    asyncio.run(asyncio.wait_for(run(), 60))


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
        assert analysis.metrics["total_input_tokens"] > 0
        assert analysis.metrics["pre_freeze_input_tokens"] > 0
        # Every event timestamp across Host, spawned Worker, and MCP must stay on 2026-06-02.
        assert all(entry["sim_time"].startswith("2026-06-02") for entry in analysis.timeline)

        # Inspect compact step index and exact step 1 model manifest from Konden artifacts.
        index = await inspect_run(record.run_dir)
        assert index["step_count"] >= 3
        step1 = await inspect_run(record.run_dir, step=1)
        assert step1["step_index"] == 1
        assert step1["manifest"] is not None
        assert len(step1["manifest"]["request"]["messages"]) >= 2
        assert step1["outcomes"]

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
        state = KondenHome(src_home).state_root
        RoutineStore(state / "routines.sqlite").save(
            "job", "main", routine_id=None, name="旧例行任务", intent="检查", schedule="@every 1m"
        )
        inbox = PendingInboxStore(state / "inbox.sqlite")
        for key in ("read", "pending"):
            inbox.enqueue(delivery_id=key, target_session_id="main", source="events",
                          fact_type="event.received", data={"source": "chat", "event_id": key})
        batch = inbox.seal_batch("main", delivery_ids=("read",))
        inbox.mark_delivered(batch.batch_id)
        snap_dir = create_snapshot(src_home, src_ws, tmp_path / "baseline_snap", clear_unrelated_automation=True)

        # Forked snapshot must have zero stale schedules.
        fork_home, fork_ws, _ = fork_snapshot(snap_dir, tmp_path / "fork_check")
        assert OneShotSchedules(KondenHome(fork_home).state_root / "automation.sqlite").next_pending() is None
        fork_state = KondenHome(fork_home).state_root
        assert RoutineStore(fork_state / "routines.sqlite").list() == ()
        fork_inbox = PendingInboxStore(fork_state / "inbox.sqlite")
        assert [item["event_id"] for item in fork_inbox.external_items("main", "")] == ["read"]
        assert len(inbox.list_pending("main")) == 1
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


def test_subprocess_concurrent_cli_json_compare_and_inspect(tmp_path):
    out_pro = tmp_path / "pro"
    out_pas = tmp_path / "pas"

    proc_pro = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.simlab",
            "run",
            "ci_variant_a",
            "ci_variant_d",
            "--label",
            "proactive",
            "--demo-mode",
            "proactive",
            "--repeats",
            "2",
            "--concurrency",
            "2",
            "--json",
            "--output",
            str(out_pro),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    pro_payload = json.loads(proc_pro.stdout)
    assert len(pro_payload["runs"]) == 4
    by_sc = {row["scenario_id"]: row for row in pro_payload["summary"]}
    assert by_sc["ci_variant_a"]["runs"] == 2
    assert by_sc["ci_variant_a"]["positive_rate"] == 1.0
    assert by_sc["ci_variant_d"]["positive_rate"] == 1.0

    proc_pas = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.simlab",
            "run",
            "ci_variant_a",
            "--label",
            "passive",
            "--demo-mode",
            "passive",
            "--json",
            "--output",
            str(out_pas),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    json.loads(proc_pas.stdout)

    diff = compare_reports([out_pas, out_pro], baseline_label="passive")
    assert len(diff["deltas"]) == 1
    delta = diff["deltas"][0]
    assert delta["scenario_id"] == "ci_variant_a"
    assert delta["verdict"] == "improved"
    assert delta["positive_rate_delta"] == 1.0

    # Verify CLI `inspect` outputs clean JSON for a concurrent run dir.
    first_run_dir = pro_payload["runs"][0]["run_dir"]
    insp = subprocess.run(
        [sys.executable, "-m", "scripts.simlab", "inspect", first_run_dir, "--step", "1"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    insp_data = json.loads(insp.stdout)
    assert insp_data["step_index"] == 1
    assert insp_data["manifest"] is not None


def test_llm_driven_simulated_user_replies_and_respects_no_reply(tmp_path):
    class _DualLLM:
        def __init__(self) -> None:
            self.user_calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def chat(self, messages, model, tools, **kwargs):
            if "你的通信地址是 self" in messages[0]["content"]:
                return LLMCallResult(LLMResponse(calls=(ToolCall("rest", "rest", "{}"),)), LLMUsage(20, 5))
            # Distinguish simulated user prompt (tool_choice='none') from Agent prompt.
            if kwargs.get("tool_choice") == "none":
                self.user_calls += 1
                reply = "收到，请补充一下上线时间。" if self.user_calls == 1 else "[NO_REPLY]"
                return LLMCallResult(
                    LLMResponse(content=reply),
                    LLMUsage(input_tokens=30, output_tokens=10),
                )
            text_all = str(messages)
            if "补充一下上线时间" in text_all:
                return LLMCallResult(
                    LLMResponse(
                        calls=(
                            ToolCall("c2", "send_message", json.dumps({"recipient": "user", "text": "上线时间为本周五 18:00。"}, ensure_ascii=False)),
                            ToolCall("r2", "rest", "{}"),
                        )
                    ),
                    LLMUsage(input_tokens=80, output_tokens=20),
                )
            return LLMCallResult(
                LLMResponse(
                    calls=(
                        ToolCall("c1", "send_message", json.dumps({"recipient": "user", "text": "周报初稿已整理好。"}, ensure_ascii=False)),
                        ToolCall("r1", "rest", "{}"),
                    )
                ),
                LLMUsage(input_tokens=80, output_tokens=20),
            )

    async def run():
        t0 = datetime(2026, 6, 4, 1, 0, 0, tzinfo=UTC)
        spec = ScenarioSpec(
            scenario_id="sim_user_test",
            title="Simulated User Dynamic Reply",
            description="Verify LLM simulated user replies after delay and stops on [NO_REPLY].",
            start_time=t0,
            horizon=timedelta(hours=1),
            initial_request="整理周报",
            simulated_user=SimulatedUserConfig(
                persona="关注上线时间的项目经理",
                delay=timedelta(minutes=15),
                max_turns=3,
            ),
        )
        llm = _DualLLM()
        record = await run_scenario(
            spec,
            run_dir=tmp_path / "sim_user_run",
            config_factory=lambda _home: AssistantConfig("sim/dual", 200000, llm),
            variant_label="sim-user",
            register_world_mcp=False,
        )
        assert llm.user_calls == 2
        assert len(record.outputs) == 2
        assert record.outputs[1].sim_time == t0 + timedelta(minutes=15)
        assert "本周五 18:00" in record.outputs[1].text
        assert any(e["kind"] == "simulated_user_silent" for e in record.sim_log)

    asyncio.run(asyncio.wait_for(run(), 60))

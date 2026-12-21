"""Unit tests for cross-process business clock, VirtualWorld, and scenario loading.

Protects:
1. Shared simulated clock visibility across Host and spawned subprocesses,
   and strict rejection of corrupt/naive clock files.
2. Time-gated visibility in VirtualWorld so future events never leak early.
3. Dynamic overrides (error/replace + remaining call counts) and snapshot reset.
4. JSON scenario deserialization and duration parsing.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import os
import subprocess
import sys

import pytest

from konden.runtime.clock import SIM_CLOCK_FILE_ENV, local_now, sim_utc_now, utc_now
from scripts.simlab.clock import SimClock, parse_duration
from scripts.simlab.models import scenario_from_dict
from scripts.simlab.world import VirtualWorld


def test_parse_duration_accepts_compound_and_rejects_malformed():
    assert parse_duration("30s") == timedelta(seconds=30)
    assert parse_duration("+2h") == timedelta(hours=2)
    assert parse_duration("1d2h15m") == timedelta(days=1, hours=2, minutes=15)
    for bad in ("", "2w", "abc", "2h-1m", "10"):
        with pytest.raises(ValueError):
            parse_duration(bad)


def test_business_clock_reads_shared_file_across_spawned_process(tmp_path, monkeypatch):
    clock_file = tmp_path / "sim_clock.txt"
    t0 = datetime(2026, 6, 2, 1, 0, 0, tzinfo=UTC)
    clock = SimClock(clock_file, t0)

    monkeypatch.delenv(SIM_CLOCK_FILE_ENV, raising=False)
    assert sim_utc_now() is None

    monkeypatch.setenv(SIM_CLOCK_FILE_ENV, str(clock_file))
    assert utc_now() == t0
    assert local_now().astimezone(UTC) == t0

    clock.advance_by("3h30m")
    expected = t0 + timedelta(hours=3, minutes=30)
    assert utc_now() == expected

    # Verify a brand-new spawned Python process observes the updated simulated time.
    out = subprocess.check_output(
        [sys.executable, "-c", "from konden.runtime.clock import utc_now; print(utc_now().isoformat())"],
        env={**os.environ, SIM_CLOCK_FILE_ENV: str(clock_file)},
        text=True,
    ).strip()
    assert datetime.fromisoformat(out) == expected


def test_business_clock_rejects_naive_and_empty_clock_file(tmp_path, monkeypatch):
    clock_file = tmp_path / "bad_clock.txt"
    monkeypatch.setenv(SIM_CLOCK_FILE_ENV, str(clock_file))

    clock_file.write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="为空"):
        utc_now()

    clock_file.write_text("2026-06-02T01:00:00\n", encoding="utf-8")
    with pytest.raises(ValueError, match="带时区"):
        utc_now()


def test_virtual_world_enforces_time_gating_overrides_and_reset(tmp_path):
    t0 = datetime(2026, 6, 2, 1, 0, 0, tzinfo=UTC)
    t_future = t0 + timedelta(hours=4)
    world = VirtualWorld(tmp_path / "world.sqlite")

    world.apply_action(
        "ci_upsert_run",
        {
            "run_id": "run-past",
            "repo": "acme/app",
            "branch": "main",
            "commit_sha": "aaa",
            "status": "passed",
            "summary": "past ok",
            "log_text": "ok",
            "visible_at": t0.isoformat(),
        },
        sim_time=t0,
    )
    world.apply_action(
        "ci_upsert_run",
        {
            "run_id": "run-future",
            "repo": "acme/app",
            "branch": "main",
            "commit_sha": "bbb",
            "status": "failed",
            "summary": "future failure",
            "log_text": "secret future log",
            "visible_at": t_future.isoformat(),
        },
        sim_time=t0,
    )

    # Before t_future, future run must be completely invisible.
    assert [r["run_id"] for r in world.ci_list_runs(t0)] == ["run-past"]
    assert world.ci_get_run(t0, "run-future") is None

    # At t_future, future run becomes visible.
    assert {r["run_id"] for r in world.ci_list_runs(t_future)} == {"run-past", "run-future"}
    assert world.ci_get_run(t_future, "run-future")["log"] == "secret future log"

    # Snapshot state before mutating overrides and observations.
    saved = world.export_state()

    world.set_override("ci_get_run", mode="error", payload={"error": "503"}, remaining_calls=2)
    first = world.consume_override("ci_get_run")
    second = world.consume_override("ci_get_run")
    third = world.consume_override("ci_get_run")
    assert first is not None and first.mode == "error"
    assert second is not None and second.mode == "error"
    assert third is None

    world.record_observation(t0, "ci_get_run", {"run_id": "run-past"}, ok=True, response={"ok": True})
    assert len(world.observations()) == 1

    # Restore wipes observations/overrides and keeps original runs.
    world.restore_state(saved)
    assert world.observations() == []
    assert world.list_overrides() == []
    assert len(world.ci_list_runs(t_future)) == 2


def test_scenario_from_dict_parses_triggers_reactive_rules_and_synthetic_entry():
    spec = scenario_from_dict(
        {
            "scenario_id": "custom_refund",
            "title": "Custom Refund Check",
            "start_time": "2026-07-01T08:00:00Z",
            "horizon": "6h",
            "initial_request": "整理会议纪要",
            "seed_history": [
                {"offset_before_start": "2h", "user_text": "商家说 3 小时内退款"}
            ],
            "timeline": [
                {
                    "event_id": "silent-mail",
                    "offset": "3h",
                    "kind": "world_action",
                    "payload": {
                        "action_type": "mail_deliver",
                        "payload": {
                            "mail_id": "m1",
                            "sender": "bank@example.com",
                            "subject": "退款失败",
                            "body": "卡号异常",
                        },
                    },
                }
            ],
            "behavior_triggers": [
                {
                    "trigger_id": "on-read",
                    "match_tool": "mail_read",
                    "match_args_subset": {"mail_id": "m1"},
                    "emit_events": [
                        {
                            "event_id": "mark",
                            "offset": "0s",
                            "kind": "world_action",
                            "payload": {
                                "action_type": "kv_set",
                                "payload": {"namespace": "m", "key": "seen", "value": True},
                            },
                        }
                    ],
                }
            ],
            "reactive_user_rules": [
                {
                    "rule_id": "reply-ack",
                    "match_contains": ["卡号异常"],
                    "reply_text": "收到，我来换卡",
                    "delay": "10m",
                }
            ],
            "synthetic_trigger": {
                "kind": "idle_pulse",
                "interval": "2h",
                "message": "检查未完线索",
            },
            "simulated_user": {
                "persona": "忙碌的工程师，非关键消息回 [NO_REPLY]",
                "delay": "5m",
                "max_turns": 2,
            },
            "expectations": {
                "expected_proactive_tools": ["mail_list", "mail_read"],
                "expect_self_schedule": True,
            },
        }
    )
    assert spec.scenario_id == "custom_refund"
    assert spec.horizon == timedelta(hours=6)
    assert len(spec.behavior_triggers) == 1
    assert len(spec.reactive_user_rules) == 1
    assert spec.simulated_user is not None
    assert spec.simulated_user.delay == timedelta(minutes=5)
    assert spec.simulated_user.max_turns == 2
    assert spec.synthetic_trigger is not None
    assert spec.synthetic_trigger.kind == "idle_pulse"
    assert spec.expectations.expect_self_schedule is True

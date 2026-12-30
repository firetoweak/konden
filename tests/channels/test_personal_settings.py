from pathlib import Path
import sys
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from konden.assistant.clarification import SCHEDULE_PREFIX
from konden.assistant.memory import INITIAL_SOUL, UpdateMemory
from konden.assistant.personal_memory import personal_memory_store
from konden.automation.once import OneShotSchedules
from konden.automation.routines import ACTIVE, PAUSED_BY_USER, RoutineStore
from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.external_execution.registry import (
    ExternalAgent,
    ExternalAgentRegistry,
    ExternalAgents,
)
from konden.paths import KondenHome

pytestmark = pytest.mark.usefixtures("manual_self")


def test_plans_and_memory_support_user_edits_and_keep_boundaries(tmp_path):
    """Ensure users can directly edit/pause/delete any main routine and edit memory with version checks."""
    home = KondenHome(tmp_path)
    app = create_app(home, AssistantConfig("openai/test", 50000, AsyncMock()), tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"}) as client:
        reminders = OneShotSchedules(home.state_root / "automation.sqlite")
        for ref in ("later", "earlier", SCHEDULE_PREFIX + "answer"):
            reminders.register(ref, "main", 600 if ref == "later" else 300, ref)
        reminders.register("other", "main/child", 900, "private")
        reminders.register("review", "self", 300, "回顾")
        routines = RoutineStore(home.state_root / "routines.sqlite")
        routines.save("weekly", "main", routine_id=None, name="周报", intent="整理", schedule="@every 7d")
        plans = client.get("/api/plans").json()
        assert [r["id"] for r in plans["reminders"]] == ["earlier", "later"]
        assert [r["name"] for r in plans["routines"]] == ["周报"]

        def change(kind, identity, action):
            return client.post("/api/plans", json={"kind": kind, "identity": identity, "action": action})

        for ref in ("other", "review", SCHEDULE_PREFIX + "answer"):
            assert change("reminder", ref, "cancel").status_code == 409
        assert change("reminder", "later", "cancel").json()["reminders"] == plans["reminders"][:1]
        identity = plans["routines"][0]["routine_id"]
        edited = client.post("/api/plans/routine", json={
            "routine_id": identity, "name": "整理周报", "intent": "汇总本周进度", "schedule": "0 17 * * 5",
        })
        assert edited.status_code == 200
        assert edited.json()["routines"][0]["schedule"] == "0 17 * * 5"
        minute = client.post("/api/plans/routine", json={
            "routine_id": identity, "name": "整理周报", "intent": "汇总本周进度", "schedule": "@every 1m",
        })
        assert minute.json()["routines"][0]["schedule"] == "@every 1m"
        assert client.post("/api/plans/routine", json={
            "routine_id": identity, "name": "整理周报", "intent": "汇总本周进度", "schedule": "@every 0m",
        }).status_code == 409
        assert change("routine", identity, "pause").json()["routines"][0]["state"] == PAUSED_BY_USER
        assert change("routine", identity, "resume").json()["routines"][0]["state"] == ACTIVE
        assert change("routine", identity, "cancel").json()["routines"] == []
        assert change("routine", identity, "unknown").status_code == 422
        assert client.get("/api/context").json()["count"] == 0

        initial_mem = client.get("/api/memory").json()
        assert initial_mem["soul"] == INITIAL_SOUL
        assert initial_mem["version"] == 0 and initial_mem["ref"] is None
        saved_mem = client.post("/api/memory", json={"version": 0, "content": "手动修订的长期记忆"})
        assert saved_mem.status_code == 200
        assert saved_mem.json()["soul"] == INITIAL_SOUL
        assert saved_mem.json()["version"] == 1 and saved_mem.json()["ref"] == "D1"
        assert client.get("/api/memory/D1").json()["session"] == "user"
        assert client.post("/api/memory", json={"version": 0, "content": "过期版本"}).status_code == 409
        store = personal_memory_store(home)
        store.update(UpdateMemory(version=store.read("SOUL").version, content="先听完再判断。"),
                     document="SOUL", author="self", source="self", operation_id="revise")
        refreshed = client.get("/api/memory").json()
        assert refreshed["soul"] == "先听完再判断。"
        assert refreshed["content"] == "手动修订的长期记忆"


def test_external_agents_settings_api_manages_default_toggle_and_check(tmp_path):
    """Ensure users can inspect, toggle, change default, and connectivity-check external ACP agents from Settings."""
    home = KondenHome(tmp_path)
    home.initialize()
    fixture = str(Path(__file__).resolve().parents[1] / "fixtures/acp_agent.py")
    registry = ExternalAgentRegistry(home.state_root / "external_agents.json")
    registry.save(ExternalAgents(
        default="first",
        agents=[
            ExternalAgent(id="first", name="First", command=[sys.executable, "-u", fixture], mode=None),
            ExternalAgent(id="second", name="Second", command=[sys.executable, "-u", fixture], mode="accept-edits"),
            ExternalAgent(id="missing", name="Missing", command=["nonexistent-acp-bin"], mode=None),
        ],
    ))
    app = create_app(home, AssistantConfig("openai/test", 50000, AsyncMock()), tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"}) as client:
        initial = client.get("/api/external/agents").json()
        assert initial["default"] == "first"
        by_id = {item["id"]: item for item in initial["agents"]}
        assert by_id["first"]["is_default"] is True and by_id["first"]["installed"] is True
        assert by_id["missing"]["installed"] is False and by_id["missing"]["missing_reason"]

        switched = client.post("/api/external/agents", json={"identity": "second", "action": "default"})
        assert switched.status_code == 200
        assert switched.json()["default"] == "second"

        assert client.post("/api/external/agents", json={"identity": "missing", "action": "default"}).status_code == 409

        disabled = client.post("/api/external/agents", json={"identity": "second", "action": "disable"})
        assert disabled.status_code == 200
        assert disabled.json()["default"] is None

        cleared = client.post("/api/external/agents", json={"identity": "first", "action": "default"})
        assert cleared.status_code == 200 and cleared.json()["default"] == "first"
        assert client.post("/api/external/agents", json={"identity": None, "action": "clear_default"}).json()["default"] is None

        checked_ok = client.post("/api/external/agents/first/check").json()
        assert checked_ok["ok"] is True
        path = "/api/external/agents/first"
        preview = client.post(path + "/options", params={"model": "plus"}).json()
        assert preview["fields"]["thought_level"]["values"][-1]["value"] == "deep"
        assert registry.read().agents[0].options == {}
        selected = {"model": "plus", "thought_level": "deep"}
        assert client.post(path + "/configure", json=selected).json()["ok"]
        assert not client.post(path + "/configure", json={"model": "basic", "thought_level": "deep"}).json()["ok"]
        assert registry.read().agents[0].options == selected
        checked_missing = client.post("/api/external/agents/missing/check").json()
        assert checked_missing["ok"] is False and "未安装" in checked_missing["message"]

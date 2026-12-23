from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from konden.assistant.clarification import SCHEDULE_PREFIX
from konden.automation.once import OneShotSchedules
from konden.automation.routines import ACTIVE, PAUSED_BY_USER, RoutineStore
from konden.channels.web import create_app
from konden.config import AssistantConfig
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
        assert client.post("/api/plans/routine", json={
            "routine_id": identity, "name": "整理周报", "intent": "汇总本周进度", "schedule": "@every 1m",
        }).status_code == 409
        assert change("routine", identity, "pause").json()["routines"][0]["state"] == PAUSED_BY_USER
        assert change("routine", identity, "resume").json()["routines"][0]["state"] == ACTIVE
        assert change("routine", identity, "cancel").json()["routines"] == []
        assert change("routine", identity, "unknown").status_code == 422
        assert client.get("/api/context").json()["count"] == 0

        initial_mem = client.get("/api/memory").json()
        assert initial_mem["version"] == 0 and initial_mem["ref"] is None
        saved_mem = client.post("/api/memory", json={"version": 0, "content": "手动修订的长期记忆"})
        assert saved_mem.status_code == 200
        assert saved_mem.json()["version"] == 1 and saved_mem.json()["ref"] == "D1"
        assert client.get("/api/memory/D1").json()["session"] == "user"
        assert client.post("/api/memory", json={"version": 0, "content": "过期版本"}).status_code == 409

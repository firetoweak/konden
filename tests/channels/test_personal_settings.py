from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from konden.assistant.clarification import SCHEDULE_PREFIX
from konden.assistant.host.dreams import DAILY
from konden.automation.once import OneShotSchedules
from konden.automation.routines import ACTIVE, PAUSED_BY_USER, RoutineStore
from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.paths import KondenHome


def test_plans_only_change_main_user_visible_work(tmp_path):
    home = KondenHome(tmp_path)
    app = create_app(home, AssistantConfig("openai/test", 50000, AsyncMock()), tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"}) as client:
        reminders = OneShotSchedules(home.state_root / "automation.sqlite")
        for ref in ("later", "earlier", SCHEDULE_PREFIX + "answer"):
            reminders.register(ref, "main", 600 if ref == "later" else 300, ref)
        reminders.register("other", "main/child", 900, "private")
        routines = RoutineStore(home.state_root / "routines.sqlite")
        routines.save("weekly", "main", routine_id=None, name="周报", intent="整理", schedule="@every 7d")
        client.post("/api/dream/schedule", json={"time": "08:00"}).raise_for_status()
        plans = client.get("/api/plans").json()
        assert [r["id"] for r in plans["reminders"]] == ["earlier", "later"]
        assert [r["name"] for r in plans["routines"]] == ["周报"]

        def change(kind, identity, action):
            return client.post("/api/plans", json={"kind": kind, "identity": identity, "action": action})

        for ref in ("other", SCHEDULE_PREFIX + "answer"):
            assert change("reminder", ref, "cancel").status_code == 409
        assert change("routine", DAILY, "pause").status_code == 409
        assert change("reminder", "later", "cancel").json()["reminders"] == plans["reminders"][:1]
        identity = plans["routines"][0]["routine_id"]
        assert change("routine", identity, "pause").json()["routines"][0]["state"] == PAUSED_BY_USER
        assert change("routine", identity, "resume").json()["routines"][0]["state"] == ACTIVE
        assert change("routine", identity, "unknown").status_code == 422
        assert client.get("/api/context").json()["count"] == 0

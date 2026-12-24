from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from konden.automation.routines import DELETED, PAUSED_BY_USER, RoutineStore


class SessionDocumentsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    async def test_default_review_preserves_user_pause_rename_and_deletion_on_restart(self):
        path = self.root / "routines.sqlite"
        store = RoutineStore(path)
        arguments = {"name": "每日工作回顾", "intent": "回顾", "schedule": "15 8 * * *"}
        store.ensure_default("default", "bot", **arguments)
        store.save("rename", "bot", routine_id="default", name="我的回顾", intent="我的要求", schedule="0 10 * * *")
        store.set_state_by_user("default", PAUSED_BY_USER)
        RoutineStore(path).ensure_default("default", "bot", **arguments)
        routine, = store.list("bot")
        self.assertEqual((routine.name, routine.schedule, routine.state), ("我的回顾", "0 10 * * *", PAUSED_BY_USER))
        store.set_state_by_user("default", DELETED)
        RoutineStore(path).ensure_default("default", "bot", **arguments)
        self.assertEqual(store.list("bot"), ())
        store.save("existing", "old", routine_id=None, **arguments)
        store.set_state_by_user("existing", DELETED)
        adopted = store.ensure_default("old-default", "old", **arguments)
        self.assertEqual(adopted["routine_id"], "existing")
        self.assertEqual(store.list("old"), ())

from pathlib import Path
import tempfile
import unittest

from konden.events.ingress import EventIngress, SessionInfo


class RoutingTest(unittest.IsolatedAsyncioTestCase):
    """Routing decides which Session wakes; wrong routing duplicates work or loses the event."""

    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.delivered = []
        self.sessions = {
            "bot-a": SessionInfo("bot-a", False),
            "bot-a/sub-1": SessionInfo("bot-a", False),
            "bot-b": SessionInfo("bot-b", False),
        }

        async def deliver(session_id, fact):
            self.delivered.append((session_id, fact))

        async def describe(session_id):
            return self.sessions.get(session_id)

        self.ingress = EventIngress(self.root, deliver, describe)

    async def poll_pr(self, result, *, head="abc", branch="feature"):
        pr = {"title": "t", "head": head, "branch": branch, "mergeable": "MERGEABLE",
              "url": "u", "checks": {"result": result, "failing": ["ci"] if result == "failure" else []}}
        self.ingress._snapshot = lambda key: {"open": {"12": pr}, "merged": {}}
        await self.ingress.poll_once()

    async def test_overlapping_subscriptions_only_wake_main_with_all_reasons(self):
        self.ingress.subscribe("c1", "bot-a", {"source": "github", "repo": "o/r", "note": "概览"})
        self.ingress.subscribe("c2", "bot-a/sub-1", {"source": "github", "repo": "o/r", "pr": 12, "note": "修复"})
        self.ingress.subscribe("c3", "bot-b", {"source": "github", "repo": "o/r"})
        await self.poll_pr("pending")
        await self.poll_pr("failure")
        self.assertCountEqual([sid for sid, _ in self.delivered], ["bot-a", "bot-b"])
        facts = dict(self.delivered)
        self.assertCountEqual([s["note"] for s in facts["bot-a"]["data"]["subscriptions"]], ["概览", "修复"])
        self.assertEqual(len(facts["bot-b"]["data"]["subscriptions"]), 1)
        self.assertNotEqual(facts["bot-a"]["delivery_id"], facts["bot-b"]["delivery_id"])
        self.assertTrue(facts["bot-a"]["requests_decision"])

    async def test_child_subscription_only_wakes_main_while_active(self):
        self.ingress.subscribe("c1", "bot-a/sub-1", {"source": "github", "repo": "o/r"})
        await self.poll_pr("pending")
        await self.poll_pr("failure")
        self.assertEqual([sid for sid, _ in self.delivered], ["bot-a"])
        self.sessions["bot-a/sub-1"] = SessionInfo("bot-a", True)
        self.delivered.clear()
        await self.poll_pr("success")
        self.assertEqual(self.delivered, [])

    async def test_owned_branch_reaches_main_and_own_push_only_suppresses_its_bot(self):
        self.ingress.subscribe("c1", "bot-b", {"source": "github", "repo": "o/r"})
        self.ingress.register_branch("subtask/x", "bot-a/sub-1")
        await self.poll_pr("pending", branch="subtask/x")
        await self.poll_pr("failure", branch="subtask/x")
        self.assertCountEqual([sid for sid, _ in self.delivered], ["bot-a", "bot-b"])
        self.assertEqual(dict(self.delivered)["bot-a"]["data"]["branch_owner"], "bot-a/sub-1")
        self.delivered.clear()
        await self.poll_pr("pending", head="new", branch="subtask/x")
        self.assertEqual([sid for sid, _ in self.delivered], ["bot-b"])

    async def test_restart_replays_same_main_delivery_after_subtask_finishes(self):
        self.ingress.subscribe("c1", "bot-a/sub-1", {"source": "github", "repo": "o/r", "pr": 12})
        self.ingress.subscribe("c2", "bot-b", {"source": "github", "repo": "o/r"})
        await self.poll_pr("pending")

        async def fail_after_first_acceptance(sid, fact):
            if sid == "bot-b":
                raise RuntimeError("delivery failed")
            self.delivered.append((sid, fact))

        deliver = self.ingress.deliver
        self.ingress.deliver = fail_after_first_acceptance
        with self.assertRaisesRegex(RuntimeError, "delivery failed"):
            await self.poll_pr("failure")
        accepted, = self.delivered
        self.sessions["bot-a/sub-1"] = SessionInfo("bot-a", True)
        self.ingress = EventIngress(self.root, deliver, self.ingress.describe)
        await self.poll_pr("pending", head="new")
        self.assertEqual(self.delivered[:2], [accepted, accepted])
        self.assertEqual([sid for sid, _ in self.delivered], ["bot-a", "bot-a", "bot-b", "bot-b"])
        self.assertEqual(self.delivered[2][1]["data"]["kind"], "checks_finished")
        self.assertEqual(self.delivered[3][1]["data"]["head"], "new")


if __name__ == "__main__":
    unittest.main()

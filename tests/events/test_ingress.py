import tempfile
import unittest
from pathlib import Path

from konden.events.ingress import EventIngress, SessionInfo


class RoutingTest(unittest.IsolatedAsyncioTestCase):
    """Routing decides which Session wakes; wrong routing duplicates work or loses the event."""

    async def asyncSetUp(self):
        self.root = Path(tempfile.mkdtemp())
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
        self.key = ["github", "o/r"]

    def change(self, kind="checks_finished", pr=12, branch="feature"):
        return {"kind": kind, "repo": "o/r", "pr": pr, "head": "abc", "branch": branch,
                "title": "t", "url": "u", "checks": {"result": "failure", "failing": ["ci"]}}

    async def test_same_bot_wakes_once_with_the_most_specific_subscription(self):
        self.ingress.subscribe("c1", "bot-a", {"source": "github", "repo": "o/r"})
        self.ingress.subscribe("c2", "bot-a/sub-1", {"source": "github", "repo": "o/r", "pr": 12})
        self.ingress.subscribe("c3", "bot-b", {"source": "github", "repo": "o/r"})
        await self.ingress._route(self.key, self.change())
        self.assertEqual(sorted(session for session, _ in self.delivered), ["bot-a/sub-1", "bot-b"])
        identities = {fact["delivery_id"] for _, fact in self.delivered}
        self.assertEqual(len(identities), 2)

    async def test_finished_subtask_falls_back_to_main_line(self):
        self.ingress.subscribe("c1", "bot-a", {"source": "github", "repo": "o/r"})
        self.ingress.register_branch("subtask/x", "bot-a/sub-1")
        self.sessions["bot-a/sub-1"] = SessionInfo("bot-a", True)
        await self.ingress._route(self.key, self.change(branch="subtask/x"))
        self.assertEqual([session for session, _ in self.delivered], ["bot-a"])

    async def test_ownership_routes_without_subscription_and_own_push_does_not_echo(self):
        self.ingress.subscribe("c1", "bot-a", {"source": "github", "repo": "o/r"})
        self.ingress.register_branch("subtask/x", "bot-a/sub-1")
        await self.ingress._route(self.key, self.change(branch="subtask/x"))
        self.assertEqual([session for session, _ in self.delivered], ["bot-a/sub-1"])
        self.delivered.clear()
        await self.ingress._route(self.key, self.change(kind="pushed", branch="subtask/x"))
        self.assertEqual(self.delivered, [])

    async def test_snapshot_is_kept_only_after_delivery(self):
        self.ingress.subscribe("c1", "bot-a", {"source": "github", "repo": "o/r"})
        snapshots = iter([{"open": {}, "merged": {}},
                          {"open": {"5": {"title": "t", "head": "h", "branch": "b", "mergeable": "MERGEABLE",
                                          "checks": {"result": "pending", "failing": []}, "url": "u"}}, "merged": {}}])
        self.ingress._snapshot = lambda key: next(snapshots)

        async def failing(session_id, fact):
            raise RuntimeError("delivery failed")

        await self.ingress.poll_once()
        self.ingress.deliver = failing
        with self.assertRaises(RuntimeError):
            await self.ingress.poll_once()
        self.assertEqual(self.ingress.state["snapshots"]['["github", "o/r"]'], {"open": {}, "merged": {}})


if __name__ == "__main__":
    unittest.main()

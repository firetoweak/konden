"""Names recognized only to omit retired collaboration records during replay."""

FACTS = frozenset({"a2a_dispatched", "a2a_prepared", "a2a_started", "a2a_finished", "collaboration.message",
                   "subtask.worktree", "subtask.finish_blocked", "subtask.finish_pause_requested"})
TOOLSET = "a2a:codex"

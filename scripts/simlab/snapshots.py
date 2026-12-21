"""Snapshot freezing, branching, history seeding, and virtual MCP registration."""
from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
import json
from pathlib import Path
import shutil
import sqlite3
import sys

from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.assistant.host.session_store import SessionStore
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.mcp.models import (
    McpServerRecord,
    RuntimeAvailability,
    StdioTransportConfig,
    TransportKind,
)
from konden.mcp.registry import McpRegistry
from konden.paths import KondenHome
from konden.runtime import (
    DeliveryIdentity,
    DomainFactCommitted,
    EventDraft,
    UserMessageReceived,
)
from scripts.simlab.models import SeedTurn

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_MCP_SERVER_ID = "project_services"

_IGNORED_HOME_PATTERNS = (
    "*.lock",
    ".data-root.lock",
    ".creating-*",
    "*-wal",
    "*-shm",
)


def _ignore_transient(_directory: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for name in names:
        if (
            name.endswith((".lock", "-wal", "-shm"))
            or name.startswith(".creating-")
            or name == "__pycache__"
        ):
            ignored.add(name)
    return ignored


def clear_background_automation(home: KondenHome) -> None:
    """Clear unrelated persisted schedules and routines for clean autonomy baselines."""
    automation_db = home.state_root / "automation.sqlite"
    if automation_db.is_file():
        with closing(sqlite3.connect(automation_db)) as db, db:
            db.execute("DELETE FROM schedules")
            db.execute("DELETE FROM schedule_cancellations")
    routines_db = home.state_root / "routines.sqlite"
    if routines_db.is_file():
        with closing(sqlite3.connect(routines_db)) as db, db:
            db.execute("DELETE FROM routines")
            db.execute("DELETE FROM routine_requests")
            db.execute("DELETE FROM routine_fires")
            db.execute("DELETE FROM absence_watch")
    inbox_db = home.state_root / "inbox.sqlite"
    if inbox_db.is_file():
        with closing(sqlite3.connect(inbox_db)) as db, db:
            db.execute("DELETE FROM pending_inbox")
            db.execute("DELETE FROM inbox_batches")


def create_snapshot(
    source_home: Path,
    source_workspace: Path,
    snapshot_dir: Path,
    *,
    world_path: Path | None = None,
    clock_time: datetime | None = None,
    clear_unrelated_automation: bool = True,
) -> Path:
    """Freeze a Konden home + workspace (+ optional world) into a reusable baseline snapshot."""
    snapshot_dir = snapshot_dir.resolve()
    if snapshot_dir.exists():
        shutil.rmtree(snapshot_dir)
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    home_dest = snapshot_dir / "home"
    workspace_dest = snapshot_dir / "workspace"
    shutil.copytree(source_home.resolve(), home_dest, ignore=_ignore_transient)
    shutil.copytree(source_workspace.resolve(), workspace_dest, ignore=_ignore_transient)
    if clear_unrelated_automation:
        clear_background_automation(KondenHome(home_dest))
    if world_path is not None and world_path.is_file():
        shutil.copy2(world_path, snapshot_dir / "world.sqlite")
    meta = {
        "created_at": datetime.now(UTC).isoformat(),
        "clock_time": None if clock_time is None else clock_time.astimezone(UTC).isoformat(),
        "source_home": str(source_home.resolve()),
        "source_workspace": str(source_workspace.resolve()),
    }
    (snapshot_dir / "snapshot.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return snapshot_dir


def _rebind_forked_workspace(home: KondenHome, workspace_dest: Path) -> None:
    """Rebind the forked main session's ``session.directory`` fact to its isolated workspace copy."""
    store = SessionStore(home.runtime_sessions_root)
    journal_path = store.path(MAIN_SESSION_ID)
    if not journal_path.is_file():
        return
    new_dir = str(workspace_dest.resolve())
    with closing(sqlite3.connect(journal_path)) as db, db:
        rows = db.execute(
            "SELECT sequence, payload_json FROM events WHERE event_type = 'domain.fact.committed'"
        ).fetchall()
        for seq, raw in rows:
            payload = json.loads(raw)
            if payload.get("fact_type") == "session.directory":
                payload["data"] = {"directory": new_dir}
                db.execute(
                    "UPDATE events SET payload_json = ? WHERE sequence = ?",
                    (json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True), seq),
                )
                break


def fork_snapshot(
    snapshot_dir: Path,
    run_dir: Path,
    *,
    clear_unrelated_automation: bool = False,
) -> tuple[Path, Path, Path | None]:
    """Branch a frozen snapshot into an isolated run directory."""
    snapshot_dir = snapshot_dir.resolve()
    run_dir = run_dir.resolve()
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    home_dest = run_dir / "home"
    workspace_dest = run_dir / "workspace"
    shutil.copytree(snapshot_dir / "home", home_dest, ignore=_ignore_transient)
    shutil.copytree(snapshot_dir / "workspace", workspace_dest, ignore=_ignore_transient)
    home = KondenHome(home_dest)
    _rebind_forked_workspace(home, workspace_dest)
    if clear_unrelated_automation:
        clear_background_automation(home)
    world_src = snapshot_dir / "world.sqlite"
    world_dest: Path | None = None
    if world_src.is_file():
        world_dest = run_dir / "world.sqlite"
        shutil.copy2(world_src, world_dest)
    return home_dest, workspace_dest, world_dest


async def register_sim_mcp(
    home: KondenHome,
    *,
    world_path: Path,
    clock_path: Path,
    python_executable: str | None = None,
    server_id: str = SIM_MCP_SERVER_ID,
    display_name: str = "项目服务",
    description: str = "只读查看项目 CI 构建日志、邮箱和外部业务记录。",
) -> McpServerRecord:
    """Register the SimLab VirtualWorld stdio MCP server in ``home.mcp_root/servers.json``."""
    registry = McpRegistry.from_home(home)
    existing = {record.id: record for record in registry.snapshot()}
    executable = python_executable or sys.executable
    record = McpServerRecord(
        id=server_id,
        display_name=display_name,
        description=description,
        transport=TransportKind.STDIO,
        transport_config=StdioTransportConfig(
            command=executable,
            args=(
                "-m",
                "scripts.simlab.mcp_server",
                "--world",
                str(world_path.resolve()),
                "--clock",
                str(clock_path.resolve()),
            ),
            cwd=str(REPO_ROOT),
            timeout_seconds=30.0,
        ),
        enabled=True,
        read_only=True,
        last_status=RuntimeAvailability.AVAILABLE,
    )
    existing[server_id] = record
    await registry.replace_all(existing)
    return record


async def seed_main_session_history(
    home: KondenHome,
    workspace: Path,
    *,
    start_time: datetime,
    history: Sequence[SeedTurn],
) -> None:
    """Create a main session pre-populated with realistic historical conversation turns.

    Each historical turn is committed as passive prior history so opening the
    session does not re-trigger decisions on old messages; the next real user
    message continues naturally from this baseline.
    """
    workspace.mkdir(parents=True, exist_ok=True)
    store = SessionStore(home.runtime_sessions_root)
    if not store.path(MAIN_SESSION_ID).parent.exists():
        await store.create(MAIN_SESSION_ID, directory=workspace.resolve())
    journal = store.journal(MAIN_SESSION_ID)
    for index, turn in enumerate(history, start=1):
        occurred = (start_time - turn.offset_before_start).astimezone(UTC)
        user_event = (
            await journal.accept_delivery(
                EventDraft(
                    event_id=f"seed-user-{index}",
                    session_id=MAIN_SESSION_ID,
                    payload=UserMessageReceived(turn.user_text),
                    occurred_at=occurred,
                    delivery=DeliveryIdentity("user", f"seed-user-{index}"),
                )
            )
        ).event
        # Mark the seeded user turn as already handled by committing a passive
        # step/reply pair so SessionHost starts idle waiting for T0.
        reply_text = turn.assistant_reply or "好的，我记下了。"
        from konden.runtime import StateProjector, StepClaimRequest
        from konden.runtime.events import (
            CommandOutcomeReceived,
            DispatchAttemptStarted,
            StepCommitted,
        )
        from konden.runtime.model import (
            Command,
            CommandOutcome,
            InvokeTool,
            ModelDecision,
            OutcomeStatus,
            Step,
        )

        events = await journal.snapshot(MAIN_SESSION_ID)
        projection = StateProjector().project(MAIN_SESSION_ID, events)
        frame = projection.next_decision
        assert frame is not None
        step_time = occurred.replace(second=min(59, occurred.second + 2))
        cmd_id = f"seed-reply-cmd-{index}"
        rest_id = f"seed-rest-cmd-{index}"
        send_effect = InvokeTool(
            "send_message",
            (("recipient", "user"), ("text", reply_text)),
        )
        rest_effect = InvokeTool("rest", ())
        step = Step(
            step_id=f"seed-step-{index}",
            trigger_event_ids=frame.trigger_event_ids,
            decision_cursor=frame.decision_cursor,
            basis_state_version=frame.basis_state_version,
            observed_journal_position=frame.observed_journal_position,
            decision=ModelDecision(content="", command_requests=(send_effect, rest_effect)),
            commands=(
                Command(command_id=cmd_id, effect=send_effect, decision_on_outcome=False),
                Command(command_id=rest_id, effect=rest_effect, decision_on_outcome=False),
            ),
        )
        lease = await journal.acquire_step(
            StepClaimRequest(
                session_id=MAIN_SESSION_ID,
                trigger_event_ids=frame.trigger_event_ids,
                decision_cursor=frame.decision_cursor,
                basis_state_version=frame.basis_state_version,
                observed_journal_position=frame.observed_journal_position,
            ),
            token=f"seed-step-claim-{index}",
            owner_id="seed",
            lease_seconds=30.0,
        )
        assert lease is not None
        step_ev = await journal.commit_step(
            lease,
            EventDraft(
                event_id=f"seed-step-ev-{index}",
                session_id=MAIN_SESSION_ID,
                payload=StepCommitted(step),
                occurred_at=step_time,
                causation_id=user_event.event_id,
            ),
        )
        await journal.accept_delivery(
            EventDraft(
                event_id=f"seed-sent-fact-{index}",
                session_id=MAIN_SESSION_ID,
                payload=DomainFactCommitted(
                    USER_MESSAGE_SENT,
                    {"message_id": cmd_id, "recipient": "user", "text": reply_text},
                    requests_decision=False,
                ),
                occurred_at=step_time,
                causation_id=step_ev.event_id,
                delivery=DeliveryIdentity("send_message", cmd_id),
            )
        )
        for cid, result_val in (
            (cmd_id, {"ok": True, "code": "USER_MESSAGE_SENT", "data": {"message_id": cmd_id, "recipient": "user"}}),
            (rest_id, {"ok": True, "code": "RESTING", "data": None}),
        ):
            attempt_id = f"seed-att-{cid}"
            started = await journal.start_attempt(
                EventDraft(
                    event_id=f"seed-start-{cid}",
                    session_id=MAIN_SESSION_ID,
                    payload=DispatchAttemptStarted(attempt_id, cid, 1, f"seed-claim-{cid}", "seed"),
                    occurred_at=step_time,
                    causation_id=step_ev.event_id,
                ),
                lease_seconds=30.0,
            )
            assert started is not None
            await journal.record_attempt_fact(
                EventDraft(
                    event_id=f"seed-out-{cid}",
                    session_id=MAIN_SESSION_ID,
                    payload=CommandOutcomeReceived(
                        cid,
                        attempt_id,
                        CommandOutcome(OutcomeStatus.SUCCEEDED, value=result_val),
                    ),
                    occurred_at=step_time,
                    causation_id=started.event_id,
                )
            )
            await journal.release_attempt(attempt_id, f"seed-claim-{cid}")

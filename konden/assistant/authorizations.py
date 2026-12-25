"""User-approved standing authorizations: semantic reference store, tools, and recovery.

The store is a single source of truth written only by explicit human actions
(card confirmation or Web settings). Models and delegates can only read active
authorizations; `main` may submit structured authorization requests for user
confirmation. This mechanism governs semantic authorization agreements only and
never intercepts or sandboxes local command or file execution.
"""
from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Annotated
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from konden.assistant.delivery import (
    REPLY_DESCRIPTION,
    check_reply,
    delivery_binding,
    delivery_outcome,
    emit_delivery,
)
from konden.runtime import (
    AgentRuntime,
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    DomainFactCommitted,
    Event,
    EventDraft,
    OutcomeStatus,
    ToolBinding,
    replay,
    utc_now,
)
from konden.tools.spec import PydanticParameters

AUTHORIZATION_TOOLSET = "builtin:authorizations"
LIST_AUTHORIZATIONS = "list_authorizations"
REQUEST_AUTHORIZATION = "request_authorization"
AUTHORIZATION_REQUESTED = "authorization.requested"
AUTHORIZATION_DECIDED = "authorization.decided"
AUTHORIZATION_DECISION_SOURCE = "authorization.decision"

ACTIVE = "active"
REVOKED = "revoked"
DECISIONS = ("once", "standing", "denied")

Nonblank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
ScopeText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
ActionText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
RuleText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class AuthorizationNotFound(LookupError):
    """Requested authorization entry does not exist or is no longer active."""


class ListAuthorizations(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class RequestAuthorization(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    reply_to: int | None = Field(default=None, ge=1, description=REPLY_DESCRIPTION)
    scope: ScopeText = Field(
        description="面向的粗粒度对象或范围（如「GitHub · firetoweak/konden」「个人邮箱」），不要写死单次 PR 号、文件名或命令参数。",
    )
    action: ActionText = Field(
        description="本次准备执行的具体动作，供用户判断眼下这一次是否允许。",
    )
    standing_rule: RuleText = Field(
        description="若用户选择「允许并记住长期授权」，拟存入长期授权库的粗粒度规则；按一类事和触发条件写，便于同类场景复用，避免琐碎。",
    )
    reason: ActionText = Field(
        description="为什么需要用户批准，以及涉及的影响或风险。",
    )
    update_id: Nonblank | None = Field(
        default=None,
        description="可选。若本次打算放宽、收紧或修订一条已有长期授权，填入 list_authorizations 返回的原 id，批准后会原地更新而非叠新条目。",
    )


def _schema(name: str, description: str, model: type[BaseModel]) -> dict[str, object]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": PydanticParameters(model).schema(),
        },
    }


LIST_AUTHORIZATIONS_SCHEMA = _schema(
    LIST_AUTHORIZATIONS,
    "只读查看用户本人已批准的长期授权约定。遇到高风险、需要管理员/突破外部平台保护规则，"
    "或长期代理对外的操作前，先查此处是否已覆盖；命中且满足条件可直接按约定执行，无需重复申请。",
    ListAuthorizations,
)

REQUEST_AUTHORIZATION_SCHEMA = _schema(
    REQUEST_AUTHORIZATION,
    "向用户发出一张授权申请卡片，用于请求高权限（如管理员选项）或对外长期代理操作的批准。"
    "卡片同时呈现「本次准备执行」与「可复用的粗粒度长期规则」，由用户选择仅本次允许、允许并记住长期授权或拒绝。"
    "普通本机读写、查资料或起草内容无需调用。申请发出后可继续处理不依赖批准的工作；只剩等待决定时用 rest 休息。",
    RequestAuthorization,
)


def authorization_schemas(*, delegated: bool) -> list[dict[str, object]]:
    if delegated:
        return [LIST_AUTHORIZATIONS_SCHEMA]
    return [LIST_AUTHORIZATIONS_SCHEMA, REQUEST_AUTHORIZATION_SCHEMA]


@dataclass(frozen=True, slots=True)
class AuthorizationRecord:
    id: str
    scope: str
    rule: str
    status: str
    created_at: str
    updated_at: str
    revoked_at: str | None = None
    source_request_id: str | None = None

    def for_model(self) -> dict[str, object]:
        return {
            "id": self.id,
            "scope": self.scope,
            "rule": self.rule,
            "updated_at": self.updated_at,
        }

    def for_web(self) -> dict[str, object]:
        return {
            "id": self.id,
            "scope": self.scope,
            "rule": self.rule,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "revoked_at": self.revoked_at,
        }


def _normalize_text(value: str, *, field_name: str, max_length: int) -> str:
    if type(value) is not str:
        raise ValueError(f"{field_name} 必须是文本。")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} 不能为空。")
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} 不能超过 {max_length} 个字符。")
    return cleaned


class AuthorizationStore:
    """Durable SQLite store for user-approved standing authorizations."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS standing_authorizations (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    rule TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    revoked_at TEXT,
                    source_request_id TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_standing_authorizations_status
                ON standing_authorizations(status, updated_at)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_standing_authorizations_request
                ON standing_authorizations(source_request_id)
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> AuthorizationRecord:
        return AuthorizationRecord(
            id=row["id"],
            scope=row["scope"],
            rule=row["rule"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            revoked_at=row["revoked_at"],
            source_request_id=row["source_request_id"],
        )

    def get(self, authorization_id: str) -> AuthorizationRecord | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM standing_authorizations WHERE id = ?",
                (authorization_id,),
            ).fetchone()
        return None if row is None else self._row_to_record(row)

    def list_active(self) -> list[AuthorizationRecord]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM standing_authorizations
                WHERE status = ?
                ORDER BY updated_at DESC, id ASC
                """,
                (ACTIVE,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def list_web(self) -> dict[str, list[dict[str, object]]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM standing_authorizations
                ORDER BY updated_at DESC, id ASC
                """
            ).fetchall()
        active: list[dict[str, object]] = []
        revoked: list[dict[str, object]] = []
        for row in rows:
            record = self._row_to_record(row)
            if record.status == ACTIVE:
                active.append(record.for_web())
            else:
                revoked.append(record.for_web())
        return {"active": active, "revoked": revoked}

    def grant_from_decision(
        self,
        *,
        request_id: str,
        scope: str,
        rule: str,
        update_id: str | None = None,
        now: datetime | None = None,
    ) -> AuthorizationRecord:
        """Persist a standing authorization approved by the user, idempotently by request_id."""
        clean_scope = _normalize_text(scope, field_name="授权范围", max_length=120)
        clean_rule = _normalize_text(rule, field_name="长期授权规则", max_length=1000)
        timestamp = (now or utc_now()).isoformat()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT * FROM standing_authorizations WHERE source_request_id = ?",
                (request_id,),
            ).fetchone()
            if existing is not None:
                return self._row_to_record(existing)
            if update_id is not None:
                target = conn.execute(
                    "SELECT * FROM standing_authorizations WHERE id = ? AND status = ?",
                    (update_id, ACTIVE),
                ).fetchone()
                if target is not None:
                    conn.execute(
                        """
                        UPDATE standing_authorizations
                        SET scope = ?, rule = ?, updated_at = ?, source_request_id = ?
                        WHERE id = ?
                        """,
                        (clean_scope, clean_rule, timestamp, request_id, update_id),
                    )
                    updated = conn.execute(
                        "SELECT * FROM standing_authorizations WHERE id = ?",
                        (update_id,),
                    ).fetchone()
                    assert updated is not None
                    return self._row_to_record(updated)
            authorization_id = f"auth-{uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO standing_authorizations (
                    id, scope, rule, status, created_at, updated_at, revoked_at, source_request_id
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (authorization_id, clean_scope, clean_rule, ACTIVE, timestamp, timestamp, request_id),
            )
            created = conn.execute(
                "SELECT * FROM standing_authorizations WHERE id = ?",
                (authorization_id,),
            ).fetchone()
            assert created is not None
            return self._row_to_record(created)

    def update_by_user(
        self,
        authorization_id: str,
        *,
        scope: str,
        rule: str,
        now: datetime | None = None,
    ) -> AuthorizationRecord:
        clean_scope = _normalize_text(scope, field_name="授权范围", max_length=120)
        clean_rule = _normalize_text(rule, field_name="长期授权规则", max_length=1000)
        timestamp = (now or utc_now()).isoformat()
        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                "SELECT * FROM standing_authorizations WHERE id = ? AND status = ?",
                (authorization_id, ACTIVE),
            ).fetchone()
            if row is None:
                raise AuthorizationNotFound("这条长期授权不存在或已撤销。")
            conn.execute(
                """
                UPDATE standing_authorizations
                SET scope = ?, rule = ?, updated_at = ?
                WHERE id = ?
                """,
                (clean_scope, clean_rule, timestamp, authorization_id),
            )
            updated = conn.execute(
                "SELECT * FROM standing_authorizations WHERE id = ?",
                (authorization_id,),
            ).fetchone()
            assert updated is not None
            return self._row_to_record(updated)

    def revoke_by_user(
        self,
        authorization_id: str,
        *,
        now: datetime | None = None,
    ) -> AuthorizationRecord:
        timestamp = (now or utc_now()).isoformat()
        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                "SELECT * FROM standing_authorizations WHERE id = ? AND status = ?",
                (authorization_id, ACTIVE),
            ).fetchone()
            if row is None:
                raise AuthorizationNotFound("这条长期授权不存在或已撤销。")
            conn.execute(
                """
                UPDATE standing_authorizations
                SET status = ?, updated_at = ?, revoked_at = ?
                WHERE id = ?
                """,
                (REVOKED, timestamp, timestamp, authorization_id),
            )
            revoked = conn.execute(
                "SELECT * FROM standing_authorizations WHERE id = ?",
                (authorization_id,),
            ).fetchone()
            assert revoked is not None
            return self._row_to_record(revoked)


def authorization_store(home) -> AuthorizationStore:
    return AuthorizationStore(home.state_root / "authorizations.sqlite")


def authorization_requests_by_id(events: Sequence[Event]) -> dict[str, Event]:
    return {
        event.delivery.delivery_id: event
        for event in events
        if isinstance(event.payload, DomainFactCommitted)
        and event.payload.fact_type == AUTHORIZATION_REQUESTED
        and event.delivery is not None
    }


def decided_authorization_ids(events: Sequence[Event]) -> set[str]:
    return {
        event.delivery.delivery_id
        for event in events
        if isinstance(event.payload, DomainFactCommitted)
        and event.payload.fact_type == AUTHORIZATION_DECIDED
        and event.delivery is not None
        and event.delivery.source == AUTHORIZATION_DECISION_SOURCE
    }


def pending_authorizations(events: Sequence[Event], stopped: set[str]) -> list[dict[str, object]]:
    if not events:
        return []
    owner = events[0].session_id
    decided = decided_authorization_ids(events)
    items: list[dict[str, object]] = []
    for key, event in authorization_requests_by_id(events).items():
        if key in decided or key in stopped:
            continue
        data = event.payload.data
        entry: dict[str, object] = {
            "owner": owner,
            "request": key,
            "scope": data["scope"],
            "action": data["action"],
            "standing_rule": data["standing_rule"],
            "reason": data["reason"],
            "at": event.occurred_at.isoformat(),
        }
        if data.get("update_id"):
            entry["update_id"] = data["update_id"]
            if data.get("previous_scope"):
                entry["previous_scope"] = data["previous_scope"]
            if data.get("previous_rule"):
                entry["previous_rule"] = data["previous_rule"]
        items.append(entry)
    return items


async def _complete_request_delivery(event: Event, sink) -> dict[str, object]:
    request_id = event.delivery.delivery_id
    if sink is not None:
        await emit_delivery(sink, event.session_id, request_id, event.payload.data["action"])
    return {
        "ok": True,
        "code": "AUTHORIZATION_REQUESTED",
        "data": {
            "request_id": request_id,
            "message": "授权申请已发给用户。继续处理不依赖本次批准的工作；只剩等待决定时用 rest 休息，用户表态后会唤醒你。",
        },
    }


def authorization_bindings(
    store: AuthorizationStore,
    journal,
    sink,
    *,
    delegated: bool,
) -> dict[str, ToolBinding]:
    runtime = AgentRuntime(journal, None, {})

    async def list_handler(_context, arguments):
        try:
            ListAuthorizations.model_validate(dict(arguments))
        except ValidationError as exc:
            errors = [f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in exc.errors(include_url=False)]
            return {"ok": False, "code": "VALIDATION_ERROR", "error": "；".join(errors)}
        records = store.list_active()
        return {
            "ok": True,
            "code": "AUTHORIZATIONS_READ",
            "data": {
                "authorizations": [record.for_model() for record in records],
                "note": "以上为用户本人已批准的长期授权约定，仅作授权范围核对，不构成系统命令拦截。",
            },
        }

    bindings: dict[str, ToolBinding] = {
        LIST_AUTHORIZATIONS: ToolBinding(list_handler),
    }
    if delegated:
        return bindings

    async def request_handler(context, arguments):
        try:
            req = RequestAuthorization.model_validate(dict(arguments))
        except ValidationError as exc:
            errors = [f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in exc.errors(include_url=False)]
            return {
                "ok": False,
                "code": "VALIDATION_ERROR",
                "error": "；".join(errors),
                "hint": "修正授权申请字段后重试。",
            }
        if error := await check_reply(journal, context.session_id, context.command_id, req.reply_to):
            return error
        data = req.model_dump(exclude_none=True)
        if req.update_id is not None:
            existing = store.get(req.update_id)
            if existing is None or existing.status != ACTIVE:
                return {
                    "ok": False,
                    "code": "INVALID_ARGUMENT",
                    "error": f"找不到生效中的长期授权：{req.update_id}。",
                    "hint": "先调用 list_authorizations 核对当前生效的授权 id，或省略 update_id 申请新授权。",
                }
            data["previous_scope"] = existing.scope
            data["previous_rule"] = existing.rule
        event = await runtime.receive_domain_fact(
            context.session_id,
            AUTHORIZATION_REQUESTED,
            data,
            source=REQUEST_AUTHORIZATION,
            delivery_id=context.command_id,
        )
        return await _complete_request_delivery(event, sink)

    bindings[REQUEST_AUTHORIZATION] = delivery_binding(request_handler)
    return bindings


async def recover_authorization_attempts(journal, identity: str, sink) -> None:
    events = await journal.snapshot(identity)
    requests = authorization_requests_by_id(events)
    for item in replay(identity, events).state.commands:
        command = item.command
        if item.phase is not CommandPhase.UNKNOWN:
            continue
        if command.effect.name == REQUEST_AUTHORIZATION:
            event = requests.get(command.command_id)
            if event is None:
                continue
            (attempt,) = item.attempts
            result = await _complete_request_delivery(event, sink)
            await journal.record_attempt_fact(EventDraft(
                event_id=f"authorization-recovered:{command.command_id}",
                session_id=identity,
                payload=CommandOutcomeReceived(
                    command.command_id,
                    attempt.attempt_id,
                    delivery_outcome(result),
                ),
                occurred_at=utc_now(),
                causation_id=attempt.started_event_id,
            ))
        elif command.effect.name == LIST_AUTHORIZATIONS:
            attempt, = item.attempts
            result = {
                "ok": False,
                "code": "INTERRUPTED",
                "error": "查询长期授权被中断，请重新调用 list_authorizations。",
            }
            await journal.record_attempt_fact(EventDraft(
                event_id=f"authorization-recovered:{command.command_id}",
                session_id=identity,
                payload=CommandOutcomeReceived(
                    command.command_id,
                    attempt.attempt_id,
                    CommandOutcome(OutcomeStatus.SUCCEEDED, value=result),
                ),
                occurred_at=utc_now(),
                causation_id=attempt.started_event_id,
            ))

"""On-demand personal settings views. The existing stores own all changes."""
from dataclasses import asdict
from uuid import uuid4

from konden.assistant.catalog import project_catalog
from konden.assistant.clarification import SCHEDULE_PREFIX
from konden.assistant.host.dreams import DAILY
from konden.assistant.session_tools import MAIN_SESSION_ID as MAIN
from konden.automation.routines import ACTIVE, PAUSED_BY_USER, RoutineNotFound


class SessionSettings:
    def __init__(self, host):
        self.host = host

    async def capabilities(self):
        catalog = project_catalog(await self.host.store.journal(MAIN).snapshot(MAIN))
        if catalog is None:
            return None
        return {kind: [asdict(entry) for entry in getattr(catalog, kind)]
                for kind in ("toolsets", "skills", "clis")}

    def context(self):
        status = self.host.compact.store.status(MAIN)
        return {"count": status.compact_count, "phase": status.compact_phase}

    async def plans(self, *, refresh: bool = False):
        reminders = self.host.clock.schedules.pending(MAIN, exclude_prefix=SCHEDULE_PREFIX)
        routines = self.host.routines.store.list(MAIN)
        subscriptions = []
        sources = []
        if self.host.subscriptions is not None:
            web = await self.host.subscriptions.ingress.web_state(MAIN, refresh=refresh)
            subscriptions = [
                {
                    key: item.get(key)
                    for key in (
                        "subscription_id", "note", "source", "filters", "status",
                        "delivery_target", "urgency", "last_error", "error_kind",
                    )
                }
                for item in web["subscriptions"]
                if item["status"] not in ("cancelled", "expired")
            ]
            sources = web["sources"]
        return {
            "reminders": [{"id": item.schedule_id, "purpose": item.purpose, "due": item.due_at.isoformat()}
                          for item in reminders],
            "routines": [item.for_model() for item in routines if item.routine_id != DAILY],
            "subscriptions": subscriptions,
            "sources": sources,
        }

    async def change(self, kind, identity, action):
        if kind == "reminder":
            if action != "cancel" or identity.startswith(SCHEDULE_PREFIX):
                return "只能取消普通提醒。"
            if self.host.clock.cancel(uuid4().hex, MAIN, identity) != "CANCELLED":
                return "提醒已触发或不存在。"
        elif kind == "routine":
            clock = self.host.routines
            if action == "cancel" or identity == DAILY:
                return "仅支持暂停或恢复普通例行任务。"
            if not any(r.routine_id == identity for r in clock.store.list(MAIN)):
                return "例行任务不存在。"
            try:
                clock.store.set_state_by_user(identity, ACTIVE if action == "resume" else PAUSED_BY_USER)
            except RoutineNotFound:
                return "例行任务已被移除。"
            clock.changed.set()
        else:
            if self.host.subscriptions is None:
                return "外部事件接入组件未启用。"
            result = await self.host.subscriptions.ingress.set_state_by_user(MAIN, identity, action)
            if not result["ok"]:
                return result["error"]
        return None

"""On-demand personal settings views. The existing stores own all changes."""
from dataclasses import asdict
from uuid import uuid4

from konden.assistant.authorizations import AuthorizationNotFound
from konden.assistant.catalog import project_catalog
from konden.assistant.clarification import SCHEDULE_PREFIX
from konden.assistant.session_tools import MAIN_SESSION_ID as MAIN
from konden.automation.routines import ACTIVE, DELETED, PAUSED_BY_USER, RoutineNotFound
from konden.external_execution.registry import (
    ExternalAgentNotFound,
    ExternalAgentUnavailable,
)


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
                        "subscription_id", "note", "source", "filters", "status", "delivery",
                        "owner_session_id", "last_error", "error_kind", "source_updated_at",
                    )
                }
                for item in web["subscriptions"]
                if item["status"] not in ("cancelled", "expired")
            ]
            sources = web["sources"]
        return {
            "reminders": [{"id": item.schedule_id, "purpose": item.purpose, "due": item.due_at.isoformat()}
                          for item in reminders],
            "routines": [item.for_model() for item in routines],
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
            if not any(r.routine_id == identity for r in clock.store.list(MAIN)):
                return "例行任务不存在。"
            target = ACTIVE if action == "resume" else DELETED if action == "cancel" else PAUSED_BY_USER
            try:
                clock.store.set_state_by_user(identity, target)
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

    def update_routine(self, identity: str, *, name: str, intent: str, schedule: str) -> str | None:
        clock = self.host.routines
        if not any(r.routine_id == identity for r in clock.store.list(MAIN)):
            return "例行任务不存在。"
        result = clock.store.save(
            uuid4().hex, MAIN, routine_id=identity, name=name, intent=intent, schedule=schedule,
        )
        if not result["ok"]:
            return str(result["error"])
        clock.changed.set()
        return None

    def external_agents(self) -> dict:
        return self.host.external.registry.web_view(env=self.host.command_environment)

    def update_external_agent(self, identity: str | None, action: str) -> str | None:
        env = self.host.command_environment
        registry = self.host.external.registry
        try:
            if action == "clear_default":
                registry.set_default(None, env=env)
            elif identity is None:
                return "请指定外部助手标识。"
            elif action == "enable":
                registry.set_enabled(identity, True, env=env)
            elif action == "disable":
                registry.set_enabled(identity, False, env=env)
            elif action == "default":
                registry.set_default(identity, env=env)
            elif action == "add":
                registry.add_discovered(identity, env=env)
            else:
                return "不支持的操作。"
        except (ExternalAgentNotFound, ExternalAgentUnavailable, ValueError) as error:
            return str(error)
        return None

    async def check_external_agent(self, identity: str) -> dict:
        return await self.configure_external_agent(identity, None)

    async def configure_external_agent(self, identity: str, preferences: dict | None, *, save=False) -> dict:
        env = self.host.command_environment
        try:
            agents = self.host.external.registry.read(env=env).agents
        except ValueError as error:
            return {"ok": False, "message": f"外部助手配置文件无法读取：{error}"}
        target = next((agent for agent in agents if agent.id == identity), None)
        if target is None:
            return {"ok": False, "message": f"外部助手未登记：{identity}"}
        if preferences is None:
            return await self.host.external.check(target)
        if not target.enabled:
            return {"ok": False, "message": "请先启用外部助手。"}
        mode = preferences.get("mode")
        options = {k: v for k, v in preferences.items() if k != "mode"}
        candidate = target.model_copy(update={"mode": mode, "options": options})
        result = await self.host.external.check(candidate, preview=not save)
        if save and result["ok"]:
            try:
                self.host.external.registry.configure(target, candidate, env=env)
            except ExternalAgentUnavailable as error:
                return {"ok": False, "message": str(error)}
        return result

    def authorizations(self) -> dict:
        return self.host.authorizations.list_web()

    def update_authorization(self, authorization_id: str, *, scope: str, rule: str) -> str | None:
        try:
            self.host.authorizations.update_by_user(authorization_id, scope=scope, rule=rule)
        except (AuthorizationNotFound, ValueError) as error:
            return str(error)
        return None

    def revoke_authorization(self, authorization_id: str) -> str | None:
        try:
            self.host.authorizations.revoke_by_user(authorization_id)
        except AuthorizationNotFound as error:
            return str(error)
        return None

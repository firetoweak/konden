"""Own live ACP rounds; durable work is projected exclusively from the Bot Journal."""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
from inspect import isawaitable
import json
from pathlib import Path

from konden.assistant.agent_git import Git
from konden.assistant.external_execution import (
    DECIDE,
    DELEGATE,
    INSTRUCT,
    SOURCE,
    STOP,
    project_tasks,
)
from konden.assistant.host.agent_roster import AgentDeletedError
from konden.assistant.host.ipc import WorkerFailed
from konden.assistant.subagent.subagent import (
    project_finish,
    project_returned,
    project_task,
)
from konden.external_execution.connection import AcpConnection, parse
from konden.external_execution.protocol import (
    AcpDisconnected,
    AcpProtocolError,
    AcpRequestError,
    PromptStopped,
    SessionOpened,
)
from konden.external_execution.registry import (
    ExternalAgentNotFound,
    ExternalAgentRegistry,
)
from konden.runtime import DeliveryIdentity, DomainFactCommitted, EventDraft

SETUP_SECONDS = 30
CANCEL_SECONDS = 5
CLOSE_SECONDS = 3


class SubtaskWorktreeError(Exception):
    pass


def subtask_worktree_location(bot_worktree: Path, session_id: str) -> tuple[Path, str]:
    short = hashlib.sha256(session_id.encode()).hexdigest()[:10]
    target = bot_worktree.parent / f"{bot_worktree.name}--sub-{short}"
    branch = f"subtask/{short}"
    return target, branch


async def subtask_worktree(bot_worktree: Path, session_id: str, git: Git) -> tuple[Path, str]:
    """One branch and worktree per sub-task, forked from the Bot project HEAD."""
    target, branch = subtask_worktree_location(bot_worktree, session_id)
    if target.is_dir():
        return target, branch
    result = await asyncio.to_thread(
        git.run, bot_worktree, "worktree", "add", "-b", branch, str(target), "HEAD", accepted=(0, 128))
    if result.returncode != 0:
        raise SubtaskWorktreeError(f"无法为这条工作线准备工作树：{result.stderr.decode(errors='replace').strip()}")
    return target, branch


@dataclass(slots=True)
class LiveRound:
    owner: str
    task: str
    number: int
    ready: asyncio.Future
    client: AcpConnection | None = None
    runner: asyncio.Task | None = None
    session_id: str | None = None
    stopping: bool = False
    gate: asyncio.Lock = field(default_factory=asyncio.Lock)
    permissions: dict[str, asyncio.Future] = field(default_factory=dict)
    reply: list[str] = field(default_factory=list)
    files: set[str] = field(default_factory=set)


def failure(code, message, *, unknown=False, task=None):
    return {"ok": None if unknown else False, "code": code, "error": message,
            "data": {} if task is None else {"task": task}}


class ExternalExecution:
    def __init__(self, host):
        self.host = host
        self.registry = ExternalAgentRegistry(host.home.state_root / "external_agents.json")
        self.live: dict[tuple[str, str], LiveRound] = {}
        self.locks: dict[tuple[str, str], asyncio.Lock] = {}
        self.closing = False
        self.progress_sink = None

    async def check(self, agent):
        async def update(_event):
            return

        async def permission(_identity, _request):
            return {"outcome": {"outcome": "cancelled"}}

        client = AcpConnection(update, permission)
        try:
            async with asyncio.timeout(SETUP_SECONDS):
                log_dir = self.host.home.state_root / "external_check" / agent.id
                initialized = await client.start(agent, self.host.home.root, self.host.command_environment, log_dir)
                opened = parse(SessionOpened, await client.call("session/new", {"cwd": str(self.host.home.root), "mcpServers": []}))
                await client.call("session/set_mode", {"sessionId": opened.sessionId, "modeId": agent.mode})
                if initialized.closeable:
                    await client.call("session/close", {"sessionId": opened.sessionId})
                return {"ok": True, "message": f"已连接 {initialized.agentInfo.get('title', agent.name)}，权限预设可用。"}
        except AcpRequestError as error:
            if error.authentication_required:
                return {"ok": False, "message": "尚未登录，请先完成外部 Agent 的本机登录。"}
            if error.code == -32602:
                return {"ok": False, "message": "外部 Agent 不支持所选权限预设。"}
            raise
        except (FileNotFoundError, PermissionError, AcpDisconnected, AcpProtocolError, TimeoutError) as error:
            return {"ok": False, "message": f"连接未就绪：{error or '建立连接超时'}"}
        finally:
            await client.close()

    async def _tasks(self, owner):
        return project_tasks(await self.host.store.journal(owner).snapshot(owner))

    async def _fact(self, owner, task, action, data, *, key, wake=False, notify=True):
        if action != "delegated":
            work = (await self._tasks(owner))[task]
            data = {"agent_name": work.agent_name, "project": work.project, **data}
        fact_type = f"{SOURCE}.{action}"
        identity = f"{task}:{action}:{key}"
        arguments = {"fact_type": fact_type, "data": {"task": task, **data}, "source": SOURCE,
                     "delivery_id": identity, "causation_id": task, "requests_decision": wake}
        await self.host.store.journal(owner).accept_delivery(EventDraft(
            event_id=identity, session_id=owner, payload=DomainFactCommitted(fact_type, arguments["data"], requests_decision=wake),
            occurred_at=datetime.now(UTC), causation_id=task, delivery=DeliveryIdentity(SOURCE, identity)))
        if wake and notify and not self.closing:
            notification = asyncio.create_task(self._notify(owner, arguments))
            self.host._track(owner, notification)

    async def _notify(self, owner, arguments):
        while not self.closing and owner not in self.host.intentionally_stopped:
            try:
                await self.host.request("fact", owner, arguments)
                return
            except AgentDeletedError:
                return
            except WorkerFailed:
                await asyncio.sleep(5)

    async def operate(self, operation, owner, arguments, *, actor="bot"):
        events = await self.host.store.journal(owner).snapshot(owner)
        if project_finish(events) is not None or project_returned(events):
            return failure("CHILD_FINISHED", "这条工作线正在结束或已经结束，不能继续外部任务。")
        if operation == DELEGATE:
            return await self.delegate(owner, arguments)
        if operation == DECIDE:
            return await self.decide(owner, arguments, actor=actor)
        identity = (owner, arguments["task"])
        async with self.locks.setdefault(identity, asyncio.Lock()):
            tasks = await self._tasks(owner)
            task = tasks.get(identity[1])
            if task is None:
                return failure("EXTERNAL_TASK_NOT_FOUND", "这位 Bot 没有这项外部任务。")
            live = self.live.get(identity)
            if live is not None:
                await self._stop(live, actor, arguments["command_id"])
            if operation == STOP:
                return {"ok": True, "code": "EXTERNAL_STOPPED", "data": {"task": task.task,
                        "message": "当前工作已停止，已经产生的修改不会撤销。"}}
            if operation != INSTRUCT:
                raise ValueError(f"unknown external operation: {operation}")
            task = (await self._tasks(owner))[task.task]
            if task.session_id is None or not task.resumable:
                return failure("EXTERNAL_CANNOT_CONTINUE", "这项任务无法继续原会话。先核对已产生的修改，再决定是否重新派单。", task=task.task)
            return await self._launch(owner, task, arguments["text"], actor)

    async def delegate(self, owner, arguments):
        identity = (owner, arguments["command_id"])
        async with self.locks.setdefault(identity, asyncio.Lock()):
            if identity[1] in await self._tasks(owner):
                return failure("EXTERNAL_ALREADY_DELEGATED", "这项任务已经派出，请依据原任务通知继续。", task=identity[1])
            try:
                agent = self.registry.require(arguments["agent"])
            except ExternalAgentNotFound as error:
                return failure("EXTERNAL_AGENT_NOT_FOUND", str(error))
            parent = project_task(await self.host.store.journal(owner).snapshot(owner))
            bot = await self.host.agents.by_session(owner if parent is None else parent.parent_session_id)
            if bot is None:
                return failure("EXTERNAL_REQUIRES_BOT", "外部任务需要由 Bot 派单。")
            project = next((p for p in bot.projects if p.name == arguments["project"]), None)
            if project is None:
                return failure("EXTERNAL_PROJECT_NOT_FOUND", "请选择已挂载到这位 Bot 的项目名称。")
            directory = project.worktree
            if parent is not None:
                directory, branch = subtask_worktree_location(Path(project.worktree), owner)
                await self.host.child_fact(owner, "subagent.worktree", project.workspace_id, {
                    "workspace_id": project.workspace_id, "name": project.name,
                    "worktree": str(directory), "branch": branch})
                try:
                    directory, branch = await subtask_worktree(Path(project.worktree), owner, self.host.agent_worktrees.git)
                except SubtaskWorktreeError as error:
                    return failure("SUBTASK_WORKTREE_FAILED", str(error))
                self.host.events.register_branch(branch, owner)
            await self._fact(owner, identity[1], "delegated", {
                "agent": agent.id, "agent_name": agent.name, "project": project.name,
                "directory": str(directory), "brief": arguments["brief"]}, key="initial")
            task = (await self._tasks(owner))[identity[1]]
            return await self._launch(owner, task, f"{bot.name} · {arguments['brief']}", "bot")

    async def _launch(self, owner, task, text, actor):
        events = await self.host.store.journal(owner).snapshot(owner)
        if project_finish(events) is not None or project_returned(events):
            return failure("CHILD_FINISHED", "这条工作线正在结束或已经结束，不能启动外部执行。")
        try:
            agent = self.registry.require(task.agent)
        except ExternalAgentNotFound as error:
            return failure("EXTERNAL_AGENT_NOT_FOUND", str(error), task=task.task)
        number = task.round + 1
        await self._fact(owner, task.task, "input", {"round": number, "text": text, "actor": actor}, key=str(number))
        live = LiveRound(owner, task.task, number, asyncio.get_running_loop().create_future())
        identity = (owner, task.task)
        if identity in self.live:
            raise ValueError("external task already has a live round")
        self.live[identity] = live
        live.runner = asyncio.create_task(self._run(live, task, agent, text), name=f"external:{task.task}:{number}")
        live.runner.add_done_callback(lambda _runner: self.live.pop(identity))
        self.host._track(owner, live.runner)
        done, _ = await asyncio.wait((live.ready, live.runner), return_when=asyncio.FIRST_COMPLETED)
        if live.ready in done:
            return live.ready.result()
        await live.runner
        raise RuntimeError("external round ended without its setup result")

    async def _progress(self, live, update):
        if update.sessionId != live.session_id:
            raise AcpProtocolError("外部 Agent 的进度不属于这项任务。")
        data = update.update
        if data.get("sessionUpdate") == "agent_message_chunk":
            content = data["content"]
            if content.get("type") == "text":
                live.reply.append(content["text"])
        if data["sessionUpdate"] in {"tool_call", "tool_call_update"}:
            live.files.update(location["path"] for location in data.get("locations", []))
            live.files.update(content["path"] for content in data.get("content", []) if content["type"] == "diff")
        if self.progress_sink is not None:
            result = self.progress_sink(live.owner, {"task": live.task, "round": live.number, "update": data})
            if isawaitable(result):
                await result

    async def _permission(self, live, request_id, request):
        if request.sessionId != live.session_id:
            raise AcpProtocolError("外部 Agent 的操作请求不属于这项任务。")
        token = base64.urlsafe_b64encode(json.dumps(request_id, ensure_ascii=False).encode()).decode().rstrip("=")
        identity = f"{live.task}:{live.number}:{token}"
        async with live.gate:
            if live.stopping:
                return {"outcome": {"outcome": "cancelled"}}
            future = asyncio.get_running_loop().create_future()
            if identity in live.permissions:
                raise AcpProtocolError("外部 Agent 重复发送了操作请求。")
            live.permissions[identity] = future
            await self._fact(live.owner, live.task, "permission", {"round": live.number, "request": identity,
                "operation": {key: value for key, value in request.toolCall.model_dump(exclude_none=True, exclude_unset=True).items()
                    if key in {"title", "kind", "locations", "rawInput", "content"}},
                "options": [o.model_dump() for o in request.options]}, key=identity, wake=True)
        return await future

    async def decide(self, owner, arguments, *, actor):
        tasks = await self._tasks(owner)
        match = next(((task, task.requests[arguments["request"]]) for task in tasks.values()
                      if arguments["request"] in task.requests), None)
        if match is None:
            return failure("EXTERNAL_REQUEST_EXPIRED", "这个操作请求不存在或已经失效。")
        task, request = match
        live = self.live.get((owner, task.task))
        if live is None:
            return failure("EXTERNAL_REQUEST_EXPIRED", "这个操作请求已经失效，请依据任务的最新状态继续。")
        async with live.gate:
            request = (await self._tasks(owner))[task.task].requests[request.id]
            future = live.permissions.get(request.id)
            if live.stopping or request.status not in {"bot", "user"} or future is None or future.done():
                return failure("EXTERNAL_REQUEST_EXPIRED", "这个操作请求已处理或失效。")
            if actor == "bot" and request.status != "bot":
                return failure("EXTERNAL_USER_DECISION_REQUIRED", "该请求已交给用户，请等待用户在卡片上决定。")
            decision = arguments["decision"]
            if actor == "bot" and decision not in {"allow_once", "reject_once", "user"}:
                return failure("EXTERNAL_ONCE_ONLY", "Bot 只能允许一次、拒绝一次，或交给用户。")
            if actor == "user" and request.status != "user":
                return failure("EXTERNAL_NOT_ESCALATED", "这项请求尚未交给用户。")
            option = None if decision == "user" else next((o for o in request.options
                if (o["kind"] == decision if actor == "bot" else o["optionId"] == decision)), None)
            if decision != "user" and option is None:
                return failure("EXTERNAL_OPTION_UNAVAILABLE", "外部 Agent 没有提供这个选项。")
            await self._fact(owner, task.task, "decision", {"round": live.number, "request": request.id,
                "decision": "user" if option is None else option["kind"], "actor": actor, "reason": arguments["reason"]},
                key=f"{request.id}:{actor}", wake=actor == "user")
            if option is not None:
                future.set_result({"outcome": {"outcome": "selected", "optionId": option["optionId"]}})
            return {"ok": True, "code": "EXTERNAL_REQUEST_DECIDED", "data": {
                "request": request.id, "message": "已交给用户决定。" if decision == "user" else "已决定。"}}

    async def _expire(self, live):
        for request, future in live.permissions.items():
            if not future.done():
                await self._fact(live.owner, live.task, "expired", {"round": live.number, "request": request}, key=request)
                future.set_result({"outcome": {"outcome": "cancelled"}})

    async def _stop(self, live, actor, command):
        async with live.gate:
            live.stopping = True
            await self._fact(live.owner, live.task, "stop", {"round": live.number, "actor": actor}, key=command)
            await self._expire(live)
        try:
            async with asyncio.timeout(CANCEL_SECONDS):
                if live.session_id is not None:
                    await live.client.notify("session/cancel", {"sessionId": live.session_id})
                await asyncio.shield(live.runner)
        except (TimeoutError, AcpDisconnected):
            await live.client.close()
            await live.runner

    async def _run(self, live, task, agent, text):
        client = live.client = AcpConnection(lambda update: self._progress(live, update),
                                            lambda identity, request: self._permission(live, identity, request))
        action, reason, message = "unknown", None, "结果未知，可能已产生修改。请先核对现场，再决定是否继续。"
        setup_result = None
        capabilities = None
        try:
            try:
                async with asyncio.timeout(SETUP_SECONDS):
                    log_dir = self.host.home.state_root / "external_rounds" / hashlib.sha256(f"{live.owner}:{live.task}:{live.number}".encode()).hexdigest()
                    capabilities = await client.start(agent, Path(task.directory), self.host.command_environment, log_dir)
                    if task.session_id is None:
                        opened = parse(SessionOpened, await client.call("session/new", {"cwd": task.directory, "mcpServers": []}))
                        live.session_id = opened.sessionId
                    else:
                        live.session_id = task.session_id
                        await client.call("session/resume", {"sessionId": task.session_id, "cwd": task.directory, "mcpServers": []})
                    await client.call("session/set_mode", {"sessionId": live.session_id, "modeId": agent.mode})
                    await self._fact(live.owner, live.task, "started", {"round": live.number,
                        "session_id": live.session_id, "resumable": capabilities.resumable}, key=str(live.number))
                live.ready.set_result({"ok": True, "code": "EXTERNAL_ACCEPTED", "data": {
                    "task": live.task, "agent": task.agent_name, "project": task.project,
                    "message": f"已交给 {task.agent_name}，需要决定或本轮结束时会收到通知。"}})
                stopped = parse(PromptStopped, await client.call("session/prompt", {"sessionId": live.session_id,
                    "prompt": [{"type": "text", "text": text}]}))
                action, reason, message = "finished", stopped.stopReason, None
            except AcpRequestError as error:
                if error.session_in_use:
                    action, message = "unavailable", "会话已被其他客户端占用。请稍后再试，或先询问用户；不要重复派单。"
                    setup_result = failure("EXTERNAL_SESSION_IN_USE", message, task=live.task)
                elif error.authentication_required:
                    action, message = "unavailable", "外部 Agent 尚未登录，请先完成它的本机登录。"
                    setup_result = failure("EXTERNAL_AUTH_REQUIRED", message, task=live.task)
                else:
                    raise
            except (FileNotFoundError, PermissionError) as error:
                action, message = "unavailable", f"无法启动外部 Agent：{error}"
                setup_result = failure("EXTERNAL_UNAVAILABLE", message, task=live.task)
            except (AcpDisconnected, AcpProtocolError, TimeoutError):
                if live.stopping:
                    action, reason, message = "finished", "cancelled", "当前工作已停止，已经产生的修改不会撤销。"
            except asyncio.CancelledError:
                if not self.closing:
                    raise
        finally:
            async with live.gate:
                live.stopping = True
                await self._expire(live)
            try:
                if live.session_id is not None and not client.closed and capabilities is not None and capabilities.closeable:
                    try:
                        async with asyncio.timeout(CLOSE_SECONDS):
                            await client.call("session/close", {"sessionId": live.session_id})
                    except (TimeoutError, AcpDisconnected):
                        pass
            finally:
                await client.close()
        await self._fact(live.owner, live.task, action, {"round": live.number, "reply": "".join(live.reply),
            "stop_reason": reason, "files": sorted(live.files), "message": message}, key=str(live.number), wake=True)
        if self.progress_sink is not None:
            changed = self.progress_sink(live.owner, {"task": live.task, "round": live.number, "update": None})
            if isawaitable(changed):
                await changed
        if not live.ready.done():
            live.ready.set_result(setup_result or failure("EXTERNAL_RESULT_UNKNOWN", message, unknown=True, task=live.task))

    async def restore(self, owner, events):
        changed = False
        for task in project_tasks(events).values():
            if task.status not in {"starting", "running", "stopping"}:
                continue
            for request in task.requests.values():
                if request.status in {"bot", "user"}:
                    await self._fact(owner, task.task, "expired", {"round": task.round, "request": request.id}, key=request.id)
            await self._fact(owner, task.task, "unknown", {"round": task.round, "reply": "", "stop_reason": None,
                "files": [], "message": "执行被中断，结果未知，可能已修改文件；请先核对现场。"}, key=str(task.round), wake=True, notify=False)
            changed = True
        return changed

    async def close(self):
        self.closing = True
        rounds = tuple(self.live.values())
        for live in rounds:
            live.runner.cancel()
        for live in rounds:
            await live.runner

    async def stop_owner(self, owner):
        for identity, live in tuple(self.live.items()):
            if live.owner == owner:
                async with self.locks.setdefault(identity, asyncio.Lock()):
                    if self.live.get(identity) is live:
                        await self._stop(live, "user", "owner_deleted")

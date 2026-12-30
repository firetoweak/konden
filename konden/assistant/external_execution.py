"""Journal-owned external work, its model surface and read-only projections."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from konden.assistant.annotations import AnnotationRef
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.assistant.workspaces import delegation_directory
from konden.external_execution.registry import ExternalAgentRegistry
from konden.filesystem import FileAccess
from konden.runtime import DomainFactCommitted, ToolBinding
from konden.runtime.json_values import thaw_value
from konden.tools.spec import PydanticParameters

SOURCE = "external.execution"
CATALOG = f"{SOURCE}.catalog"
DELEGATE = "delegate_external"
INSTRUCT = "instruct_external"
STOP = "stop_external"
DECIDE = "decide_external_request"
TOOLS = (DELEGATE, INSTRUCT, STOP, DECIDE)


class Arguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class ExternalInput(Arguments):
    annotations: list[AnnotationRef] = Field(default_factory=list, description="按需转交所选批注的位置、摘录、意见及附图。附图在启动目录留下副本，无需在 attachments 重复列出。不会附上原文件。")
    attachments: list[str] = Field(default_factory=list, description="按顺序列出本轮要转交的图片或文件 id，仅限当前会话收到的附件。副本会保留在任务启动目录下。")


class Delegate(ExternalInput):
    brief: str = Field(min_length=1, pattern=r"\S", description="任务目标、必要背景、约束和验收要求；需要独立分支或 worktree 时明确要求或先自行建立。")
    cwd: str | None = Field(default=None, description="已存在的启动目录，支持相对当前工作目录或本机绝对路径（只读材料目录除外）；省略时为当前工作目录。")
    agent: str | None = Field(default=None, min_length=1)


class Instruct(ExternalInput):
    task: str = Field(min_length=1, description="派单返回或任务通知中的 task。")
    text: str = Field(min_length=1)


class Stop(Arguments):
    task: str = Field(min_length=1, description="派单返回或任务通知中的 task。")


class Decide(Arguments):
    request: str = Field(min_length=1, description="操作请求通知中的 request。")
    decision: Literal["allow_once", "reject_once", "user"]
    reason: str = Field(min_length=1, description="说明作出这项决定的依据。")


_CONTRACTS = {
    DELEGATE: (Delegate, "把执行任务交给外部 Agent。会话建立后即返回；完成、需要决定或结果未知时会收到通知，无需等待或重复派单。"),
    INSTRUCT: (Instruct, "补充或更改外部任务的指令。会先停下当前工作，再按新指令继续；已产生的修改不会撤销。"),
    STOP: (Stop, "停止外部任务的当前工作，包括正在运行的命令。已经产生的修改不会撤销。"),
    DECIDE: (Decide, "对外部 Agent 的操作请求允许一次、拒绝一次，或交给用户决定。可先用文件或命令工具核对现场；用户的文字回复不能代替卡片上的授权。"),
}


def bindings(transport, files: FileAccess) -> dict[str, ToolBinding]:
    def bind(name, model):
        async def handle(context, arguments):
            try:
                parsed = model.model_validate(thaw_value(arguments))
            except ValidationError as error:
                return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(error)}
            if isinstance(parsed, Delegate):
                directory = delegation_directory(files, "." if parsed.cwd is None else parsed.cwd)
                if isinstance(directory, dict):
                    return directory
                parsed = parsed.model_copy(update={"cwd": str(directory)})
            return await transport(name, context.session_id, {**parsed.model_dump(), "command_id": context.command_id})
        return ToolBinding(handle)
    return {name: bind(name, contract[0]) for name, contract in _CONTRACTS.items()}


def schema_groups(events) -> list[tuple[int, str, list[dict]]]:
    catalog = None
    default_id = None
    first_catalog_seq: int | None = None
    first_task_seq: int | None = None
    for event in events:
        if isinstance(event.payload, DomainFactCommitted):
            if event.payload.fact_type == CATALOG:
                data = event.payload.data
                catalog = data["agents"]
                default_id = data.get("default")
                if catalog and first_catalog_seq is None:
                    first_catalog_seq = event.sequence
            elif event.payload.fact_type == f"{SOURCE}.delegated" and first_task_seq is None:
                first_task_seq = event.sequence

    def build_tool(name: str) -> dict:
        model, description = _CONTRACTS[name]
        parameters = PydanticParameters(model).schema()
        if name == DECIDE and events[0].session_id != MAIN_SESSION_ID:
            description = "在已有授权内允许一次或拒绝一次。需要用户参与时先拒绝或停止外部任务，按委派要求汇报。"
            parameters["properties"]["decision"]["enum"] = ["allow_once", "reject_once"]
        if name == DELEGATE:
            names_text = "、".join(f"{a['agent']}（{a['name']}）" for a in catalog)
            default_entry = next((a for a in catalog if a["agent"] == default_id), None)
            if len(catalog) == 1:
                agent_desc = f"选择外部助手。当前可用：{names_text}（可省略）。"
            elif default_entry is not None:
                agent_desc = (
                    f"选择外部助手。可选：{names_text}。"
                    f"当前默认：{default_entry['agent']}（{default_entry['name']}）；"
                    "用户未要求切换时省略或使用默认，不要擅自改用其他外部助手。"
                )
            else:
                agent_desc = f"选择外部助手。可选：{names_text}。当前未设定默认外部助手，请明确指定。"
            parameters["properties"]["agent"] = {
                "type": "string", "enum": [a["agent"] for a in catalog],
                "description": agent_desc,
            }
            if len(catalog) > 1 and default_entry is None:
                parameters["required"].append("agent")
        return {"type": "function", "function": {
            "name": name, "description": description, "parameters": parameters,
        }}

    groups: list[tuple[int, str, list[dict]]] = []
    if catalog and first_catalog_seq is not None:
        groups.append((first_catalog_seq, f"{SOURCE}:delegate", [build_tool(DELEGATE)]))
    if project_tasks(events) and first_task_seq is not None:
        groups.append((first_task_seq, f"{SOURCE}:tasks", [build_tool(name) for name in (INSTRUCT, STOP, DECIDE)]))
    return groups


def schemas(events) -> list[dict]:
    return [tool for _seq, _key, tools in schema_groups(events) for tool in tools]


async def observe_catalog(runtime, session_id, registry: ExternalAgentRegistry, *, env=None):
    events = await runtime.snapshot(session_id)
    previous = next((event for event in reversed(events)
                     if isinstance(event.payload, DomainFactCommitted) and event.payload.fact_type == CATALOG), None)
    current = registry.catalog(env=env)
    if previous is None and not current["agents"]:
        return
    previous_state = None
    if previous is not None:
        raw = thaw_value(previous.payload.data)
        previous_state = {"agents": raw["agents"], "default": raw.get("default")}
    if previous_state != current:
        revision = hashlib.sha256(json.dumps(current, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        await runtime.receive_domain_fact(session_id, CATALOG, current, source=SOURCE,
            delivery_id=f"catalog:{'initial' if previous is None else previous.event_id}:{revision}", requests_decision=False)


@dataclass(slots=True)
class ExternalRequest:
    id: str
    task: str
    round: int
    operation: dict
    options: list[dict]
    status: str = "bot"
    reason: str | None = None


@dataclass(slots=True)
class ExternalTask:
    task: str
    agent: str
    agent_name: str
    directory: str
    brief: str
    preferences: dict[str, str] | None = None
    round: int = 0
    status: str = "starting"
    session_id: str | None = None
    resumable: bool = False
    reply: str = ""
    stop_reason: str | None = None
    files: list[str] = field(default_factory=list)
    requests: dict[str, ExternalRequest] = field(default_factory=dict)
    message: str | None = None
    instructions: list[dict] = field(default_factory=list)

    def for_web(self):
        return {"task": self.task, "agent": self.agent_name, "directory": self.directory,
                "brief": self.brief, "round": self.round, "status": self.status,
                "reply": self.reply, "stop_reason": self.stop_reason, "files": self.files,
                "message": self.message, "can_continue": self.session_id is not None and self.resumable,
                "instructions": self.instructions,
                "requests": [{"request": r.id, "operation": r.operation, "options": r.options,
                              "status": r.status, "reason": r.reason} for r in self.requests.values()
                             if r.status in {"bot", "user"}]}


def source_task(events, path: str, version: str) -> str | None:
    """A version shared by multiple tasks has no unambiguous origin."""
    matches = {
        event.payload.data["task"]
        for event in events
        if isinstance(event.payload, DomainFactCommitted)
        and event.payload.fact_type == f"{SOURCE}.finished"
        and event.payload.data.get("file_versions", {}).get(path) == version
    }
    return next(iter(matches)) if len(matches) == 1 else None


def project_tasks(events) -> dict[str, ExternalTask]:
    tasks = {}
    for event in events:
        fact = event.payload
        if not isinstance(fact, DomainFactCommitted) or not fact.fact_type.startswith(SOURCE + ".") or fact.fact_type == CATALOG:
            continue
        action = fact.fact_type.removeprefix(SOURCE + ".")
        data = thaw_value(fact.data)
        identity = data["task"]
        if event.causation_id != identity:
            raise ValueError("external fact does not belong to the delegation")
        if action == "delegated":
            if identity in tasks:
                raise ValueError("duplicate external delegation")
            data.pop("project", None)
            tasks[identity] = ExternalTask(**data)
            continue
        task = tasks[identity]
        if action == "input":
            if data["round"] != task.round + 1:
                raise ValueError("external round is not sequential")
            if task.round and task.status in {"starting", "running", "stopping"}:
                raise ValueError("concurrent external round")
            task.round, task.status, task.message = data["round"], "starting", None
            task.reply, task.stop_reason, task.files = "", None, []
            task.instructions.append({"text": data["text"], "actor": data["actor"], "round": task.round})
            continue
        if data["round"] != task.round:
            raise ValueError("external fact refers to a different round")
        if action == "started":
            if task.status != "starting":
                raise ValueError("external round already started")
            task.session_id, task.resumable, task.status = data["session_id"], data["resumable"], "running"
        elif action == "permission":
            if data["request"] in task.requests or task.status != "running":
                raise ValueError("invalid external permission request")
            task.requests[data["request"]] = ExternalRequest(data["request"], identity, task.round, data["operation"], data["options"])
        elif action == "decision":
            request = task.requests[data["request"]]
            if request.status not in {"bot", "user"} or (data["actor"] == "bot" and request.status != "bot"):
                raise ValueError("external request already decided")
            if data["actor"] == "bot" and data["decision"] not in {"user", "allow_once", "reject_once"}:
                raise ValueError("Bot cannot remember external permissions")
            request.status, request.reason = ("user" if data["decision"] == "user" else "decided"), data["reason"]
        elif action == "expired":
            task.requests[data["request"]].status = "expired"
        elif action == "stop":
            task.status = "stopping"
        elif action in {"finished", "unknown", "unavailable"}:
            if any(r.status in {"bot", "user"} for r in task.requests.values()):
                raise ValueError("external round ended with an undecided request")
            task.status = {"finished": "ended", "unknown": "unknown", "unavailable": "unavailable"}[action]
            task.reply, task.stop_reason, task.files = data["reply"], data["stop_reason"], data["files"]
            task.message = data["message"]
        else:
            raise ValueError(f"unknown external execution fact: {action}")
    return tasks


def fact_for_model(fact):
    data = thaw_value(fact.data)
    action = fact.fact_type.removeprefix(SOURCE + ".")
    allowed = {"task", "agent_name", "directory", "brief", "round", "text", "actor", "request", "operation",
               "decision", "reason", "reply", "stop_reason", "files", "message"}
    shown = {key: value for key, value in data.items() if key in allowed}
    if action == "permission":
        shown["choices"] = [option["kind"] for option in data["options"] if option["kind"] in {"allow_once", "reject_once"}]
        shown["notice"] = "以上是对方提供的单次选项。核对现场和授权后按 decide_external_request 的说明处理。"
    elif action == "finished":
        shown["notice"] = "外部 Agent 已结束本轮工作，请核对成果再决定下一步。"
    elif action == "unknown":
        shown["notice"] = "结果未知，可能已经修改文件。先核对现场，需要继续时补充指令，不要重复派单。"
    return shown

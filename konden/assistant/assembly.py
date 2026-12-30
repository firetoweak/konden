from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
import sys

from konden.assistant import (
    event_tools,
    external_execution,
    history_tools,
)
from konden.assistant.agent_messages import (
    FILE_SCHEMA,
    MESSAGE_SCHEMAS,
    SEND_FILE,
    SEND_MESSAGE,
    file_binding,
    message_bindings,
)
from konden.assistant.artifacts import FileArtifactGateway
from konden.assistant.attachments import (
    READ_IMAGE_SCHEMA,
    AttachmentGateway,
    read_image_binding,
)
from konden.assistant.authorizations import (
    AUTHORIZATION_TOOLSET,
    LIST_AUTHORIZATIONS,
    REQUEST_AUTHORIZATION,
    authorization_bindings,
    authorization_schemas,
    authorization_store,
)
from konden.assistant.builtin_tools import build_builtin_tools
from konden.assistant.catalog import CapabilityCatalog
from konden.assistant.clarification import (
    ASK_USER,
    Question,
    TimedQuestion,
    ask_user_schema,
    clarification_binding,
)
from konden.assistant.cli import CliToolAdapter
from konden.assistant.compact.core import (
    FIND_HISTORY,
    SUBMIT,
    CompactBoundary,
    CompactContext,
)
from konden.assistant.content import READ_CONTENT, READ_CONTENT_SCHEMA
from konden.assistant.context.memory import MemoryContext
from konden.assistant.context.projection import (
    ModelContextProjector,
    ModelContextSettings,
)
from konden.assistant.context.prompt import (
    DEFAULT_ASSISTANT_PROMPT,
    DELEGATE_PROMPT,
    environment_prompt,
)
from konden.assistant.control import AssistantControlPlane
from konden.assistant.decision import (
    JournalBackedLlmDecisionMaker,
    bind_executor_tools,
    with_command_interrupts,
)
from konden.assistant.delivery import (
    PreviewEmitter,
)
from konden.assistant.experience import (
    is_dream,
)
from konden.assistant.host.command_port import WorkerCommandPort
from konden.assistant.host.inbox import PendingInboxStore
from konden.assistant.host.session_store import SessionStore
from konden.assistant.loop_guard import LoopGuard
from konden.assistant.management import (
    ManagementDomain,
    ManagementSurface,
    ResidentTool,
)
from konden.assistant.mcp import McpToolsetAdapter, description_binding
from konden.assistant.model_trace import SqliteModelTraceGateway
from konden.assistant.panel import bind_panel
from konden.assistant.personal_memory import (
    PERSONAL_MEMORY_SCHEMAS,
    delegated_memory_schemas,
    personal_memory_bindings,
    personal_memory_store,
)
from konden.assistant.rest import REST, REST_SCHEMA, rest_binding
from konden.assistant.runner import SessionScheduler
from konden.assistant.session_tools import (
    DELEGATE_GUIDANCE,
    MAIN_SESSION_ID,
    SEND,
    SESSION_GUIDANCE,
    SessionTools,
)
from konden.assistant.sessions import AssistantSessions
from konden.assistant.skills import SkillToolAdapter
from konden.assistant.toolsets import (
    LOAD_TOOLSET,
    LOAD_TOOLSET_DESCRIPTION,
    BoundToolset,
    ToolsetDescriptor,
    ToolSurface,
    load_toolset_binding,
    loaded_handler,
)
from konden.automation.routine_tool import (
    ROUTINE_SCHEMAS,
    routine_bindings,
)
from konden.automation.tool import (
    CANCEL_SCHEDULE,
    CANCEL_SCHEDULE_SCHEMA,
    SCHEDULE_ONCE,
    SCHEDULE_ONCE_SCHEMA,
    cancel_schedule_binding,
    schedule_once_binding,
)
from konden.cli.composition import CliAssembly, build_cli
from konden.config import AssistantConfig, assistant_config_from_app, load_app_config
from konden.events.tool import TOOLS as EVENT_TOOLS
from konden.events.tool import bindings as event_bindings
from konden.external_execution.registry import ExternalAgentRegistry
from konden.filesystem.workspace import FileWorkspace
from konden.mcp.composition import McpAssembly, build_mcp
from konden.mcp.management_tools import UPDATE_DESCRIPTION
from konden.paths import KondenHome, runtime_data_root
from konden.runtime import AgentRuntime, ToolBinding, ToolTerminal
from konden.skills.composition import SkillAssembly, build_skills
from konden.skills.summarizer import LlmSkillDiffSummarizer


@dataclass(frozen=True, slots=True)
class AssistantAssembly:
    runtime: AgentRuntime
    scheduler: SessionScheduler
    sessions: AssistantSessions
    bindings: dict[str, ToolBinding]
    surface: ToolSurface
    mcp: McpAssembly
    skills: SkillAssembly
    cli: CliAssembly
    control: AssistantControlPlane
    catalog: CapabilityCatalog
    read_attachment: Callable[[str], bytes]
    compact: CompactBoundary | None = None


def _builtin_toolsets(
    builtin_tools, *, automation: bool, delegated: bool,
) -> list[BoundToolset]:
    files = {schema["function"]["name"]: schema for schema in builtin_tools.schemas}
    groups = [
        BoundToolset(ToolsetDescriptor("builtin:search", "按名称查找文件和目录，或用正则搜索文本。可包含隐藏项和被忽略的文件。"),
                     [files["glob"], files["grep"]]),
        BoundToolset(ToolsetDescriptor("builtin:edit", "创建或覆盖文本文件，按原文一次替换同一文件中的多处内容。"),
                     [files[name] for name in ("write_file", "apply_patch")]),
        BoundToolset(ToolsetDescriptor("builtin:memory", (
            "读取共享记忆，按关键词跨会话搜索经历，或按会话、引用追溯原始交流。"
            if delegated else "读写共享记忆，按关键词跨会话搜索经历，或按会话、引用追溯原始交流。"
        )), delegated_memory_schemas() if delegated else PERSONAL_MEMORY_SCHEMAS),
        BoundToolset(ToolsetDescriptor(AUTHORIZATION_TOOLSET, (
            "只读查看用户已批准的长期授权约定。"
            if delegated else "查看用户已批准的长期授权约定，或在需要高权限/长期代理操作时向用户发起授权申请。"
        )), authorization_schemas(delegated=delegated)),
    ]
    if "execute_command" in files:
        groups.append(BoundToolset(
            ToolsetDescriptor("builtin:commands", "执行命令或 CLI，支持直接返回文字和图片，可在同一次命令中生成并查看图表、截图等视觉结果。可管理后台命令。"),
            [files[name] for name in ("execute_command", "list_commands", "read_command", "stop_command")],
        ))
    if automation:
        groups.append(BoundToolset(
            ToolsetDescriptor("builtin:reminders", "给自己安排或取消一次性唤醒，到时重新判断。"),
            [SCHEDULE_ONCE_SCHEMA, CANCEL_SCHEDULE_SCHEMA],
        ))
        groups.append(BoundToolset(
            ToolsetDescriptor("builtin:routines", "按时间表或固定间隔重复唤醒并检查任务。可查看、修改、暂停、恢复或删除例行任务。"),
            () if delegated else ROUTINE_SCHEMAS,
        ))
    return groups


async def build_assistant_assembly(
    config: AssistantConfig,
    sink,
    journal,
    *,
    session_id: str,
    workspace: FileWorkspace,
    personal_directory: Path,
    command_environment: Mapping[str, str] | None = None,
    context_usage_sink: Callable[[str, int, int], None] | None = None,
    tool_progress_sink=None,
    thinking_sink=None,
    session_failed_sink: Callable[[str, str], Awaitable[None] | None] | None = None,
    scheduler_factory=SessionScheduler,
    compact_transport=None,
    automation_transport=None,
    event_transport=None,
    command_transport=None,
    external_transport=None,
    session_tools: SessionTools | None = None,
    history_store=None,
    home: KondenHome | None = None,
) -> AssistantAssembly:
    sessions_root = runtime_data_root() if home is None else home.runtime_sessions_root
    home = KondenHome.default() if home is None else home
    attachment_gateway = AttachmentGateway(sessions_root)
    attachments = attachment_gateway.for_session(session_id)
    commands = (WorkerCommandPort(command_transport, session_id)
                if sys.platform in {"win32", "linux", "darwin"} and command_transport is not None else None)
    builtin_tools = await build_builtin_tools(
        workspace, materials_root=attachments.files.materials,
        command_environment=command_environment,
        commands=commands,
    )
    command_interrupts = builtin_tools.command_interrupts
    command_interrupts.launch_control = commands

    settings = ModelContextSettings()
    gateway = FileArtifactGateway(sessions_root)
    trace_gateway = SqliteModelTraceGateway(sessions_root)
    projector = ModelContextProjector(
        gateway=gateway,
        attachments=attachment_gateway,
        settings=settings,
    )
    home.initialize()
    personal_memory = personal_memory_store(home)
    authorizations = authorization_store(home)
    memory = MemoryContext(personal_memory)
    memory_tools = personal_memory_bindings(
        personal_memory, session_id, SessionStore(sessions_root),
        inbox=PendingInboxStore(home.state_root / "inbox.sqlite"),
    )
    mcp = build_mcp(
        home,
        task_root=workspace.task_root,
        main_session=(session_id == MAIN_SESSION_ID),
    )

    compact_context = CompactContext(
        session_id,
        await journal.snapshot(session_id),
        projector,
        compact_transport,
    )
    if compact_context.is_reader:
        # The reader may resume in another process. Only the connection stays live.
        config = AssistantConfig(llm=config.llm, **compact_context.request["model_settings"])

    def operation_model() -> tuple[str, str | None]:
        if config.use_model_settings:
            profile = load_app_config(home.config_path).computer_use
            if profile is None:
                return "", None
            return profile.model, profile.reasoning_effort
        return config.model_name, config.reasoning_effort

    def current_config() -> AssistantConfig:
        if config.use_model_settings:
            return assistant_config_from_app(load_app_config(home.config_path), config.llm)
        return config

    skills = build_skills(
        home,
        diff_summarizer=LlmSkillDiffSummarizer(current_config),
    )
    cli = build_cli(home)
    user_contact = session_tools is None or session_id == MAIN_SESSION_ID
    domains = (
        ManagementDomain(
            "mcp",
            "MCP Server 的发现、诊断、安装、更新与修复",
            mcp.management_specs,
            mcp.control_operations,
            (ResidentTool(LOAD_TOOLSET, LOAD_TOOLSET_DESCRIPTION),),
        ),
        ManagementDomain(
            "skill",
            "Skill 的查询、检查、安装、更新、启停与卸载",
            skills.management_specs,
            skills.control_operations,
            tuple(
                ResidentTool(spec.name, spec.description)
                for spec in skills.tool_catalog.tool_specs()
            ),
        ),
        ManagementDomain(
            "cli",
            "CLI 的登记、诊断、安装、更新与修复",
            cli.management_specs,
            cli.control_operations,
            tuple(
                ResidentTool(spec.name, spec.description)
                for spec in cli.tool_catalog.tool_specs()
            ),
        ),
    )
    if not user_contact:
        domains = tuple(replace(domain, control_operations=(), description="查询和诊断，需批准的操作请汇报给主线")
                        for domain in domains)
    operations = tuple(op for domain in domains for op in domain.control_operations)
    control = AssistantControlPlane(operations)
    management = ManagementSurface(domains, gateway, settings)
    skill_tools = SkillToolAdapter(skills, gateway, settings,
                                  project_root=workspace.task_root)
    cli_tools = CliToolAdapter(cli, gateway, settings)
    preview = PreviewEmitter(thinking_sink=thinking_sink)

    async def report_session_failed(session_id: str, text: str) -> None:
        if session_failed_sink is None:
            return
        observed = session_failed_sink(session_id, text)
        if isinstance(observed, Awaitable):
            await observed

    question_model = TimedQuestion if automation_transport is not None else Question
    groups = _builtin_toolsets(
        builtin_tools,
        automation=automation_transport is not None, delegated=not user_contact,
    )
    history = ()
    if history_store is not None:
        history = history_tools.tools(history_store, attachments)
        groups.append(BoundToolset(
            ToolsetDescriptor(history_tools.TOOLSET, "查对话消息和附件引用，跨对话搜索正文与问答，按消息追溯工具调用、后台结果和其他助手的汇报。"),
            [tool.schema() for tool in history],
        ))
    session_bindings = session_tools.bindings() if session_tools else rest_binding()
    surface = ToolSurface(
        bound_toolsets=groups,
        providers=(
            McpToolsetAdapter(mcp, attachments, bind=bind_panel(journal, session_id, sink, attachments, operation_model),
                              maintain_catalog=session_id == MAIN_SESSION_ID),
            *((event_tools.EventToolsetProvider(event_transport, session_id),) if event_transport is not None else ()),
        ),
        toolset_owners={
            **(dict.fromkeys(EVENT_TOOLS, event_tools.TOOLSET) if event_transport is not None else {}),
        },
        base_schemas=[
            *(schema for schema in builtin_tools.schemas if schema["function"]["name"] == "read_file"),
            *([ask_user_schema(question_model), *MESSAGE_SCHEMAS] if user_contact else []),
            *((FILE_SCHEMA,) if user_contact and session_tools else ()),
            *(session_tools.schemas if session_tools else [REST_SCHEMA]),
            READ_CONTENT_SCHEMA,
            READ_IMAGE_SCHEMA,
        ],
        reserved_names=(
            *builtin_tools.names(),
            *external_execution.TOOLS,
            READ_CONTENT,
            UPDATE_DESCRIPTION,
            "read_image",
            ASK_USER,
            LIST_AUTHORIZATIONS,
            REQUEST_AUTHORIZATION,
            *session_bindings,
            SEND_MESSAGE,
            SEND_FILE,
            FIND_HISTORY,
            SUBMIT,
            *management.names(),
            *management.resident_names(),
            *(operation.name for operation in operations),
        ),
        gateway=gateway,
        settings=settings,
        decorate_bindings=lambda bindings: _with_tool_progress(bindings, tool_progress_sink),
    )
    catalog = CapabilityCatalog(
        surface,
        skill_tools,
        cli_tools,
        management,
    )
    bindings = {
        **({ASK_USER: clarification_binding(journal, question_model, automation_transport, sink),
            **message_bindings(journal, sink)} if user_contact else {}),
        **({SEND_FILE: file_binding(journal, sink, attachments, workspace.task_root)}
           if user_contact and session_tools else {}),
        **session_bindings,
        **bind_executor_tools(
            builtin_tools,
            gateway,
            settings,
        ),
        **(external_execution.bindings(external_transport, builtin_tools.files) if external_transport is not None else {}),
        **memory_tools,
        **authorization_bindings(authorizations, journal, sink, delegated=not user_contact),
        **{tool.name: ToolBinding(loaded_handler(tool, gateway, settings)) for tool in history},
        **(routine_bindings(automation_transport) if automation_transport is not None else {}),
        **(event_bindings(event_transport) if event_transport is not None else {}),
        **(
            {
                SCHEDULE_ONCE: schedule_once_binding(automation_transport),
                CANCEL_SCHEDULE: cancel_schedule_binding(automation_transport),
            } if automation_transport is not None else {}
        ),
        **read_image_binding(journal, attachments),
        **load_toolset_binding(surface),
        **({UPDATE_DESCRIPTION: description_binding(journal, mcp.service.registry)} if session_id == MAIN_SESSION_ID else {}),
        **skill_tools.bindings(),
        **cli_tools.bindings(),
        **management.bindings(),
        **control.bindings(journal),
        **compact_context.bindings(),
    }
    if is_dream(session_id):
        bindings = {
            **memory_tools,
        **authorization_bindings(authorizations, journal, sink, delegated=not user_contact),
            SEND: bindings[SEND],
            SCHEDULE_ONCE: bindings[SCHEDULE_ONCE],
            CANCEL_SCHEDULE: bindings[CANCEL_SCHEDULE],
            **rest_binding(),
        }
    if "execute_command" in bindings:
        bindings["execute_command"] = with_command_interrupts(bindings["execute_command"], command_interrupts)
    bindings = _with_tool_progress(bindings, tool_progress_sink)
    bindings = {
        name: binding if name in (REST, SUBMIT) else replace(binding, decision_on_outcome=True)
        for name, binding in bindings.items()
    }
    prompt = DEFAULT_ASSISTANT_PROMPT
    if session_tools and user_contact:
        prompt += "\n\n" + SESSION_GUIDANCE
    elif session_tools and not is_dream(session_id):
        prompt = DELEGATE_PROMPT + "\n\n" + DELEGATE_GUIDANCE
    decision = JournalBackedLlmDecisionMaker(
        journal,
        current_config,
        system_prompt=prompt,
        read_attachment=compact_context.read_attachment if compact_context.is_reader else (
            attachments.read if session_tools else None),
        cache_session_id=home.runtime_sessions_root.as_uri() if session_tools or compact_context.is_reader else None,
        environment=environment_prompt(
            workspace.task_root,
            personal_directory=personal_directory,
        ),
        surface=surface,
        skill_tools=skill_tools,
        cli_tools=cli_tools,
        projector=projector,
        trace_gateway=trace_gateway,
        control=control,
        management=management,
        context_usage_sink=context_usage_sink,
        compact=compact_context,
        external_execution=external_transport is not None, event_subscriptions=event_transport is not None,
        loop_guard=LoopGuard(),
        preview=preview,
    )
    runtime = AgentRuntime(
        journal, decision, bindings,
        preempt_on_user_message=session_tools is not None and session_id == MAIN_SESSION_ID,
    )
    surface.attach(runtime)
    compact_context.runtime = runtime

    scheduler = scheduler_factory(
        runtime,
        session_id,
        session_failed=report_session_failed,
        preview=preview,
    )
    scheduler.command_interrupts = command_interrupts
    compact = None
    if compact_transport is not None:
        compact = CompactBoundary(
            runtime, decision, compact_context, current_config, compact_transport,
        )
        compact.scheduler = scheduler

        scheduler.propagate_failures = compact_context.is_reader and session_failed_sink is None
    sessions = AssistantSessions(
        runtime,
        surface,
        scheduler,
        control=control,
        management=management,
        catalog=None if is_dream(session_id) else catalog,
    )

    async def before_advance():
        if is_dream(session_id):
            await memory.observe(runtime, session_id)
            return True if compact is None else await compact.before_advance()
        if (not compact_context.is_reader
                and not (await runtime.state(session_id)).waiting_command_ids):
            await catalog.sync(runtime, session_id)
            if external_transport is not None:
                await external_execution.observe_catalog(runtime, session_id,
                    ExternalAgentRegistry(home.state_root / "external_agents.json"))
            await memory.observe(runtime, session_id)
        return True if compact is None else await compact.before_advance()

    scheduler.before_advance = before_advance

    return AssistantAssembly(
        runtime=runtime,
        scheduler=scheduler,
        sessions=sessions,
        compact=compact,
        bindings=bindings,
        surface=surface,
        mcp=mcp,
        skills=skills,
        cli=cli,
        control=control,
        catalog=catalog,
        read_attachment=(
            compact_context.read_attachment
            if compact_context.is_reader
            else attachments.read
        ),
    )


def _with_tool_progress(bindings, sink):
    if sink is None:
        return bindings
    projected = {}
    for name, binding in bindings.items():
        if name == REST:
            projected[name] = binding
            continue

        async def handler(context, arguments, _name=name, _handler=binding.handler):
            sink(context.session_id, "start", context.command_id, _name, arguments)
            try:
                result = await _handler(context, arguments)
            except BaseException:
                sink(context.session_id, "fail", context.command_id, _name, None)
                raise
            value = result.outcome.value if isinstance(result, ToolTerminal) else result
            sink(context.session_id, "finish", context.command_id, _name, value)
            return result

        projected[name] = replace(binding, handler=handler)
    return projected

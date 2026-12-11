from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
import sys

from konden.assistant import event_tools, external_execution, team
from konden.assistant.agent_messages import (
    MESSAGE_SCHEMAS,
    SEND_MESSAGE,
    message_bindings,
)
from konden.assistant.agent_tools import (
    AGENT_GIT_SCHEMAS,
    AGENT_GIT_TOOLS,
    agent_git_bindings,
)
from konden.assistant.agents import identity_for_model, project_agent
from konden.assistant.artifacts import FileArtifactGateway
from konden.assistant.attachments import (
    READ_IMAGE_SCHEMA,
    AttachmentGateway,
    read_image_binding,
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
    BOT_PROMPT,
    DEFAULT_ASSISTANT_PROMPT,
    environment_prompt,
)
from konden.assistant.control import AssistantControlPlane
from konden.assistant.decision import (
    JournalBackedLlmDecisionMaker,
    bind_executor_tools,
    with_command_interrupts,
)
from konden.assistant.delivery import (
    DELIVER_TOOL_NAME,
    PreviewEmitter,
    deliver_binding,
)
from konden.assistant.host.command_port import WorkerCommandPort
from konden.assistant.host.session_store import SessionStore
from konden.assistant.loop_guard import LoopGuard
from konden.assistant.management import (
    ManagementDomain,
    ManagementSurface,
    ResidentTool,
)
from konden.assistant.mcp import McpToolsetAdapter
from konden.assistant.memory_review import MemoryReview
from konden.assistant.personal_memory import (
    PERSONAL_MEMORY_SCHEMAS,
    personal_memory_bindings,
    personal_memory_store,
)
from konden.assistant.proactive_records import ProactiveRecords
from konden.assistant.proactive_tools import TOOLS as PROACTIVE_TOOLS
from konden.assistant.proactive_tools import TOOLSET as PROACTIVE_TOOLSET
from konden.assistant.proactive_tools import ProactiveToolsetProvider
from konden.assistant.rest import REST, REST_SCHEMA, rest_binding
from konden.assistant.runner import SessionScheduler
from konden.assistant.sessions import AssistantSessions
from konden.assistant.shared_memory import (
    SHARED_MEMORY_SCHEMAS,
    SharedMemoryStore,
    shared_memory_bindings,
)
from konden.assistant.skills import SkillToolAdapter
from konden.assistant.subtasks import (
    SubtaskTools,
    project_finish,
    project_finish_paused,
    project_returned,
    project_task,
)
from konden.assistant.toolsets import (
    LOAD_TOOLSET,
    LOAD_TOOLSET_DESCRIPTION,
    ToolSurface,
    load_toolset_binding,
)
from konden.assistant.work_plan import (
    UPDATE_PLAN,
    UPDATE_PLAN_SCHEMA,
    update_plan_binding,
)
from konden.assistant.workspaces import bound_workspace
from konden.automation.routine_tool import (
    ROUTINE_SCHEMAS,
    ROUTINE_TOOLS,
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
from konden.config import AssistantConfig
from konden.events.tool import TOOLS as EVENT_TOOLS
from konden.events.tool import bindings as event_bindings
from konden.external_execution.registry import ExternalAgentRegistry
from konden.filesystem.registry import WorkspaceRecord, WorkspaceRegistry
from konden.filesystem.workspace import FileWorkspace
from konden.mcp.composition import McpAssembly, build_mcp
from konden.paths import KondenHome, runtime_data_root
from konden.runtime import AgentRuntime, DomainFactCommitted, ToolBinding
from konden.runtime.json_values import thaw_value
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
    subtasks: SubtaskTools
    catalog: CapabilityCatalog
    read_attachment: Callable[[str], bytes]
    compact: CompactBoundary | None = None


async def build_assistant_assembly(
    config: AssistantConfig,
    sink,
    journal,
    *,
    session_id: str,
    workspace: WorkspaceRecord | FileWorkspace,
    command_environment: Mapping[str, str] | None = None,
    context_usage_sink: Callable[[str, int, int], None] | None = None,
    tool_progress_sink=None,
    preview_sink=None,
    thinking_sink=None,
    subtask_output_sink=None,
    session_failed_sink: Callable[[str, str], Awaitable[None] | None] | None = None,
    scheduler_factory=SessionScheduler,
    session_transport=None,
    model_selection_source=None,
    home: KondenHome | None = None,
) -> AssistantAssembly:
    sessions_root = runtime_data_root() if home is None else home.runtime_sessions_root
    home = KondenHome.default() if home is None else home
    task = project_task(await journal.snapshot(session_id))
    agent = project_agent(await journal.snapshot(session_id))
    file_owner = agent
    shared_root = None
    if task is not None:
        parent_events = await SessionStore(sessions_root).journal(task.parent_session_id).snapshot(task.parent_session_id)
        file_owner = project_agent(parent_events)
        shared_root = bound_workspace(task.parent_session_id, parent_events, WorkspaceRegistry.load(home.workspaces_path)).task_root
    explicit_messages = file_owner is not None or task is not None
    connected_agent = agent is not None and session_transport is not None
    proactive = ProactiveRecords(file_owner.directory) if file_owner is not None else None
    if proactive is not None:
        await asyncio.to_thread(proactive.initialize)
    connected_line = file_owner is not None and session_transport is not None
    # PoC: a sub-task acts as its Bot for external work.
    external_capable = session_transport is not None and (agent is not None or task is not None)
    colleague_bindings = message_bindings(session_transport, journal, sink) if agent is not None else {}
    if agent is not None and not connected_agent:
        colleague_bindings = {SEND_MESSAGE: colleague_bindings[SEND_MESSAGE]}
    colleague_schemas = [s for s in MESSAGE_SCHEMAS if s["function"]["name"] in colleague_bindings
                         and s["function"]["name"] not in team.TOOLS]
    attachment_gateway = AttachmentGateway(sessions_root)
    attachments = attachment_gateway.for_session(session_id)
    commands = (WorkerCommandPort(session_transport, session_id)
                if sys.platform in {"win32", "linux", "darwin"} and session_transport is not None else None)
    builtin_tools = await build_builtin_tools(
        workspace, materials_root=attachments.files.materials,
        personal_root=(shared_root if file_owner is None else file_owner.directory),
        colleague_roots=(home.agent_directories_root, home.agent_worktrees_root) if file_owner is not None else (),
        command_environment=command_environment,
        commands=commands,
    )
    command_interrupts = builtin_tools.command_interrupts
    command_interrupts.launch_control = commands

    settings = ModelContextSettings()
    gateway = FileArtifactGateway(sessions_root)
    projector = ModelContextProjector(
        gateway=gateway,
        attachments=attachment_gateway,
        settings=settings,
    )
    home.initialize()
    shared_memory = SharedMemoryStore(home.state_root / "shared_memory.sqlite") if file_owner is not None else None
    personal_memory = personal_memory_store(home, file_owner) if file_owner is not None else None
    memory = MemoryContext(shared_memory, personal_memory) if file_owner is not None else None
    memory_tools = {
        **(shared_memory_bindings(shared_memory, file_owner.name) if shared_memory is not None else {}),
        **(personal_memory_bindings(personal_memory, file_owner.name) if personal_memory is not None else {}),
    }
    mcp = build_mcp(home, task_root=workspace.task_root)
    skills = build_skills(
        home,
        diff_summarizer=LlmSkillDiffSummarizer(
            config.llm,
            lambda: decision.model,
        ),
    )
    cli = build_cli(home)
    operations = (
        *mcp.control_operations,
        *skills.control_operations,
        *cli.control_operations,
    )
    control = AssistantControlPlane(operations)
    management = ManagementSurface(
        (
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
        ),
        gateway,
        settings,
    )
    skill_tools = SkillToolAdapter(skills, gateway, settings,
                                  project_root=workspace.task_root)
    cli_tools = CliToolAdapter(cli, gateway, settings)
    subtasks = SubtaskTools(subtask_output_sink)
    if task is not None:
        subtasks._parents[session_id] = task.parent_session_id
    preview = PreviewEmitter(preview_sink if not explicit_messages else None, thinking_sink)

    async def report_session_failed(session_id: str, text: str) -> None:
        if subtasks.is_subtask(session_id) or session_failed_sink is None:
            return
        observed = session_failed_sink(session_id, text)
        if isinstance(observed, Awaitable):
            await observed

    question_model = TimedQuestion if session_transport is not None else Question
    surface = ToolSurface(
        providers=(McpToolsetAdapter(mcp, attachments),
                   *((ProactiveToolsetProvider(proactive),) if proactive is not None else ()),
                   *((team.TeamToolsetProvider(session_transport, journal, session_id),) if connected_line else ()),
                   *((event_tools.EventToolsetProvider(session_transport, session_id),) if external_capable else ())),
        toolset_owners={
            **(dict.fromkeys(team.TOOLS, team.TOOLSET) if connected_line else {}),
            **(dict.fromkeys(EVENT_TOOLS, event_tools.TOOLSET) if external_capable else {}),
            **(dict.fromkeys(PROACTIVE_TOOLS, PROACTIVE_TOOLSET) if proactive is not None else {}),
        },
        base_schemas=[
            *builtin_tools.schemas,
            *([ask_user_schema(question_model)] if agent is not None else []),
            *([REST_SCHEMA] if explicit_messages else []),
            *colleague_schemas,
            *(SHARED_MEMORY_SCHEMAS if shared_memory is not None else []),
            *(PERSONAL_MEMORY_SCHEMAS if personal_memory is not None else []),
            *(ROUTINE_SCHEMAS if connected_agent else []),
            *(AGENT_GIT_SCHEMAS if connected_agent else []),
            *(
                [SCHEDULE_ONCE_SCHEMA, CANCEL_SCHEDULE_SCHEMA]
                if session_transport is not None else []
            ),
            READ_CONTENT_SCHEMA,
            READ_IMAGE_SCHEMA,
            UPDATE_PLAN_SCHEMA,
        ],
        reserved_names=(
            *builtin_tools.names(),
            *(name for name in colleague_bindings if name not in team.TOOLS),
            *external_execution.TOOLS,
            *(schema["function"]["name"] for schema in SHARED_MEMORY_SCHEMAS),
            *(schema["function"]["name"] for schema in PERSONAL_MEMORY_SCHEMAS),
            *ROUTINE_TOOLS,
            *AGENT_GIT_TOOLS,
            SCHEDULE_ONCE,
            CANCEL_SCHEDULE,
            READ_CONTENT,
            "read_image",
            UPDATE_PLAN,
            ASK_USER,
            REST,
            DELIVER_TOOL_NAME,
            SEND_MESSAGE,
            *subtasks.bindings(),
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
        restricted=task is not None,
    )
    compact_context = CompactContext(
        session_id,
        await journal.snapshot(session_id),
        projector,
        session_transport,
        inherited=(task.parent_session_id, tuple(e for e in parent_events if e.sequence <= task.parent_upto)) if task is not None else None,
    )
    bindings = {
        **({ASK_USER: clarification_binding(journal, question_model, session_transport, sink)}
           if agent is not None else {}),
        **(rest_binding() if explicit_messages else {}),
        **(subtasks.message_binding() if task is not None else {}),
        **bind_executor_tools(
            builtin_tools,
            gateway,
            settings,
        ),
        **colleague_bindings,
        **(external_execution.bindings(session_transport) if external_capable else {}),
        **memory_tools,
        **(routine_bindings(session_transport) if connected_agent else {}),
        **(event_bindings(session_transport) if external_capable else {}),
        **(agent_git_bindings(session_transport) if connected_agent else {}),
        **(
            {
                SCHEDULE_ONCE: schedule_once_binding(session_transport),
                CANCEL_SCHEDULE: cancel_schedule_binding(session_transport),
            } if session_transport is not None else {}
        ),
        **read_image_binding(journal, attachments),
        UPDATE_PLAN: update_plan_binding(),
        **(deliver_binding(sink, preview) if not explicit_messages else {}),
        **load_toolset_binding(surface),
        **skill_tools.bindings(),
        **cli_tools.bindings(),
        **management.bindings(),
        **control.bindings(journal),
        **subtasks.bindings(),
        **compact_context.bindings(),
    }
    if "execute_command" in bindings:
        bindings["execute_command"] = with_command_interrupts(bindings["execute_command"], command_interrupts)
    bindings = _with_tool_progress(bindings, tool_progress_sink)
    if explicit_messages:
        # Bot 只在调用 rest 时休息；其余调用执行完都接着下一步。
        bindings = {
            name: binding if name in (REST, DELIVER_TOOL_NAME, SUBMIT) else replace(binding, decision_on_outcome=True)
            for name, binding in bindings.items()
        }
    decision = JournalBackedLlmDecisionMaker(
        journal,
        config.llm,
        config.model_name,
        system_prompt=BOT_PROMPT if agent is not None else DEFAULT_ASSISTANT_PROMPT,
        environment=environment_prompt(
            workspace.task_root, full_access=workspace.full_access,
            delegated=task is not None,
            personal_directory=None if file_owner is None else file_owner.directory,
        ),
        surface=surface,
        skill_tools=skill_tools,
        cli_tools=cli_tools,
        projector=projector,
        control=control,
        management=management,
        compact_threshold_tokens=config.compact_threshold_tokens,
        reasoning_effort=config.reasoning_effort,
        context_usage_sink=context_usage_sink,
        subtasks=subtasks,
        compact=compact_context,
        explicit_messages=explicit_messages,
        external_execution=external_capable,
        team_tools=connected_line,
        loop_guard=LoopGuard(),
        preview=preview,
    )
    runtime = AgentRuntime(journal, decision, bindings)
    surface.attach(runtime)
    compact_context.runtime = runtime

    scheduler = scheduler_factory(
        runtime,
        session_id,
        # 子 Session 失败提示不外露：用户该看到的是父转述后的判断。
        on_failed=subtasks.on_failed,
        session_failed=report_session_failed,
        preview=preview,
    )
    scheduler.command_interrupts = command_interrupts
    compact = None
    if session_transport is not None:
        compact = CompactBoundary(
            runtime, decision, compact_context, config, session_transport,
            model_selection_source=model_selection_source,
        )
        compact.scheduler = scheduler

        scheduler.propagate_failures = compact_context.is_reader
    subtasks.attach(runtime, session_transport)
    sessions = AssistantSessions(
        runtime,
        surface,
        scheduler,
        control=control,
        management=management,
        catalog=catalog,
        subtasks=subtasks,
    )

    async def before_advance():
        if task is not None:
            latest = await runtime.snapshot(session_id)
            if project_finish(latest) is not None or project_finish_paused(latest) or project_returned(latest):
                return False
        if (not compact_context.is_reader
                and not (await runtime.state(session_id)).waiting_command_ids):
            await catalog.sync(runtime, session_id)
            if external_capable:
                await external_execution.observe_catalog(runtime, session_id,
                    ExternalAgentRegistry(home.state_root / "external_agents.json"))
            if memory is not None:
                await memory.observe(runtime, session_id)
            if proactive is not None:
                await proactive.observe(runtime, session_id)
            if task is not None and file_owner is not None:
                parent = await SessionStore(sessions_root).journal(task.parent_session_id).snapshot(task.parent_session_id)
                current = identity_for_model(parent)
                observed = next((thaw_value(e.payload.data) for e in reversed(await runtime.snapshot(session_id))
                    if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "subtask.bot_context"), None)
                if current != observed:
                    await runtime.receive_domain_fact(session_id, "subtask.bot_context", current,
                        source="subtask.bot_context", delivery_id=str(parent[-1].sequence), requests_decision=False)
        return True if compact is None else await compact.before_advance()

    scheduler.before_advance = before_advance

    if memory is not None and task is None and not compact_context.is_reader:
        review = MemoryReview(
            runtime=runtime, session_id=session_id, bot_name=agent.name, llm=config.llm,
            model=lambda: decision.model, reasoning_effort=lambda: decision.reasoning_effort,
            memory=memory, bindings=memory_tools, gateway=gateway,
        )
        await review.initialize()
        scheduler.background_work = review.run_if_due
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
        subtasks=subtasks,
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
        if name in (DELIVER_TOOL_NAME, REST):
            projected[name] = binding
            continue

        async def handler(context, arguments, _name=name, _handler=binding.handler):
            sink(context.session_id, "start", context.command_id, _name, arguments)
            try:
                result = await _handler(context, arguments)
            except BaseException:
                sink(context.session_id, "fail", context.command_id, _name, None)
                raise
            sink(context.session_id, "finish", context.command_id, _name, result)
            return result

        projected[name] = ToolBinding(
            handler,
            decision_on_outcome=binding.decision_on_outcome,
        )
    return projected

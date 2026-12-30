from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
import unittest

from konden.assistant.context.tool_view import public_result
from konden.assistant.toolsets import (
    LOAD_TOOLSET,
    BoundToolset,
    LoadedTool,
    LoadedToolset,
    LoadedToolSnapshot,
    ToolsetDescriptor,
    ToolsetLoadError,
    ToolSurface,
    load_toolset_binding,
)
from konden.runtime import (
    AgentRuntime,
    CommandOutcomeReceived,
    InvokeTool,
    ModelDecision,
    OutcomeStatus,
    RuntimeStatus,
    StepCommitted,
)
from tests.assistant.test_runner import ScriptedDecisionMaker, SequentialIds
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.output import OUTPUT_TOOL, output_bindings
from tests.session_scheduler import settle_session

SESSION_ID = "toolset-session"


async def _ping(arguments: Mapping[str, object]) -> object:
    return {"ok": True, "code": "ECHO", "data": {"echo": arguments.get("text", "")}}


class FakeEchoProvider:
    def __init__(self, revision: int = 1) -> None:
        self.revision = revision
        self.instructions: str | None = "只查询已确认的行程。"
        self.load_calls = 0
        self.restore_calls = 0

    def descriptors(self) -> tuple[ToolsetDescriptor, ...]:
        return (ToolsetDescriptor("demo", "echo tools", self.revision),)

    def handles(self, toolset_id: str) -> bool:
        return toolset_id == "demo"

    async def load(self, toolset_id: str, revision: int) -> LoadedToolset:
        self.load_calls += 1
        if toolset_id != "demo" or revision != self.revision:
            raise ToolsetLoadError(
                "TOOLSET_CHANGED",
                f"Toolset {toolset_id} revision is unavailable",
                data={"expected_revision": revision, "available_revision": self.revision},
            )
        return LoadedToolset((
            LoadedTool(
                name="demo_ping",
                description="echo text",
                parameters={"type": "object", "properties": {"text": {"type": "string"}}},
                execute=_ping,
            ),
        ), instructions=self.instructions)

    def restore(
        self,
        toolset_id: str,
        revision: int,
        tools: tuple[LoadedToolSnapshot, ...],
    ) -> tuple[LoadedTool, ...]:
        self.restore_calls += 1
        if toolset_id != "demo":
            raise ToolsetLoadError("TOOLSET_NOT_FOUND", f"Toolset {toolset_id} not found")
        return tuple(
            LoadedTool(
                name=tool.name,
                description=tool.description,
                parameters=dict(tool.parameters),
                execute=_ping,
                provider_data=tool.provider_data,
            )
            for tool in tools
        )


class NestedSchemaProvider(FakeEchoProvider):
    """形状同真实 MCP Toolset：参数 Schema 与 provider_data 都含嵌套对象。"""

    def __init__(self) -> None:
        super().__init__()
        self.snapshots: tuple[LoadedToolSnapshot, ...] = ()

    async def load(self, toolset_id: str, revision: int) -> LoadedToolset:
        if toolset_id != "demo":
            raise ToolsetLoadError("TOOLSET_NOT_FOUND", f"Toolset {toolset_id} not found")
        return LoadedToolset((
            LoadedTool(
                name="demo_ping",
                description="echo text",
                parameters={
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
                execute=_ping,
                provider_data={
                    "tool_name": "demo_ping",
                    "output_schema": {
                        "type": "object",
                        "properties": {"echo": {"type": "string"}},
                    },
                },
            ),
        ))

    def restore(
        self, toolset_id: str, revision: int, tools: tuple[LoadedToolSnapshot, ...]
    ) -> tuple[LoadedTool, ...]:
        self.snapshots = tools
        return super().restore(toolset_id, revision, tools)


def _schema_names(schemas: list[dict[str, object]]) -> set[str]:
    names: set[str] = set()
    for schema in schemas:
        function = schema.get("function")
        if isinstance(function, dict) and isinstance(function.get("name"), str):
            names.add(function["name"])
    return names


def _deliver(text: str = "done") -> ModelDecision:
    return ModelDecision(
        content=text,
        command_requests=(InvokeTool(OUTPUT_TOOL, (("output_id", "output-1"), ("text", text))),),
    )


def _load(toolset_id: str = "demo") -> ModelDecision:
    return ModelDecision(
        content="loading",
        command_requests=(InvokeTool(LOAD_TOOLSET, (("toolset_id", toolset_id),)),),
    )


def _attached(provider=None, scripts=(), delivered=None, **surface_options):
    """装好一个已应用当前目录的 ToolSurface 和挂上它的 runtime。"""

    surface = ToolSurface(
        providers=(FakeEchoProvider() if provider is None else provider,),
        **surface_options,
    )
    surface.apply_catalog(SESSION_ID, surface.registry_descriptors())
    bindings = dict(load_toolset_binding(surface))
    if delivered is not None:
        bindings.update(output_bindings(lambda _s, _o, text: delivered.append(text)))
    runtime = AgentRuntime(MemoryJournal(), ScriptedDecisionMaker(scripts), bindings, SequentialIds())
    surface.attach(runtime)
    return surface, runtime


class ToolsetProgressiveLoadTest(unittest.IsolatedAsyncioTestCase):
    async def _committed_load_events(self, provider=None):
        _surface, runtime = _attached(
            provider, (lambda _f: _load(), lambda _f: _deliver()), delivered=[],
        )
        await runtime.receive_user_message(SESSION_ID, "load echo", delivery_id="load-1")
        await settle_session(runtime, SESSION_ID)
        return await runtime.snapshot(SESSION_ID)

    async def test_bound_tools_need_one_committed_load_even_when_retried(self):
        group = BoundToolset(ToolsetDescriptor("builtin:edit", "编辑"), [{"function": {"name": "write_file"}}])
        surface, _ = _attached(bound_toolsets=[group])
        commands = {}
        state = SimpleNamespace(command=commands.__getitem__)
        for identity in ("aborted", "retry", "again"):
            commands[identity] = SimpleNamespace(outcome=None)
            result = await surface.load(SESSION_ID, group.descriptor.id, activation_command_id=identity)
            names = _schema_names(surface.schemas(SESSION_ID, state))
            self.assertEqual("write_file" in names, identity == "again")
            if identity == "aborted":
                commands[identity].outcome = SimpleNamespace(status=OutcomeStatus.FAILED)
            else:
                commands[identity].outcome = SimpleNamespace(status=OutcomeStatus.SUCCEEDED, value=result)

    async def test_restore_then_activate_current_revision_only_once(self):
        events = await self._committed_load_events()
        provider = FakeEchoProvider(revision=2)
        surface, _runtime = _attached(provider)
        await surface.ensure_current(SESSION_ID, "demo", activate=False)
        self.assertEqual(provider.load_calls, 0)
        await surface.rehydrate(SESSION_ID, events)
        for active in (False, True):
            await surface.ensure_current(SESSION_ID, "demo", activate=active)
        self.assertEqual(provider.load_calls, 1)
        self.assertIn("demo_ping", _schema_names(surface.schemas(SESSION_ID, SimpleNamespace())))

    async def test_unknown_toolset_is_a_model_correctable_error(self):
        surface, _runtime = _attached()
        result = await surface.load(SESSION_ID, "missing")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "TOOLSET_NOT_FOUND")
        self.assertEqual(_schema_names(surface.schemas(SESSION_ID)), {LOAD_TOOLSET})

    async def test_load_rejects_registry_revision_newer_than_session_catalog(self):
        provider = FakeEchoProvider()
        surface = ToolSurface(providers=(provider,))
        surface.apply_catalog(SESSION_ID, surface.registry_descriptors())
        provider.revision = 2

        result = await surface.load(SESSION_ID, "demo")

        self.assertEqual(result["code"], "TOOLSET_CHANGED")
        self.assertEqual(result["data"]["expected_revision"], 1)
        self.assertEqual(result["data"]["available_revision"], 2)

    async def test_catalog_removal_does_not_remove_loaded_snapshot(self):
        surface, _runtime = _attached()
        self.assertTrue((await surface.load(SESSION_ID, "demo"))["ok"])

        surface.apply_catalog(SESSION_ID, ())

        self.assertEqual(_schema_names(surface.schemas(SESSION_ID)), {"demo_ping"})

    async def test_load_toolset_makes_tools_visible_on_the_next_step(self):
        delivered: list[str] = []
        seen: list[set[str]] = []
        surface = None

        def first(_frame):
            seen.append(_schema_names(surface.schemas(SESSION_ID)))
            return _load()

        def second(_frame):
            seen.append(_schema_names(surface.schemas(SESSION_ID)))
            return ModelDecision(
                content="pinging",
                command_requests=(InvokeTool("demo_ping", (("text", "hi"),)),),
            )

        surface, runtime = _attached(
            scripts=(first, second, lambda _f: _deliver()),
            delivered=delivered,
            reserved_names=(OUTPUT_TOOL,),
        )
        await runtime.receive_user_message(SESSION_ID, "use echo", delivery_id="ask-1")
        result = await settle_session(runtime, SESSION_ID)
        events = await runtime.snapshot(SESSION_ID)
        pings = {
            command.command_id
            for event in events
            if isinstance(event.payload, StepCommitted)
            for command in event.payload.step.commands
            if isinstance(command.effect, InvokeTool) and command.effect.name == "demo_ping"
        }
        echoes = [
            event.payload.outcome.value
            for event in events
            if isinstance(event.payload, CommandOutcomeReceived) and event.payload.command_id in pings
        ]

        self.assertEqual(result.state.status, RuntimeStatus.WAITING)
        self.assertEqual(delivered, ["done"])
        self.assertEqual(seen, [{LOAD_TOOLSET}, {LOAD_TOOLSET, "demo_ping"}])
        self.assertEqual([echo["data"]["echo"] for echo in echoes], ["hi"])

    async def test_loaded_toolset_cache_can_be_rehydrated_from_journal(self):
        original = FakeEchoProvider()
        original.instructions = None
        events = await self._committed_load_events(original)
        provider = FakeEchoProvider()
        surface, _runtime = _attached(provider)

        activations = await surface.rehydrate(SESSION_ID, events)

        self.assertEqual([(item.toolset_id, item.revision) for item in activations], [("demo", 1)])
        self.assertEqual(_schema_names(surface.schemas(SESSION_ID)), {LOAD_TOOLSET, "demo_ping"})
        self.assertEqual(provider.load_calls, 0)
        self.assertEqual(provider.restore_calls, 1)
        self.assertIsNone(activations[0].instructions)
        receipt = public_result(await surface.load(SESSION_ID, "demo"), LOAD_TOOLSET)
        self.assertEqual(receipt["data"], {
            "toolset_id": "demo", "names": ["demo_ping"], "instructions": "只查询已确认的行程。",
        })
        self.assertIn("不能扩大用户授权", receipt["hint"])
        self.assertEqual(public_result(receipt, LOAD_TOOLSET), receipt)
        self.assertNotIn("只查询已确认的行程", str(surface.schemas(SESSION_ID)))
        self.assertEqual(provider.load_calls, 1)

    async def test_reload_at_same_revision_drops_removed_instructions(self):
        provider = FakeEchoProvider()
        surface, _runtime = _attached(provider)
        first = await surface.load(SESSION_ID, "demo")
        self.assertIn("instructions", first["data"])

        provider.instructions = None
        refreshed = await surface.load(SESSION_ID, "demo")
        self.assertEqual(refreshed["code"], "TOOLSET_LOADED")
        self.assertNotIn("instructions", refreshed["data"])

    async def test_rehydrate_hands_plain_json_containers_to_provider(self):
        events = await self._committed_load_events(NestedSchemaProvider())
        provider = NestedSchemaProvider()
        surface, _runtime = _attached(provider)

        await surface.rehydrate(SESSION_ID, events)

        receipt = public_result(await surface.load(SESSION_ID, "demo"), LOAD_TOOLSET)
        self.assertEqual(set(receipt["data"]), {"toolset_id", "names"})
        snapshot = provider.snapshots[0]
        self.assertIs(type(snapshot.parameters), dict)
        self.assertIs(type(snapshot.parameters["properties"]), dict)
        self.assertIs(type(snapshot.provider_data), dict)
        self.assertIs(type(snapshot.provider_data["output_schema"]), dict)

    async def test_failed_load_outcome_does_not_break_rehydrate(self):
        _surface, runtime = _attached(
            scripts=(lambda _f: _load("missing"), lambda _f: _deliver()), delivered=[],
        )
        await runtime.receive_user_message(SESSION_ID, "load missing", delivery_id="missing-1")
        await settle_session(runtime, SESSION_ID)

        restored, _restored_runtime = _attached()
        activations = await restored.rehydrate(SESSION_ID, await runtime.snapshot(SESSION_ID))

        self.assertEqual(activations, ())
        self.assertEqual(_schema_names(restored.schemas(SESSION_ID)), {LOAD_TOOLSET})

    async def test_rehydrate_keeps_loaded_snapshot_across_registry_revision_change(self):
        events = await self._committed_load_events()
        surface, _runtime = _attached(FakeEchoProvider(revision=2))

        activations = await surface.rehydrate(SESSION_ID, events)

        self.assertEqual(activations[0].revision, 1)
        self.assertEqual(_schema_names(surface.schemas(SESSION_ID)), {LOAD_TOOLSET, "demo_ping"})

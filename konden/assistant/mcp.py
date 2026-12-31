from __future__ import annotations

from base64 import b64decode
from binascii import Error as Base64Error
from collections.abc import Mapping

from pydantic import ValidationError

from konden.assistant.attachments import AttachmentRejected, AttachmentStore
from konden.assistant.catalog import project_catalog
from konden.assistant.delivery import command_cutoff
from konden.assistant.tool_results import runtime_tool_result
from konden.assistant.toolsets import (
    LoadedTool,
    LoadedToolset,
    LoadedToolSnapshot,
    ToolsetDescriptor,
    ToolsetLoadError,
    project_toolset_activations,
)
from konden.mcp.adapter import parse_toolset_id
from konden.mcp.errors import McpRecoveryPreconditionError
from konden.mcp.management_tools import McpDescription, external_mcp
from konden.mcp.toolsets import ToolsetLoadError as ProviderLoadError
from konden.runtime import CommandOutcomeReceived, ToolBinding


def description_binding(journal, registry):
    async def handler(context, arguments):
        try:
            request = McpDescription.model_validate(arguments)
        except ValidationError as error:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(error)}
        key = request.toolset_id
        if not external_mcp(key):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "只能修改外部 MCP 的用途说明。"}
        events = await journal.snapshot(context.session_id)
        observed = events[:command_cutoff(events, context.command_id)]
        activation = next((a for a in project_toolset_activations(observed) if a.toolset_id == key), None)
        catalog = project_catalog(observed)
        entry = next((t for t in catalog.toolsets if t.id == key), None) if catalog else None
        if not activation or not activation.tools or not entry or entry.revision != activation.revision:
            return {"ok": False, "code": "TOOLSET_NOT_LOADED", "error": "请先用 load_toolset 加载当前工具集并核对用途。"}
        loaded_at = next(e.occurred_at for e in reversed(observed) if isinstance(e.payload, CommandOutcomeReceived)
                         and e.payload.command_id == activation.command_id)
        try:
            record = await registry.update_description(
                parse_toolset_id(key), request.description, revision=activation.revision,
                loaded_at=loaded_at, previous=entry.description,
            )
        except McpRecoveryPreconditionError as error:
            return {"ok": False, "code": "MCP_SERVER_CHANGED", "error": str(error)}
        return {"ok": True, "code": "MCP_DESCRIPTION_UPDATED",
                "data": {"toolset_id": key, "description": record.description}}

    return ToolBinding(handler)


class McpToolsetAdapter:
    """Translate the MCP catalog to the Assistant Toolset port."""

    def __init__(
        self, mcp, attachments: AttachmentStore, *, read_only_only: bool = False, bind=None,
        maintain_catalog: bool = False,
    ) -> None:
        self._provider = mcp.toolset_provider
        self._maintain_catalog = maintain_catalog
        self._bind = bind
        self._attachments = attachments
        self._read_only_only = read_only_only

    def descriptors(self) -> tuple[ToolsetDescriptor, ...]:
        return tuple(
            ToolsetDescriptor(
                item.id,
                item.description,
                item.revision,
            )
            for item in self._provider.descriptors(read_only_only=self._read_only_only)
        )

    def handles(self, toolset_id: str) -> bool:
        try:
            parse_toolset_id(toolset_id)
        except ProviderLoadError:
            return False
        return True

    async def load(
        self,
        toolset_id: str,
        revision: int,
    ) -> LoadedToolset:
        try:
            current = {item.id: item for item in self.descriptors()}.get(toolset_id)
            if current is None or current.revision != revision:
                raise ToolsetLoadError(
                    "TOOLSET_CHANGED",
                    f"Toolset {toolset_id} 已更新。",
                    hint="重新 load_toolset。",
                    data={"toolset_id": toolset_id},
                )
            discovered, instructions = await self._provider.discover_tools(toolset_id)
        except ProviderLoadError as exc:
            raise ToolsetLoadError(
                exc.code,
                exc.message,
                hint=exc.hint,
                data=exc.data,
            ) from exc
        tools = tuple(
            _loaded_from_spec(
                item.spec,
                self._attachments,
                provider_data=item.provider_data, bind=self._bind,
            )
            for item in discovered
        )
        review = self._maintain_catalog and tools and external_mcp(toolset_id)
        return LoadedToolset(tools, (instructions or "").strip() or None,
                             catalog_description=current.description if review else None)

    def restore(
        self,
        toolset_id: str,
        revision: int,
        tools: tuple[LoadedToolSnapshot, ...],
    ) -> tuple[LoadedTool, ...]:
        return tuple(
            _loaded_from_spec(
                self._provider.restore_spec(
                    toolset_id=toolset_id,
                    revision=revision,
                    name=tool.name,
                    description=tool.description,
                    parameters=tool.parameters,
                    provider_data=tool.provider_data,
                ),
                self._attachments,
                provider_data=tool.provider_data, bind=self._bind,
            )
            for tool in tools
        )


def extract_images(result: object, store: AttachmentStore) -> object:
    """把 MCP content 里的图片块换成附件引用。

    只认 MCP 结果结构，不递归猜测普通 JSON 的含义。必须早于文本外置执行，
    否则 base64 会被当成长文本写进文本 Artifact。
    """

    if type(result) is not dict:
        return result
    data = result.get("data")
    if type(data) is not dict or type(data.get("mcp")) is not dict:
        return result
    blocks: list[object] = []
    images: list[object] = []
    for block in data["mcp"]["content"]:
        if block.get("type") != "image":
            blocks.append(block)
            continue
        try:
            reference = store.save_image(
                b64decode(block["data"], validate=True),
                block["mimeType"],
            )
        except (AttachmentRejected, Base64Error) as exc:
            # 入口拒绝是可见事实，不静默丢图。
            blocks.append(
                {
                    "type": "image_rejected",
                    "mimeType": block["mimeType"],
                    "error": str(exc),
                }
            )
            continue
        blocks.append(reference.to_block())
        images.append(reference.to_block())
    if blocks == data["mcp"]["content"]:
        return result
    result = {
        **result,
        "data": {**data, "mcp": {**data["mcp"], "content": blocks}},
    }
    if images:
        result["images"] = images
    return result


def _loaded_from_spec(
    spec,
    attachments: AttachmentStore,
    *,
    provider_data: Mapping[str, object],
    bind=None,
) -> LoadedTool:
    async def execute(arguments: Mapping[str, object]) -> object:
        return extract_images(
            runtime_tool_result(await spec.handler(arguments)),
            attachments,
        )

    tool = LoadedTool(
        name=spec.name,
        description=spec.description,
        parameters=dict(spec.parameters.schema()),
        execute=execute,
        provider_data=provider_data,
    )
    return bind(tool) if bind else tool

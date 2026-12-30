"""Connect the bundled panel to conversation inputs and normal message delivery."""
from dataclasses import replace

from pydantic import ValidationError

from konden.assistant import realtime
from konden.assistant.agent_messages import deliver_message
from konden.assistant.annotations import AnnotationRef, resolve_annotation
from konden.assistant.attention import ConversationProjection
from konden.assistant.builtin_tools import current_command_id
from konden.assistant.delivery import command_cutoff
from konden.mcp.adapter import encode_tool_name
from konden.mcp.bundled import WORKSPACE_SERVER_ID

INSPECT = encode_tool_name(WORKSPACE_SERVER_ID, "workspace_inspect")
PRESENT = encode_tool_name(WORKSPACE_SERVER_ID, "workspace_present")
_ACTIONS = {encode_tool_name(WORKSPACE_SERVER_ID, "workspace_" + action)
            for action in ("act", "open", "close", "view", "panel", "files", "present", "realtime")}


def annotated_path(events, command_id):
    # Resolve the originating turn, including a reply from a delegated session.
    # A later user message or the foreground document is not evidence of origin.
    view = ConversationProjection()
    view.update(events)
    owner = view.history.commands.get(command_id)
    row = view.history.messages.get(owner)
    if not row or not row["user"]:
        return None
    event = events[row["sequence"] - 1]
    paths = set()
    for index, block in enumerate(row["text"].split("\n\n"), 1):
        if not block.startswith("> ["):
            break
        if not block.startswith(("> [工作区文件，", "> [工作副本，")):
            continue
        note = resolve_annotation(event, index)
        path = note.target.get("path") if note else None
        if not isinstance(path, str) or not path:
            return None
        paths.add(path)
    return next(iter(paths)) if len(paths) == 1 else None


def bind_panel(journal, session_id, sink, attachments):
    def bind(tool):
        if tool.name in _ACTIONS:
            # An in-flight decision can finish after the user pauses the workspace.
            # Fresh decisions may still operate normally outside collaboration.
            execute = tool.execute

            async def current(args):
                events = await journal.snapshot(session_id)
                cutoff = command_cutoff(events, current_command_id())
                if any(realtime.kind_of(e.payload) in {"pause", "stop"} for e in events[cutoff:]):
                    return {"ok": False, "code": "WORKSPACE_STOPPED",
                            "error": "工作区感知已暂停或协作已结束。本次操作未执行，请等待用户的新要求。"}
                return await execute(args)

            tool = replace(tool, execute=current)

        if tool.name == INSPECT:
            async def inspect(args):
                if "annotation" not in args:
                    return await tool.execute(args)
                if set(args) - {"annotation", "screenshot"} or type(args.get("screenshot", True)) is not bool:
                    return {"ok": False, "code": "INVALID_ARGUMENT", "error": "查看原批注只能另选 screenshot。"}
                try:
                    ref = AnnotationRef.model_validate(args["annotation"])
                except ValidationError as exc:
                    return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(exc)}
                events = await journal.snapshot(session_id)
                annotation = None
                if ref.sequence <= command_cutoff(events, current_command_id()):
                    annotation = resolve_annotation(events[ref.sequence - 1], ref.index)
                if annotation is None:
                    return {"ok": False, "code": "INVALID_ARGUMENT", "error": "请核对用户发言编号和批注编号。"}
                result = {"ok": True, "code": "ANNOTATION_READ",
                          "data": {"target": annotation.target, "text": annotation.text}}
                if annotation.screenshot and args.get("screenshot", True):
                    result["images"] = [attachments.inspect(annotation.screenshot).to_block()]
                return result

            properties = {**tool.parameters["properties"], "annotation": {
                **AnnotationRef.model_json_schema(),
                "description": "查看原批注内容和当时的附图。只可另传 screenshot，不访问当前页面或文件。",
            }}
            return replace(tool, parameters={**tool.parameters, "properties": properties}, execute=inspect)
        if tool.name != PRESENT:
            return tool

        async def present(args):
            identity = current_command_id()
            if "replaces" not in args:
                source = annotated_path(await journal.snapshot(session_id), identity)
                if source and source != args.get("path"):
                    args = {**args, "replaces": source}
            result = await tool.execute(args)
            if not result["ok"]:
                return result
            mcp = result["data"]["mcp"]
            card = mcp["meta"]["card"]
            receipt = await deliver_message(journal, sink, session_id, identity,
                                            {"recipient": "user", "text": card})
            if not receipt["ok"]:
                return receipt
            return {**result, "data": {
                "message": mcp["content"][0]["text"],
                "file": mcp["structured_content"],
                "message_id": receipt["data"]["message_id"],
            }}

        return replace(tool, execute=present)
    return bind

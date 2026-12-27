"""Resolve one numbered document or web quote in an actual user message."""
from dataclasses import dataclass
import json
import re

from pydantic import BaseModel, ConfigDict, Field

from konden.assistant.attachments import is_image_attachment_id
from konden.runtime import UserMessageReceived


class AnnotationRef(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    sequence: int = Field(ge=1, description="当前会话的用户发言编号。")
    index: int = Field(ge=1, description="那条发言中标出的批注编号。")


@dataclass(frozen=True)
class Annotation:
    target: dict
    text: str
    screenshot: str | None


def quote_block(block: str) -> tuple[str, list[str]] | None:
    """Quoted dialogue may use '>— ' so '> — ' can introduce the user's comment."""
    header, *lines = block.split("\n")
    if not lines or not all(line.startswith(("> ", ">— ")) for line in lines):
        return None
    return header, lines


def resolve_annotation(event, index: int) -> Annotation | None:
    """Only the matching image on this message is a transferable attachment.

    Location metadata and quoted content are untrusted text, never permission
    to read a file, open a URL, or choose a task.
    """
    if not isinstance(event.payload, UserMessageReceived) or index < 1:
        return None
    blocks = event.payload.content.split("\n\n")
    if index > len(blocks) or any(not block.startswith("> [") for block in blocks[:index]):
        return None
    parts = quote_block(blocks[index - 1])
    if not parts:
        return None
    header, lines = parts
    match = re.fullmatch(
        r"> \[(?:工作区文件|工作副本|网页批注)，[^\]]*?批注 ([0-9]+)"
        r"(?:，见本条消息第 ([0-9]{1,9}) 张图)?(?:，[^\]]*)?\] (.+)", header,
    )
    if not match or match[1] != str(index):
        return None
    try:
        target = json.loads(match[3])
    except (ValueError, RecursionError):
        return None
    if not isinstance(target, dict):
        return None
    screenshot = target.pop("screenshot", None)
    if screenshot is not None or match[2]:
        images = [ref for ref in event.artifact_refs if is_image_attachment_id(ref)]
        position = int(match[2] or 0)
        if not 1 <= position <= len(images) or images[position - 1] != screenshot:
            return None
    return Annotation(target, "\n".join(line[1:].removeprefix(" ") for line in lines), screenshot)

"""Read attachments from delivered main conversation messages, never from arbitrary paths."""
import asyncio
from base64 import b64encode
from codecs import utf_8_decode

from pydantic import BaseModel, ConfigDict, Field

from konden.assistant.attachments import AttachmentGateway, is_image_attachment_id
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.runtime import DomainFactCommitted, UserMessageReceived

READ_ATTACHMENT = "read_attachment"
PAGE_BYTES = 6000


class ReadAttachment(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    sequence: int = Field(ge=1, description="main 经历中的消息序号。")
    index: int = Field(default=1, ge=1, description="这条消息的第几个附件，从 1 开始。")
    offset: int = Field(default=0, ge=0, description="续读文件时传上次返回的 next_offset（字节）。")


def message_refs(event):
    payload = event.payload
    if isinstance(payload, UserMessageReceived) or (
        isinstance(payload, DomainFactCommitted) and payload.fact_type == USER_MESSAGE_SENT
    ):
        return event.artifact_refs
    return ()


def attachment_list(store, refs):
    return [
        {"index": index, "image": True} if is_image_attachment_id(ref)
        else {"index": index, "name": store.files.source(ref).name}
        for index, ref in enumerate(refs, 1)
    ]


async def read_attachment(sessions, request):
    events = await sessions.journal("main").snapshot("main")
    event = events[request.sequence - 1] if request.sequence <= len(events) else None
    refs = message_refs(event) if event else ()
    if request.index > len(refs):
        return {"ok": False, "code": "UNKNOWN_ATTACHMENT", "error": "请核对 main 消息序号和附件编号。"}
    gateway = AttachmentGateway(sessions.root)
    return await asyncio.to_thread(_read, gateway, event, refs[request.index - 1], request)


def _read(gateway, event, ref, request):
    source = gateway.for_session("main")
    data = {"sequence": request.sequence, "index": request.index}
    if is_image_attachment_id(ref):
        mime = source.inspect(ref).mime
    elif isinstance(event.payload, DomainFactCommitted):
        mime = event.payload.data["attachment"]["mime"]
    else:
        mime = None
    if mime:
        if request.offset:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "查看图片不需要 offset。"}
        image = gateway.for_session("self").save_image(source.read(ref), mime)
        return {"ok": True, "code": "IMAGE_READ", "data": data, "images": [image.to_block()]}

    path = source.files.source(ref)
    size = path.stat().st_size
    if request.offset > size:
        return {"ok": False, "code": "OFFSET_OUT_OF_RANGE", "error": "offset 超过文件大小。"}
    with path.open("rb") as stream:
        stream.seek(request.offset)
        raw = stream.read(PAGE_BYTES)
    try:
        text, used = utf_8_decode(raw, "strict", request.offset + len(raw) == size)
        encoding = "utf-8"
    except UnicodeDecodeError:
        text, used = b64encode(raw).decode("ascii"), len(raw)
        encoding = "base64"
    end = request.offset + used
    data.update(name=path.name, size=size, encoding=encoding, content=text,
                next_offset=end if end < size else None)
    return {"ok": True, "code": "ATTACHMENT_READ", "data": data}

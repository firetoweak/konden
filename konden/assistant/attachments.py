"""Session 附件：图片按内容寻址，普通上传文件保留独立身份与原始名称。

文本 Artifact 因超长而外置、按字符分页；附件因二进制天然写不进 Journal 而外置、
整件取回。两者共用 Session 目录，不共用 API。
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import tempfile
from uuid import uuid4

from PIL import Image

from konden.assistant.file_attachments import (
    FileAttachment,
    FileAttachmentStore,
    InvalidAttachmentName,
    is_file_attachment_id,
)
from konden.filesystem.workspace import EnvironmentInputError, FileAccess
from konden.runtime import SqliteJournal, ToolBinding
from konden.runtime.events import (
    CommandOutcomeReceived,
    DomainFactCommitted,
    UserMessageReceived,
)
from konden.runtime.json_values import thaw_value

MAX_SOURCE_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 64_000_000
NORMALIZED_MAX_DIMENSION = 2048

_MIME_BY_FORMAT = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}

_ATTACHMENT_ID_PREFIX = "sha256:"
_ATTACHMENT_ID_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")


class AttachmentRejected(ValueError):
    """外部边界拒绝：格式不在白名单、体积超限，或声明与实际不符。"""


class AttachmentNotInSession(LookupError):
    """附件既未挂入本会话，也未由本会话历史引用。"""


def can_share(events, refs):
    available = {ref for event in events
                 if isinstance(event.payload, UserMessageReceived)
                 or (isinstance(event.payload, DomainFactCommitted) and
                     event.payload.fact_type in ("session.delegated", "session.message"))
                 for ref in event.artifact_refs}
    return all(is_valid_attachment_id(ref) and ref in available for ref in refs)


def is_valid_attachment_id(value: object) -> bool:
    return is_image_attachment_id(value) or is_file_attachment_id(value)


def is_image_attachment_id(value: object) -> bool:
    return type(value) is str and _ATTACHMENT_ID_PATTERN.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class AttachmentRef:
    attachment_id: str
    mime: str
    width: int
    height: int
    source_width: int
    source_height: int

    def to_block(self) -> dict[str, object]:
        """模型侧引用块；Client 在请求边界据此读字节。"""

        return {
            "type": "image",
            "id": self.attachment_id,
            "mime": self.mime,
            "width": self.width,
            "height": self.height,
            "source_width": self.source_width,
            "source_height": self.source_height,
        }


def _admit(data: bytes, declared_mime: str) -> tuple[bytes, str, tuple[int, int], tuple[int, int]]:
    if len(data) > MAX_SOURCE_BYTES:
        raise AttachmentRejected(
            f"图片字节数 {len(data)} 超过上限 {MAX_SOURCE_BYTES}"
        )
    try:
        image = Image.open(BytesIO(data))
    except OSError as exc:
        raise AttachmentRejected(f"无法识别图片: {exc}") from exc
    with image:
        mime = _MIME_BY_FORMAT.get(image.format)
        if mime is None:
            raise AttachmentRejected(f"不支持的图片格式: {image.format}")
        if mime != declared_mime:
            raise AttachmentRejected(
                f"声明 MIME {declared_mime} 与实际格式 {mime} 不符"
            )
        source_size = image.size
        if source_size[0] * source_size[1] > MAX_PIXELS:
            raise AttachmentRejected(
                f"图片像素数 {source_size[0] * source_size[1]} 超过上限 {MAX_PIXELS}"
            )
        try:
            image.load()
        except OSError as exc:
            raise AttachmentRejected(f"图片数据损坏: {exc}") from exc
        longest = max(source_size)
        if longest <= NORMALIZED_MAX_DIMENSION:
            return data, mime, source_size, source_size
        scale = NORMALIZED_MAX_DIMENSION / longest
        size = (
            max(1, round(source_size[0] * scale)),
            max(1, round(source_size[1] * scale)),
        )
        buffer = BytesIO()
        image.resize(size, Image.LANCZOS).save(buffer, format=image.format)
        return buffer.getvalue(), mime, size, source_size


def _pin_image(path: Path) -> Path:
    # The Worker can read a committed fact before the Host receives its reply.
    # Give every reader the stable name, even during that window.
    if not path.is_file():
        try:
            path.with_suffix(".snapshot").rename(path)
        except FileNotFoundError:
            pass
        except (FileExistsError, PermissionError):
            if not path.is_file():
                raise
    return path


class AttachmentSnapshot:
    """Files owned by one external send while its message is being accepted."""

    def __init__(self):
        self._rollback = ExitStack()
        self._images: list[Path] = []

    def discard(self) -> None:
        self._rollback.close()

    def publish(self) -> None:
        self._rollback.pop_all()
        for image in self._images:
            target = _pin_image(image.with_suffix(""))
            if not target.is_file():
                raise FileNotFoundError(target)
            image.unlink(missing_ok=True)


class AttachmentStore:
    """单个 Session 的附件抽屉。"""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self.files = FileAttachmentStore(
            self._root / "files", self._root.parent / ".materials",
        )

    def snapshot_output(self, root: Path, raw_path: str) -> dict:
        try:
            target = FileAccess(root).resolver.resolve(raw_path, access="read").native_path
        except EnvironmentInputError as error:
            raise AttachmentRejected(str(error)) from error
        if not target.exists():
            raise AttachmentRejected("找不到这个文件，请确认路径。")
        if not target.is_file():
            raise AttachmentRejected("目标不是普通文件，请指定文件路径。")
        with target.open("rb") as stream:
            saved = self.save_file_stream(stream, target.name)
        # Preview only a verified raster. Downloads always use the unmodified snapshot.
        mime = None
        if saved.size <= MAX_SOURCE_BYTES:
            try:
                with Image.open(self.path(saved.attachment_id), formats=list(_MIME_BY_FORMAT)) as image:
                    if image.width * image.height <= MAX_PIXELS:
                        image.load()
                        mime = _MIME_BY_FORMAT[image.format]
            except (OSError, SyntaxError, Image.DecompressionBombError):
                pass
        return {"id": saved.attachment_id, "name": saved.name, "size": saved.size,
                "image": mime is not None, "mime": mime}

    def save_file_stream(self, stream, name: str, *, snapshot: AttachmentSnapshot | None = None) -> FileAttachment:
        try:
            return self.files.save_stream(stream, name, rollback=snapshot._rollback if snapshot is not None else None)
        except InvalidAttachmentName as error:
            raise AttachmentRejected(str(error)) from error

    async def save_file_upload(self, read, name: str) -> FileAttachment:
        try:
            return await self.files.save_async(read, name)
        except InvalidAttachmentName as error:
            raise AttachmentRejected(str(error)) from error

    def save_file_path(self, source: Path) -> FileAttachment:
        try:
            return self.files.save_path(source)
        except (InvalidAttachmentName, FileNotFoundError) as error:
            raise AttachmentRejected(
                "只能挂入本机已存在的文件" if isinstance(error, FileNotFoundError)
                else str(error)
            ) from error

    def save_image(self, data: bytes, declared_mime: str, *, snapshot: AttachmentSnapshot | None = None) -> AttachmentRef:
        stored, mime, size, source_size = _admit(data, declared_mime)
        digest = sha256(stored).hexdigest()
        path = self._root / digest
        # A share can discard only its private name. Another writer of the same
        # digest always acquires the durable name before returning its reference.
        target = _pin_image(path) if snapshot is None else path.with_suffix(".snapshot")
        if not path.is_file() and not target.is_file():
            self._root.mkdir(parents=True, exist_ok=True)
            staging = self._root / f".staging-{uuid4().hex}"
            try:
                staging.write_bytes(stored)
                staging.replace(target)
                if snapshot is not None:
                    snapshot._rollback.callback(target.unlink, missing_ok=True)
                    snapshot._images.append(target)
            except BaseException as error:
                try:
                    staging.unlink(missing_ok=True)
                except OSError as cleanup_error:
                    raise BaseExceptionGroup("image write and cleanup failed", [error, cleanup_error]) from None
                raise
        return AttachmentRef(
            f"{_ATTACHMENT_ID_PREFIX}{digest}",
            mime,
            size[0],
            size[1],
            source_size[0],
            source_size[1],
        )

    def path(self, attachment_id: str) -> Path:
        if is_file_attachment_id(attachment_id):
            return self.files.source(attachment_id)
        if not is_valid_attachment_id(attachment_id):
            raise ValueError("attachment id 格式无效")
        return _pin_image(self._root / attachment_id[len(_ATTACHMENT_ID_PREFIX) :])

    def owns(self, attachment_id: str) -> bool:
        """只检查本会话登记，不检查挂入的外部路径是否仍存在。"""

        if is_file_attachment_id(attachment_id):
            return self.files.owns(attachment_id)
        if not is_image_attachment_id(attachment_id):
            raise ValueError("attachment id 格式无效")
        return (self._root / attachment_id.removeprefix(_ATTACHMENT_ID_PREFIX)).is_file()

    def export_files(self, directory: Path, refs: list[str]) -> list[str]:
        root = Path(tempfile.mkdtemp(prefix="konden-materials-", dir=directory))
        paths = []
        for index, ref in enumerate(refs):
            source = self.path(ref)
            name = source.name if is_file_attachment_id(ref) else "image." + self.inspect(ref).mime.split("/")[1]
            target = root / str(index + 1) / name
            target.parent.mkdir()
            shutil.copyfile(source, target)
            paths.append(str(target.relative_to(directory)))
        return paths

    def import_refs(self, source: AttachmentStore, refs: tuple[str, ...]) -> tuple[str, ...]:
        imported = []
        for ref in refs:
            if is_file_attachment_id(ref):
                path = source.path(ref)
                with path.open("rb") as stream:
                    imported.append(self.save_file_stream(stream, path.name).attachment_id)
            else:
                imported.append(self.save_image(source.read(ref), source.inspect(ref).mime).attachment_id)
        return tuple(imported)

    def read(self, attachment_id: str) -> bytes:
        # 附件缺失是持久化损坏，原样抛出，不降级成「没图」。
        return self.path(attachment_id).read_bytes()

    def inspect(self, attachment_id: str) -> AttachmentRef:
        """从已落盘字节还原引用。用户消息的 artifact_refs 只有 id。"""

        with Image.open(self.path(attachment_id)) as image:
            mime = _MIME_BY_FORMAT[image.format]
            width, height = image.size
        return AttachmentRef(attachment_id, mime, width, height, width, height)


def _outcome_images(event) -> list[dict[str, object]]:
    payload = event.payload
    if not isinstance(payload, CommandOutcomeReceived) or payload.outcome.value is None:
        return []
    value = thaw_value(payload.outcome.value)
    if type(value) is not dict:
        return []
    return value.get("images", [])


class AttachmentGateway:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def for_session(self, session_id: str) -> AttachmentStore:
        drawer = sha256(session_id.encode("utf-8")).hexdigest()
        return AttachmentStore(self._root / drawer / ".attachments")

    async def available_in_session(self, session_id: str, attachment_id: str) -> bool:
        """本会话挂入或历史引用过的附件；历史引用的字节缺失由读取方暴露为损坏。"""

        store = self.for_session(session_id)
        if store.owns(attachment_id):
            return True
        drawer = sha256(session_id.encode("utf-8")).hexdigest()
        journal = self._root / drawer / "journal.sqlite"
        if not journal.is_file():
            return False
        for event in await SqliteJournal(journal).snapshot(session_id):
            if attachment_id in event.artifact_refs:
                return True
            if any(image["id"] == attachment_id for image in _outcome_images(event)):
                return True
        return False


READ_IMAGE_SCHEMA: dict[str, object] = {
    "type": "function",
    "function": {
        "name": "read_image",
        "description": (
            "重新查看本对话中用户或工具曾提供的图片。"
            "只能用本对话中出现过的图片 id；摘要提到图片不代表你现在看得到它。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "pattern": r"^sha256:[0-9a-f]{64}$",
                },
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
}


def read_image_binding(journal, store: AttachmentStore) -> dict[str, ToolBinding]:
    async def handler(context, arguments):
        attachment_id = arguments.get("id")
        if set(arguments) != {"id"} or not is_valid_attachment_id(attachment_id):
            return {
                "ok": False,
                "code": "INVALID_ARGUMENT",
                "error": "需要本对话中出现过的附件 id",
            }
        if not is_image_attachment_id(attachment_id):
            return {"ok": False, "code": "NOT_AN_IMAGE", "error": "该附件是普通文件，请使用消息中的材料路径读取"}
        for event in await journal.snapshot(context.session_id):
            if attachment_id in event.artifact_refs:
                return {
                    "ok": True,
                    "code": "IMAGE_READ",
                    "data": {"id": attachment_id},
                    "images": [store.inspect(attachment_id).to_block()],
                }
            for image in _outcome_images(event):
                if image["id"] == attachment_id:
                    store.read(attachment_id)
                    return {
                        "ok": True,
                        "code": "IMAGE_READ",
                        "data": {"id": attachment_id},
                        "images": [image],
                    }
        return {
            "ok": False,
            "code": "IMAGE_NOT_IN_SESSION",
            "error": "本对话中没有这张图片。",
        }

    return {"read_image": ToolBinding(handler)}

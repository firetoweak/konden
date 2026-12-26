"""用户文件原件与由已提交引用生成的具名材料视图，不负责格式解析。"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
from typing import BinaryIO
from uuid import uuid4

_FILE_ID = re.compile(r"^file:[0-9a-f]{32}$")
_MOUNT_SUFFIX = ".mount"
_COPY_CHUNK = 1024 * 1024


class InvalidAttachmentName(ValueError):
    """上传边界的文件名不适用于本机文件系统。"""


def is_file_attachment_id(value: object) -> bool:
    return type(value) is str and _FILE_ID.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class FileAttachment:
    attachment_id: str
    name: str
    size: int


def validate_attachment_name(name: str) -> None:
    if (
        type(name) is not str or name in {"", ".", ".."}
        or any(character in name for character in ("/", "\\", "\x00"))
        or (os.name == "nt" and (
            any(ord(character) < 32 or character in ':*?"<>|' for character in name)
            or name.endswith((" ", "."))
            or name.split(".", 1)[0].upper() in {
                "CON", "PRN", "AUX", "NUL",
                *(f"COM{i}" for i in range(1, 10)),
                *(f"LPT{i}" for i in range(1, 10)),
            }
        ))
    ):
        raise InvalidAttachmentName("附件名称必须是有效的单个文件名")


def _link_or_copy(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.parent.parent / f".staging-{uuid4().hex}"
    try:
        try:
            os.link(source, staging)
        except OSError:
            shutil.copyfile(source, staging)
        staging.replace(dest)
    except BaseException:
        if staging.exists():
            staging.unlink(missing_ok=True)
        raise


class FileAttachmentStore:
    # Stage beside the ID directory to avoid adding two UUIDs to a long Windows path.
    def __init__(self, originals: Path, materials: Path):
        self.originals = originals
        self.materials = materials

    def save_stream(self, stream: BinaryIO, name: str, *, rollback: ExitStack | None = None) -> FileAttachment:
        if not callable(getattr(stream, "read", None)):
            raise TypeError("file stream must be a binary IO")
        validate_attachment_name(name)
        attachment_id, directory = self._create_original()
        target = directory / name
        staging = self.originals / f".staging-{uuid4().hex}"
        try:
            with staging.open("wb") as handle:
                shutil.copyfileobj(stream, handle, length=_COPY_CHUNK)
            staging.replace(target)
            attachment = FileAttachment(attachment_id, name, target.stat().st_size)
        except BaseException as error:
            try:
                staging.unlink(missing_ok=True)
                shutil.rmtree(directory)
            except OSError as cleanup_error:
                raise BaseExceptionGroup("attachment write and cleanup failed", [error, cleanup_error]) from None
            raise
        if rollback is not None:
            rollback.callback(shutil.rmtree, directory)
        return attachment

    async def save_async(self, read, name: str) -> FileAttachment:
        if not callable(read):
            raise TypeError("file read must be callable")
        validate_attachment_name(name)
        attachment_id, directory = self._create_original()
        target = directory / name
        staging = self.originals / f".staging-{uuid4().hex}"
        try:
            with staging.open("wb") as handle:
                while True:
                    chunk = await read(_COPY_CHUNK)
                    if not chunk:
                        break
                    handle.write(chunk)
            staging.replace(target)
        except BaseException:
            if staging.exists():
                staging.unlink(missing_ok=True)
            raise
        return FileAttachment(attachment_id, name, target.stat().st_size)

    def save_path(self, source: Path) -> FileAttachment:
        if not isinstance(source, Path):
            raise TypeError("file source must be Path")
        resolved = source.resolve()
        if not resolved.is_file():
            raise FileNotFoundError(resolved)
        validate_attachment_name(resolved.name)
        attachment_id, _directory = self._create_original()
        self._mount_pointer(attachment_id).write_text(
            str(resolved), encoding="utf-8",
        )
        return FileAttachment(attachment_id, resolved.name, resolved.stat().st_size)

    def source(self, attachment_id: str) -> Path:
        if not is_file_attachment_id(attachment_id):
            raise ValueError("file attachment id 格式无效")
        directory = self._directory(attachment_id)
        pointer = self._mount_pointer(attachment_id)
        if pointer.is_file():
            text = pointer.read_text(encoding="utf-8")
            path = Path(text)
            if not text or not path.is_absolute():
                raise ValueError("挂载指针必须是绝对路径")
            return path
        if directory.exists():
            entries = tuple(directory.iterdir())
            if len(entries) != 1 or not entries[0].is_file():
                raise ValueError("附件原件目录必须且只能包含一个文件")
            return entries[0]
        raise FileNotFoundError(directory)

    def owns(self, attachment_id: str) -> bool:
        if not is_file_attachment_id(attachment_id):
            raise ValueError("file attachment id 格式无效")
        return self._directory(attachment_id).is_dir() or self._mount_pointer(attachment_id).is_file()

    def describe(self, attachment_id: str) -> FileAttachment:
        path = self.source(attachment_id)
        return FileAttachment(attachment_id, path.name, path.stat().st_size)

    def materialize(self, attachment_id: str) -> Path:
        source = self.source(attachment_id)
        directory = self.materials / attachment_id.removeprefix("file:")
        target = directory / source.name
        if not target.is_file():
            _link_or_copy(source, target)
        return target

    def _create_original(self) -> tuple[str, Path]:
        attachment_id = f"file:{uuid4().hex}"
        directory = self._directory(attachment_id)
        directory.mkdir(parents=True)
        return attachment_id, directory

    def _directory(self, attachment_id: str) -> Path:
        return self.originals / attachment_id.removeprefix("file:")

    def _mount_pointer(self, attachment_id: str) -> Path:
        directory = self._directory(attachment_id)
        return directory.with_name(directory.name + _MOUNT_SUFFIX)

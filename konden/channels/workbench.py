"""Workspace file browsing and explicit import of editable working copies."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from hashlib import sha256
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
from secrets import token_hex
import shutil
import stat
import subprocess
import sys
import tempfile
from threading import Lock
from typing import BinaryIO

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.datastructures import UploadFile

from konden.assistant.attachments import (
    AttachmentStore,
    is_image_attachment_id,
    is_valid_attachment_id,
)
from konden.assistant.file_attachments import (
    InvalidAttachmentName,
    validate_attachment_name,
)
from konden.assistant.file_versions import file_version
from konden.channels.local_browser import require_local_browser
from konden.paths import KondenHome

_IGNORED_NAMES = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    ".tools",
    "__pycache__",
    "node_modules",
    "konden-env",
})
_COPIES = "工作副本"
_MAX_TEXT = 2 * 1024 * 1024
_TASK_ID = r"^command_[0-9a-f]{32}$"


def _resolve_workspace_path(root: Path, relative: str) -> tuple[Path, str]:
    root = root.resolve()
    cleaned = relative.replace("\\", "/").strip()
    if cleaned in {"", "."}:
        return root, ""
    if cleaned.startswith("/") or "\x00" in cleaned or (os.name == "nt" and ":" in cleaned):
        raise HTTPException(403, "路径超出当前工作区范围。")
    pure = PurePosixPath(cleaned)
    if any(part in {"", ".", ".."} for part in pure.parts):
        raise HTTPException(403, "路径超出当前工作区范围。")
    target = (root / Path(*pure.parts)).resolve()
    if not target.is_relative_to(root):
        raise HTTPException(403, "路径超出当前工作区范围。")
    return target, pure.as_posix()


def _list_directory(root: Path, target: Path, rel: str) -> dict[str, object]:
    if not target.is_dir():
        raise HTTPException(404, "找不到对应目录。")
    entries: list[dict[str, object]] = []
    for child in target.iterdir():
        if child.name in _IGNORED_NAMES:
            continue
        try:
            resolved = child.resolve()
            if not resolved.is_relative_to(root):
                continue
            stat = resolved.stat()
            is_dir = resolved.is_dir()
        except OSError:
            continue
        child_rel = f"{rel}/{child.name}" if rel else child.name
        entries.append({
            "name": child.name,
            "path": child_rel,
            "is_dir": is_dir,
            "size": None if is_dir else stat.st_size,
        })
    entries.sort(key=lambda item: (not item["is_dir"], str(item["name"]).lower()))
    parent = "" if not rel else (PurePosixPath(rel).parent.as_posix() if "/" in rel else "")
    return {
        "root_name": root.name,
        "path": rel,
        "parent": None if not rel else parent,
        "entries": entries,
    }


def _copy_file(root: Path, name: str, source: BinaryIO) -> JSONResponse:
    try:
        validate_attachment_name(name)
    except InvalidAttachmentName as error:
        raise HTTPException(422, str(error)) from error
    length = len(name.encode("utf-16-le")) // 2 if os.name == "nt" else len(os.fsencode(name))
    if length > 255 or name != name.rstrip() or (os.name == "nt" and os.path.isreserved(name)):
        raise HTTPException(422, "文件名过长或包含不支持的字符。")

    copies = root / _COPIES
    if copies.resolve() != copies:
        raise HTTPException(403, "工作副本目录不能是链接。")
    try:
        copies.mkdir(exist_ok=True)
    except FileExistsError as error:
        raise HTTPException(409, "工作副本目录已被同名文件占用。") from error

    with ExitStack() as rollback:
        directory = Path(tempfile.mkdtemp(prefix="", dir=copies))
        rollback.callback(directory.rmdir)
        target = directory / name
        if os.name == "nt" and len(str(target).encode("utf-16-le")) // 2 >= 260:
            raise HTTPException(422, "工作副本路径过长，请缩短文件名。")
        with target.open("xb") as output:
            rollback.callback(target.unlink, missing_ok=True)
            shutil.copyfileobj(source, output)
        info = target.stat()
        rollback.pop_all()
    return JSONResponse(
        {"name": name, "path": target.relative_to(root).as_posix(), "size": info.st_size},
        status_code=201, headers={"ETag": file_version(info)},
    )


def _copy_attachment(root: Path, store: AttachmentStore, ref: str) -> JSONResponse:
    if not is_valid_attachment_id(ref) or not store.owns(ref):
        raise HTTPException(404, "找不到附件。")
    path = store.path(ref)
    if not path.is_file():
        raise HTTPException(404, "找不到附件原件。")
    name = "image." + store.inspect(ref).mime.split("/")[1] if is_image_attachment_id(ref) else path.name
    with path.open("rb") as source:
        return _copy_file(root, name, source)


def _file_stat(target: Path) -> os.stat_result:
    try:
        info = target.stat()
    except (FileNotFoundError, NotADirectoryError) as error:
        raise HTTPException(404, "找不到对应文件。") from error
    if not stat.S_ISREG(info.st_mode):
        raise HTTPException(404, "找不到对应文件。")
    return info


def _check_version(target: Path, version: str) -> os.stat_result:
    if target.resolve() != target:
        raise HTTPException(403, "不能通过链接操作文件。")
    info = _file_stat(target)
    if file_version(info) != version:
        raise HTTPException(412, "文件已更改，请刷新预览后重试。")
    return info


def _result_file(home: KondenHome, root: Path, path: str, version: str, task: str | None, snapshot: str) -> Path:
    # Bind every field to the random receipt. The caller's task label is not proof of authorship.
    key = json.dumps([os.path.normcase(str(root)), path, version, task, snapshot]).encode()
    target = home.state_root / "results" / sha256(key).hexdigest()
    if target.resolve() != target or target.is_relative_to(root):
        raise HTTPException(403, "交付副本必须保存在工作区外的个人数据目录。")
    return target


def _validate_text(data: bytes) -> None:
    if len(data) > _MAX_TEXT:
        raise HTTPException(413, "仅支持编辑不超过 2 MB 的文本。")
    if b"\0" in data:
        raise HTTPException(422, "不能将二进制文件作为文本保存。")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise HTTPException(422, "仅支持编辑 UTF-8 文本。") from error


def _write_file(root: Path, path: str, version: str, data: bytes, lock: Lock) -> Response:
    target, rel = _resolve_workspace_path(root, path)
    if target != root / rel or path != rel:
        raise HTTPException(403, "请使用工作区内文件的原始相对路径。")
    _validate_text(data)
    info = _check_version(target, version)
    if not info.st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
        raise HTTPException(403, "文件为只读，无法保存。")
    try:
        with target.open("rb") as source:
            _validate_text(source.read(_MAX_TEXT + 1))
        with ExitStack() as cleanup:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
                staged = Path(output.name)
                cleanup.callback(staged.unlink, missing_ok=True)
                output.write(data)
            staged.chmod(stat.S_IMODE(info.st_mode) & 0o777)
            saved = file_version(staged.stat())
            # Serialize the final comparison and replace across workbench requests.
            # An external editor or shell does not participate in this lock.
            with lock:
                _check_version(target, version)
                staged.replace(target)
            cleanup.pop_all()
    except PermissionError as error:
        raise HTTPException(403, "文件被占用或没有写入权限。") from error
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError) as error:
        raise HTTPException(412, "文件已移动或删除，未保存。") from error
    return Response(status_code=204, headers={"ETag": saved})


def _save_result(home: KondenHome, root: Path, path: str, match: str | None, task: str | None):
    if not match:
        raise HTTPException(428, "请先预览文件，再按预览版本交付。")
    target, rel = _resolve_workspace_path(root, path)
    if target != root / rel or path != rel:
        raise HTTPException(403, "请使用工作区内文件的原始相对路径。")
    info = _check_version(target, match)
    result = {"path": rel, "version": match}
    if task is not None:
        result["task"] = task
    if target.suffix.lower() in {".html", ".htm"}:
        with target.open("rb") as source:
            data = source.read(_MAX_TEXT + 1)
        if len(data) > _MAX_TEXT:
            raise HTTPException(413, "仅支持不超过 2 MB 的 HTML 文件。")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise HTTPException(422, "请将 HTML 文件保存为 UTF-8 编码。") from error
        _check_version(target, match)
        return result
    snapshot = token_hex(32)
    copy = _result_file(home, root, rel, match, task, snapshot)
    copy.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as rollback:
        # Only release the receipt after both the open file and its path have been checked.
        try:
            source = target.open("rb")
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError) as error:
            raise HTTPException(412, "文件已更改，请刷新预览后重试。") from error
        with source, copy.open("xb") as output:
            rollback.callback(copy.unlink, missing_ok=True)
            shutil.copyfileobj(source, output)
            if output.tell() != info.st_size or file_version(os.fstat(source.fileno())) != match:
                raise HTTPException(412, "文件已更改，请刷新预览后重试。")
        _check_version(target, match)
        copy.chmod(stat.S_IRUSR)
        rollback.pop_all()
    return {**result, "snapshot": snapshot}


def _reveal_windows(target: Path) -> None:
    import ctypes

    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_ulong,
    ]
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.ILFree.restype = None

    hr_init = ole32.CoInitializeEx(None, 0x2)
    try:
        pidl = shell32.ILCreateFromPathW(str(target))
        if not pidl:
            raise OSError(f"无法定位路径：{target}")
        try:
            hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
            if hr != 0:
                raise OSError(f"无法打开系统文件管理器（0x{hr & 0xFFFFFFFF:08x}）")
        finally:
            shell32.ILFree(pidl)
    finally:
        if hr_init in (0, 1):
            ole32.CoUninitialize()


def _open_in_file_manager(target: Path) -> None:
    if os.name == "nt":
        if target.is_dir():
            os.startfile(str(target))
            return
        if target.is_file():
            _reveal_windows(target)
            return
        os.startfile(str(target.parent))
        return
    if sys.platform == "darwin":
        command = ["open", str(target)] if target.is_dir() else ["open", "-R", str(target)]
    else:
        command = ["xdg-open", str(target if target.is_dir() else target.parent)]
    subprocess.Popen(command, start_new_session=True)


def _download(target: Path, name: str, version: str | None = None):
    info = _file_stat(target)
    media_type, _ = mimetypes.guess_type(name)
    return FileResponse(target, media_type=media_type or "application/octet-stream", filename=name,
                        stat_result=info, headers={"ETag": version or file_version(info)})


def mount_workbench(app: FastAPI, home: KondenHome) -> None:
    async def workspace() -> Path:
        try:
            return await app.state.main.workspace_directory()
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from error

    @app.get("/api/workbench/files")
    async def list_files(path: str = Query(default="")):
        root = await workspace()
        target, rel = _resolve_workspace_path(root, path)
        return await asyncio.to_thread(_list_directory, root, target, rel)

    @app.post("/api/workbench/open-folder", status_code=204)
    async def open_folder(request: Request, path: str = Query(default="", max_length=2048)):
        require_local_browser(request)
        root = await workspace()
        target, _ = _resolve_workspace_path(root, path)
        if not target.exists():
            raise HTTPException(404, "找不到对应文件或目录。")
        try:
            await asyncio.to_thread(_open_in_file_manager, target)
        except OSError as error:
            raise HTTPException(500, "无法打开系统文件管理器。") from error
        return Response(status_code=204)

    @app.get("/api/workbench/relative")
    async def relative_path(path: str = Query(min_length=1, max_length=4096)) -> str | None:
        # Classify the link without probing an external path. Reads and writes
        # still go through the normal workspace boundary, including symlinks.
        root = await workspace()
        target = Path(path)
        if not target.is_relative_to(root) or ".." in target.parts or target == root:
            return None
        return target.relative_to(root).as_posix()

    @app.get("/api/workbench/file")
    @app.head("/api/workbench/file")
    async def read_file(path: str = Query(min_length=1)):
        target, _ = _resolve_workspace_path(await workspace(), path)
        return await asyncio.to_thread(_download, target, target.name)

    writes = Lock()

    @app.put("/api/workbench/file")
    async def write_file(request: Request, path: str = Query(min_length=1, max_length=2048)):
        version = request.headers.get("if-match")
        if not version:
            raise HTTPException(428, "请先打开要编辑的文件。")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > _MAX_TEXT:
                raise HTTPException(413, "仅支持编辑不超过 2 MB 的文本。")
            data.extend(chunk)
        return await asyncio.to_thread(_write_file, await workspace(), path, version, bytes(data), writes)

    @app.post("/api/workbench/result", status_code=201)
    async def save_result(request: Request, path: str = Query(min_length=1, max_length=2048),
                          task: str | None = Query(None, pattern=_TASK_ID)):
        version = request.headers.get("if-match")
        if task is None and version:
            task = await app.state.main.workspace_source(path, version)
        return await asyncio.to_thread(_save_result, home, await workspace(), path, version, task)

    @app.get("/api/workbench/result")
    @app.head("/api/workbench/result")
    async def read_result(path: str = Query(min_length=1, max_length=2048),
                          version: str = Query(min_length=1, max_length=128),
                          snapshot: str = Query(pattern=r"^[0-9a-f]{64}$"),
                          task: str | None = Query(None, pattern=_TASK_ID)):
        if PurePosixPath(path).suffix.lower() in {".html", ".htm"}:
            raise HTTPException(404, "请直接打开工作区中的 HTML 文件。")
        copy = _result_file(home, await workspace(), path, version, task, snapshot)
        return await asyncio.to_thread(_download, copy, PurePosixPath(path).name, version)

    @app.post("/api/workbench/import", status_code=201)
    async def import_file(request: Request):
        async with request.form(max_files=1, max_fields=1) as form:
            if len(form.multi_items()) == 1:
                file = form.get("file")
                if isinstance(file, UploadFile):
                    return await asyncio.to_thread(_copy_file, await workspace(), file.filename or "", file.file)
                ref = form.get("attachment_id")
                if isinstance(ref, str):
                    return await asyncio.to_thread(_copy_attachment, await workspace(), app.state.main.attachments, ref)
            raise HTTPException(422, "请选择一个文件或一份附件。")

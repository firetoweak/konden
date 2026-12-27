from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
from typing import Any, Literal

from pydantic import BaseModel, Field

from konden.filesystem import FileAccess, read_text
from konden.filesystem.workspace import (
    EnvironmentInputError,
    InvalidEnvironmentPath,
    ResolvedEnvironmentPath,
    WorkspacePathResolver,
)
from konden.tools.results import environment_error, file_error_message
from konden.tools.spec import PydanticParameters, ToolSpec

RG_NOT_FOUND_HINT = "本机缺少 ripgrep，grep 暂不可用；已知路径时改用 read_file，并告诉用户需要安装 ripgrep。"
FD_NOT_FOUND_HINT = "本机缺少 fd，glob 暂不可用；已知路径时改用 read_file，并告诉用户需要安装 fd。"

GLOB_DESCRIPTION = """
按名称递归查找普通文件和目录（含空目录），不跟随符号链接。搜内容用 grep。
默认跳过隐藏项和忽略项。include_hidden=true 包含以 . 开头的名称，include_ignored=true 包含 .gitignore、.ignore、.fdignore 匹配项。两者可同时开启。
path 可直接指定被跳过的目录，内部仍按上述规则过滤。仅当 path 在 .git 内时才搜索其中内容。
truncated=true 时将 next_offset 传给 offset 继续。搜索失败不能视为无匹配。
""".strip()

GREP_DESCRIPTION = """
搜索文本，按行返回匹配位置和内容。查文件名用 glob。
默认跳过隐藏项和忽略项。include_hidden=true 包含以 . 开头的名称，include_ignored=true 包含 .gitignore、.ignore、.rgignore 匹配项。两者可同时开启。
path 可直接指定被跳过的文件或目录，目录内部仍按上述规则过滤。仅当 path 在 .git 内时才搜索其中内容。
truncated=true 时将 next_offset 传给 offset 继续。content_truncated=true 时用 read_file 查看该行。搜索失败不能视为无匹配。
""".strip()

READ_FILE_DESCRIPTION = """
用途：读取已知文本文件的行范围，返回内容、行号和分页状态。
何时使用：已经知道文件路径、需要查看 grep 命中的完整上下文或在修改前取得真实 old_block 时使用；不知道路径先用 glob/grep，不要用它读取二进制文件。
关键限制：offset 从 1 开始；单次最多 2000 行和 8000 字符。返回原始文本及换行，可直接用于精确替换。
续读：truncated=true 时将 next_offset 和 next_char_offset 分别传给 offset 和 char_offset。超长行可分段读取，行号可能不变。
""".strip()


RG_STREAM_LIMIT_BYTES = 20 * 1024 * 1024
MAX_READ_CHARS = 8_000
MAX_GREP_HIT_CHARS = 2_000
MAX_GREP_PAGE_CHARS = 8_000
MAX_GREP_SUBMATCHES = 100
MAX_RG_ERROR_CHARS = 4_000
GREP_SHUTDOWN_TIMEOUT_SECONDS = 5


class GlobInput(BaseModel):
    pattern: str = Field(
        description="不含 / 时匹配名称（如 *.py），含 / 时匹配相对 path 的完整路径（如 src/**/*.py）。** 匹配零层或多层目录"
    )
    path: str = Field(default=".", description="搜索起始目录")
    kind: Literal["file", "dir", "any"] = "any"
    max_depth: int | None = Field(default=None, ge=1, description="目录深度，1 仅当前层，默认不限")
    include_hidden: bool = False
    include_ignored: bool = False
    offset: int = Field(default=0, ge=0, description="跳过的匹配项数")
    max_results: int = Field(default=10, ge=1, le=100)
    timeout_seconds: int = Field(default=30, ge=1)


class ReadFileInput(BaseModel):
    path: str = Field(description="要读取的文件路径")
    offset: int = Field(default=1, ge=1, description="读取起始行号，从 1 开始")
    char_offset: int = Field(default=0, ge=0, description="在起始行内跳过的字符数，从 0 开始，续读用 next_char_offset")
    limit: int = Field(default=200, ge=1, le=2000, description="最多读取行数，范围 1 到 2000")


class GrepInput(BaseModel):
    query: str = Field(description="正则表达式，按字面搜索时需转义正则元字符")
    path: str = Field(default=".", description="要搜索的文件或目录")
    include_hidden: bool = False
    include_ignored: bool = False
    offset: int = Field(default=0, ge=0, description="跳过的匹配行数")
    max_results: int = Field(default=10, ge=1, le=100)
    timeout_seconds: int = Field(default=30, ge=1)


def _require_existing(
    resolver: WorkspacePathResolver,
    path: str,
    *,
    expect: Literal["file", "dir", "any"],
) -> tuple[ResolvedEnvironmentPath | None, dict[str, Any] | None]:
    resolved = resolver.resolve(path)
    native = resolved.native_path
    if not native.exists():
        return None, {
            "ok": False,
            "code": "NOT_FOUND",
            "error": f"路径不存在: {path}",
        }
    if expect == "file" and not native.is_file():
        return None, {
            "ok": False,
            "code": "NOT_A_FILE",
            "error": f"不是文件: {path}",
        }
    if expect == "dir" and not native.is_dir():
        return None, {
            "ok": False,
            "code": "NOT_A_DIR",
            "error": f"不是目录: {path}",
        }
    return resolved, None


def _is_within_git_dir(path: Path) -> bool:
    return any(part == ".git" for part in path.parts)


def _rg_scope_args(
    native_path: Path,
    *,
    include_hidden: bool,
    include_ignored: bool,
) -> list[str]:
    args: list[str] = []
    if include_hidden:
        args.append("--hidden")
    if include_ignored:
        args.append("--no-ignore")
    if include_hidden and not _is_within_git_dir(native_path):
        args.extend(["--glob", "!.git/"])
    return args


def _rg_scope_hint(
    native_path: Path,
    *,
    include_hidden: bool,
    include_ignored: bool,
) -> str | None:
    skipped: list[str] = []
    if not include_hidden:
        skipped.append("隐藏文件/目录")
    elif not _is_within_git_dir(native_path):
        skipped.append(".git")
    if not include_ignored:
        skipped.append("gitignore 匹配项")
    if not skipped:
        return None
    knobs: list[str] = []
    if not include_hidden:
        knobs.append("include_hidden=true")
    if not include_ignored:
        knobs.append("include_ignored=true")
    knobs.append("或把 path 指到目标目录")
    return f"已跳过{'、'.join(skipped)}。需要时设 {' / '.join(knobs)}。"


def _matches_glob(path: str, pattern: str) -> bool:
    candidate = PurePosixPath(path)
    if "/" not in pattern:
        return PurePosixPath(candidate.name).match(pattern)
    return candidate.full_match(pattern)


async def _stop_process(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        proc.terminate()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), GREP_SHUTDOWN_TIMEOUT_SECONDS)
    except TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            return
        await proc.wait()


async def _fd_entries(executable: str, search_root: Path, raw: GlobInput) -> dict[str, Any]:
    args = ["--print0", "--color", "never", "--show-errors"]
    if raw.include_hidden:
        args.append("--hidden")
    if raw.include_ignored:
        args.append("--no-ignore")
    if not _is_within_git_dir(search_root):
        args.extend(["--exclude", ".git"])
    kinds = ("file", "directory") if raw.kind == "any" else (raw.kind,)
    for kind in kinds:
        args.extend(["--type", kind])
    if raw.max_depth is not None:
        args.extend(["--max-depth", str(raw.max_depth)])
    try:
        proc = await asyncio.create_subprocess_exec(
            executable,
            *args,
            "--",
            ".",
            ".",
            cwd=search_root,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=RG_STREAM_LIMIT_BYTES,
        )
    except OSError as exc:
        return _filesystem_failure("GLOB_FAILED", str(search_root), exc)
    timed_out = False
    try:
        try:
            async with asyncio.timeout(raw.timeout_seconds):
                stdout, stderr = await proc.communicate()
        except TimeoutError:
            timed_out = True
            await _stop_process(proc)
            stdout, stderr = b"", b""
    except BaseException:
        cleanup = asyncio.create_task(_stop_process(proc))
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
        raise
    if timed_out:
        return {
            "ok": False,
            "code": "GLOB_TIMEOUT",
            "error": f"路径搜索超过 {raw.timeout_seconds} 秒",
        }
    stderr_text = stderr.decode("utf-8", errors="replace").strip()[:MAX_RG_ERROR_CHARS]
    if proc.returncode != 0 or stderr_text:
        return {
            "ok": False,
            "code": "GLOB_FAILED",
            "error": stderr_text or f"路径搜索失败，退出码 {proc.returncode}",
        }
    entries: list[tuple[str, Literal["file", "dir"]]] = []
    for entry in stdout.split(b"\0"):
        if not entry:
            continue
        # fd's unformatted output marks directories with the native separator.
        kind = "dir" if entry.endswith(os.fsencode(os.sep)) else "file"
        entries.append((Path(os.fsdecode(entry)).as_posix(), kind))
    return {"ok": True, "entries": entries}


def create_file_read_specs(binding: FileAccess) -> list[ToolSpec]:
    resolver = binding.resolver

    async def glob(raw: GlobInput) -> dict[str, Any]:
        try:
            resolved_search, err = _require_existing(
                resolver, raw.path, expect="dir"
            )
            if err:
                return err
            assert resolved_search is not None

            pattern = raw.pattern.replace("\\", "/")
            pattern_path = Path(pattern)
            if pattern_path.is_absolute() or pattern_path.drive:
                raise InvalidEnvironmentPath("glob pattern 必须相对搜索起点")
            if ".." in pattern_path.parts:
                raise InvalidEnvironmentPath("glob pattern 不能包含 ..")
        except EnvironmentInputError as exc:
            return environment_error(exc)
        except OSError as exc:
            return _filesystem_failure("GLOB_FAILED", raw.path, exc)

        # pathlib 把 "" 和 "." 都当成空 parts，match 会抛 ValueError("empty pattern")
        if not pattern.strip() or not PurePosixPath(pattern).parts:
            return {
                "ok": False,
                "error": "pattern 不能为空（不要传空字符串或单独的 .）",
                "code": "EMPTY_PATTERN",
            }
        executable = shutil.which("fd") or shutil.which("fdfind")
        if executable is None:
            return {"ok": False, "code": "GLOB_NOT_FOUND", "error": "未找到 fd", "hint": FD_NOT_FOUND_HINT}

        search_root = resolved_search.native_path
        listed = await _fd_entries(executable, search_root, raw)
        if not listed["ok"]:
            return {
                **listed,
                "path": raw.path,
            }

        def select():
            return sorted(
                item
                for item in listed["entries"]
                if _matches_glob(item[0], pattern)
            )
        selected = await asyncio.to_thread(select)
        page = selected[raw.offset:raw.offset + raw.max_results]
        truncated = len(selected) > raw.offset + raw.max_results
        matches = []
        for relative, candidate_kind in page:
            try:
                resolved_candidate = resolver.resolve(str(search_root / relative))
            except EnvironmentInputError:
                continue
            matches.append({
                "path": resolved_candidate.display_path,
                "kind": candidate_kind,
            })
        return {
            "ok": True,
            "code": "GLOB_COMPLETED",
            "pattern": raw.pattern,
            "path": raw.path,
            "matches": matches,
            "truncated": truncated,
            "next_offset": raw.offset + len(page) if truncated else None,
            "hint": None if matches else _rg_scope_hint(
                search_root,
                include_hidden=raw.include_hidden,
                include_ignored=raw.include_ignored,
            ),
        }

    async def grep(raw: GrepInput) -> dict[str, Any]:
        if not raw.query.strip():
            return {"ok": False, "code": "EMPTY_QUERY", "error": "query 不能为空"}
        if shutil.which("rg") is None:
            return {"ok": False, "code": "RG_NOT_FOUND", "error": "未找到 rg", "hint": RG_NOT_FOUND_HINT}
        try:
            resolved_path, err = _require_existing(
                resolver, raw.path, expect="any"
            )
        except EnvironmentInputError as exc:
            return environment_error(exc)
        except OSError as exc:
            return _filesystem_failure("RG_FAILED", raw.path, exc)
        if err:
            return err
        assert resolved_path is not None
        path = resolved_path.native_path

        hits = []
        skipped = 0
        truncated = False
        page_chars = 0
        try:
            proc = await asyncio.create_subprocess_exec(
                "rg",
                "--json",
                "--sort",
                "path",
                *_rg_scope_args(
                    path,
                    include_hidden=raw.include_hidden,
                    include_ignored=raw.include_ignored,
                ),
                "--",
                raw.query,
                str(path),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=RG_STREAM_LIMIT_BYTES,
            )
        except OSError as exc:
            return _filesystem_failure("RG_FAILED", raw.path, exc)
        assert proc.stdout is not None
        assert proc.stderr is not None

        async def drain_stderr() -> str:
            captured = bytearray()
            while chunk := await proc.stderr.read(4_096):
                remaining = MAX_RG_ERROR_CHARS - len(captured)
                if remaining > 0:
                    captured.extend(chunk[:remaining])
            return captured.decode("utf-8", errors="replace").strip()

        stderr_task = asyncio.create_task(drain_stderr())

        async def stop_process() -> str:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
                try:
                    await asyncio.wait_for(
                        proc.wait(),
                        GREP_SHUTDOWN_TIMEOUT_SECONDS,
                    )
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
            return await stderr_task

        timed_out = False
        protocol_error: str | None = None
        try:
            try:
                async with asyncio.timeout(raw.timeout_seconds):
                    while raw_bytes := await proc.stdout.readline():
                        raw_line = raw_bytes.decode("utf-8", errors="replace")
                        if not raw_line.strip():
                            continue
                        try:
                            obj = json.loads(raw_line)
                            if not isinstance(obj, dict):
                                raise TypeError("event must be object")
                            event_type = obj["type"]
                            if event_type != "match":
                                if event_type not in {"begin", "end", "summary"}:
                                    raise ValueError(
                                        f"unknown event type: {event_type}"
                                    )
                                continue
                            data = obj["data"]
                            if not isinstance(data, dict):
                                raise TypeError("match data must be object")
                            lines = data["lines"]
                            path_data = data["path"]
                            submatches = data["submatches"]
                            line_number = data["line_number"]
                            if (
                                not isinstance(lines, dict)
                                or type(lines["text"]) is not str
                                or not isinstance(path_data, dict)
                                or type(path_data["text"]) is not str
                                or type(line_number) is not int
                                or not isinstance(submatches, list)
                                or any(
                                    not isinstance(match, dict)
                                    or type(match["start"]) is not int
                                    or type(match["end"]) is not int
                                    for match in submatches
                                )
                            ):
                                raise TypeError("match payload fields are invalid")
                        except (
                            json.JSONDecodeError,
                            KeyError,
                            TypeError,
                            ValueError,
                        ) as exc:
                            protocol_error = (
                                "rg JSON 协议无效: "
                                f"{type(exc).__name__}: {exc}"
                            )
                            break
                        if event_type != "match":
                            continue
                        if skipped < raw.offset:
                            skipped += 1
                            continue
                        if len(hits) >= raw.max_results:
                            truncated = True
                            break

                        full_content = lines["text"].rstrip("\r\n")
                        content = full_content[:MAX_GREP_HIT_CHARS]
                        if hits and page_chars + len(content) > MAX_GREP_PAGE_CHARS:
                            truncated = True
                            break
                        hit_path = resolver.resolve(path_data["text"])
                        hits.append({
                            "file": hit_path.display_path,
                            "line": line_number,
                            "content": content,
                            "content_truncated": len(content) < len(full_content),
                            "submatches": [
                                {"start": match["start"], "end": match["end"]}
                                for match in submatches[:MAX_GREP_SUBMATCHES]
                            ],
                            "submatches_truncated": len(submatches) > MAX_GREP_SUBMATCHES,
                        })
                        page_chars += len(content)
                    if not truncated and protocol_error is None:
                        return_code = await proc.wait()
                        stderr = await stderr_task
            except TimeoutError:
                timed_out = True
                stderr = await stop_process()
            else:
                if truncated or protocol_error is not None:
                    stderr = await stop_process()
                    return_code = proc.returncode
        except BaseException:
            cleanup = asyncio.create_task(stop_process())
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
            raise

        if timed_out:
            return {
                "ok": False,
                "code": "RG_TIMEOUT",
                "error": f"rg 搜索超过 {raw.timeout_seconds} 秒",
            }
        if protocol_error is not None:
            return {
                "ok": False,
                "code": "RG_FAILED",
                "error": protocol_error,
                "hint": "搜索结果无法解析，不能据此断定没有匹配；缩小 path 后重试，或改用 glob/read_file。",
            }
        if not truncated and return_code == 2:
            return {
                "ok": False,
                "code": "RG_FAILED",
                "error": stderr or "rg 执行失败",
            }

        return {
            "ok": True,
            "code": "GREP_COMPLETED",
            "path": resolved_path.display_path,
            "query": raw.query,
            "hits": hits,
            "truncated": truncated,
            "next_offset": raw.offset + len(hits) if truncated else None,
        }

    async def read_file(raw: ReadFileInput) -> dict[str, Any]:
        try:
            resolved_path = resolver.resolve(raw.path)
        except EnvironmentInputError as exc:
            return environment_error(exc)
        except OSError as exc:
            return _filesystem_failure("FILE_READ_FAILED", raw.path, exc)
        path = resolved_path.native_path
        relative_path = resolved_path.display_path
        try:
            result = await read_text(path, offset=raw.offset, char_offset=raw.char_offset,
                                     limit=raw.limit, max_chars=MAX_READ_CHARS)
        except UnicodeDecodeError:
            result = {"ok": False, "code": "NOT_A_TEXT_FILE"}
        except OSError as exc:
            result = _filesystem_failure("FILE_READ_FAILED", relative_path, exc)
        return {**result, "path": relative_path}

    return [
        ToolSpec(
            name="glob",
            description=GLOB_DESCRIPTION,
            parameters=PydanticParameters(GlobInput),
            handler=glob,
        ),
        ToolSpec(
            name="grep",
            description=GREP_DESCRIPTION,
            parameters=PydanticParameters(GrepInput),
            handler=grep,
        ),
        ToolSpec(
            name="read_file",
            description=READ_FILE_DESCRIPTION,
            parameters=PydanticParameters(ReadFileInput),
            handler=read_file,
        ),
    ]


def _filesystem_failure(code: str, path: str, exc: OSError) -> dict[str, Any]:
    return {
        "ok": False,
        "code": code,
        "error": file_error_message(exc),
        "path": path,
    }

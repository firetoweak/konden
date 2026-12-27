"""UTF-8 file operations on the caller's resolved file view."""
import errno
from io import DEFAULT_BUFFER_SIZE
from os.path import commonprefix
from pathlib import Path
import stat
import unicodedata

from .lifecycle import settled


async def read_text(path: Path, *, offset: int, limit: int, max_chars: int, char_offset: int = 0):
    return await settled(_read_text, path, offset, limit, max_chars, char_offset)


def _skip_line(handle):
    """Skip in bounded chunks, even when the line is larger than memory."""
    while chunk := handle.readline(DEFAULT_BUFFER_SIZE):
        if chunk.endswith("\r") and len(chunk) == DEFAULT_BUFFER_SIZE:
            # readline(size) can stop between the two characters of CRLF.
            position = handle.tell()
            if handle.read(1) != "\n":
                handle.seek(position)
        if chunk.endswith(("\r", "\n")):
            return True
    return False


def _read_text(path, offset, limit, max_chars, char_offset):
    if not path.exists():
        return {"ok": False, "code": "NOT_FOUND"}
    if not path.is_file():
        return {"ok": False, "code": "NOT_A_FILE"}
    selected, length = [], 0
    next_offset = next_char_offset = truncated_by = None
    with path.open("r", encoding="utf-8", newline="") as handle:
        for _ in range(offset - 1):
            if not _skip_line(handle):
                return {"ok": False, "code": "OFFSET_OUT_OF_RANGE"}
        remaining = char_offset
        while remaining:
            part = handle.readline(min(remaining, DEFAULT_BUFFER_SIZE))
            if not part or part.endswith(("\r", "\n")):
                return {"ok": False, "code": "OFFSET_OUT_OF_RANGE"}
            remaining -= len(part)

        while line := handle.readline(max_chars + 1):
            if len(selected) >= limit or length + len(line) > max_chars:
                next_offset = offset + len(selected)
                next_char_offset = 0
                truncated_by = "lines" if len(selected) >= limit else "chars"
                if not selected:
                    # Keep ordinary lines whole, and never split CRLF across pages.
                    cut = max_chars - 1 if line.endswith("\r\n") else max_chars
                    selected.append(line[:cut])
                    next_char_offset = char_offset + cut
                break
            selected.append(line)
            length += len(line)
    if not selected and (offset != 1 or char_offset):
        return {"ok": False, "code": "OFFSET_OUT_OF_RANGE"}
    return {"ok": True, "code": "FILE_READ", "content": "".join(selected),
            "start_line": offset, "end_line": offset + len(selected) - 1,
            "next_offset": next_offset, "next_char_offset": next_char_offset,
            "truncated": truncated_by is not None, "truncated_by": truncated_by}


async def write_text(path: Path, content: str, *, overwrite: bool):
    return await settled(_write_text, path, content, overwrite)


def _write_text(path, content, overwrite):
    if path.is_dir():
        return {"ok": False, "code": "IS_A_DIR"}
    existed = path.exists()
    if existed and overwrite:
        _require_writable(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("w" if overwrite else "x", encoding="utf-8", newline="") as handle:
            handle.write(content)
    except FileExistsError:
        return {"ok": False, "code": "FILE_EXISTS"}
    return {"ok": True, "code": "FILE_OVERWRITTEN" if existed else "FILE_CREATED"}


async def replace_text(path: Path, edits: list[tuple[str, str, bool]]):
    return await settled(_replace_text, path, edits)


def _replace_text(path, edits):
    if not path.exists():
        return {"ok": False, "code": "NOT_FOUND"}
    if not path.is_file():
        return {"ok": False, "code": "NOT_A_FILE"}
    before = path.read_bytes()
    content = before.decode("utf-8")
    counts = []
    for index, (old, new, all_matches) in enumerate(edits, 1):
        count = content.count(old)
        if not count or (count > 1 and not all_matches):
            return {"ok": False, "failed_edit": index, "replacements": 0,
                    **_match_error(content, old, count, all_matches)}
        content = content.replace(old, new)
        counts.append(count)
    after = content.encode("utf-8")
    if before != after:
        _require_writable(path)
        with path.open("r+b") as handle:
            if len(before) == len(after):
                # Separate replacements must not rewrite the gaps between them.
                for offset in range(0, len(after), DEFAULT_BUFFER_SIZE):
                    a, b = before[offset:offset + DEFAULT_BUFFER_SIZE], after[offset:offset + DEFAULT_BUFFER_SIZE]
                    if a == b:
                        continue
                    start = len(commonprefix([a, b]))
                    end = len(b) - len(commonprefix([a[start:][::-1], b[start:][::-1]]))
                    handle.seek(offset + start)
                    handle.write(b[start:end])
            else:
                # Length changes necessarily move the suffix, but never
                # truncate the original before preserving its untouched prefix.
                start = len(commonprefix([before, after]))
                handle.seek(start)
                handle.write(after[start:])
                if len(after) < len(before):
                    handle.truncate(len(after))
    return {"ok": True, "code": "PATCH_APPLIED", "replacements": sum(counts), "counts": counts}


def _match_error(content, old, count, all_matches):
    if count:
        return {"code": "OLD_BLOCK_NOT_UNIQUE", "matches": count}
    if not all_matches:
        lines = content.splitlines(keepends=True)
        width = len(old.splitlines(keepends=True))
        candidates = []
        normalized = normalize_for_match(old)
        for index in range(len(lines) - width + 1):
            block = "".join(lines[index:index + width])
            if normalize_for_match(block) == normalized:
                candidates.append({"original_block": block})
        if candidates:
            return {"code": "FUZZY_MATCH_ONLY" if len(candidates) == 1 else "FUZZY_MATCH_NOT_UNIQUE",
                    "matches": len(candidates), "candidates": candidates[:3]}
    return {"code": "OLD_BLOCK_NOT_FOUND"}


def normalize_for_match(text: str) -> str:
    return unicodedata.normalize("NFKC", text.replace("\r\n", "\n").replace("\r", "\n"))


def _require_writable(path: Path) -> None:
    # Respect the file's read-only mode even when the process can replace it.
    if not path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
        raise PermissionError(errno.EACCES, "文件已设为只读，无法写入", str(path))

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
from typing import Protocol

from konden.assistant.message_extensions import ExtensionStore


class ArtifactNotFoundError(LookupError):
    pass


class ArtifactOffsetOutOfRangeError(ValueError):
    pass


_ARTIFACT_ID_PATTERN = re.compile(r"^art_[0-9a-f]{32}$")
ARTIFACT_BLOCK_CHARS = 8_192


def is_valid_artifact_id(value: object) -> bool:
    return type(value) is str and _ARTIFACT_ID_PATTERN.fullmatch(value) is not None


def _validate_read_request(artifact_id: str, offset: int, limit: int) -> None:
    if not is_valid_artifact_id(artifact_id):
        raise ValueError("artifact_id 格式无效")
    if type(offset) is not int or offset < 0:
        raise ValueError("artifact offset 必须是非负 int")
    if type(limit) is not int or limit < 1:
        raise ValueError("artifact limit 必须是正 int")


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    artifact_id: str
    size_chars: int


@dataclass(frozen=True, slots=True)
class ArtifactChunk:
    artifact_id: str
    content: str
    offset: int
    next_offset: int | None
    total_chars: int

    @property
    def truncated(self) -> bool:
        return self.next_offset is not None


class ArtifactStore(Protocol):
    def save(self, content: str) -> ArtifactRef:
        ...

    def read(
        self,
        artifact_id: str,
        offset: int,
        limit: int,
    ) -> ArtifactChunk:
        ...

    def find(self, artifact_id: str, query: str, offset: int) -> int:
        ...


class ArtifactGateway(Protocol):
    def extensions_for(self, session_id: str) -> ExtensionStore:
        ...

    def for_session(self, session_id: str) -> ArtifactStore:
        ...


class FileArtifactStore:
    def __init__(self, root: Path, *, create: bool = True) -> None:
        self._root = root.resolve()
        if not create:
            return
        self._root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._root / "contents.sqlite")) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY, size_chars INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS blocks (
                    artifact_id TEXT NOT NULL, block_index INTEGER NOT NULL,
                    content TEXT NOT NULL, PRIMARY KEY (artifact_id, block_index)
                ) WITHOUT ROWID;
            """)

    def save(self, content: str) -> ArtifactRef:
        if type(content) is not str:
            raise TypeError("artifact content 必须是 str")
        digest = sha256(content.encode("utf-8")).hexdigest()[:32]
        ref = ArtifactRef(f"art_{digest}", len(content))
        with closing(sqlite3.connect(self._root / "contents.sqlite")) as db, db:
            inserted = db.execute(
                "INSERT OR IGNORE INTO artifacts VALUES (?, ?)",
                (ref.artifact_id, ref.size_chars),
            )
            if inserted.rowcount:
                db.executemany(
                    "INSERT OR IGNORE INTO blocks VALUES (?, ?, ?)",
                    (
                        (ref.artifact_id, index // ARTIFACT_BLOCK_CHARS, content[index:index + ARTIFACT_BLOCK_CHARS])
                        for index in range(0, len(content), ARTIFACT_BLOCK_CHARS)
                    ),
                )
        return ref

    def read(self, artifact_id: str, offset: int, limit: int) -> ArtifactChunk:
        _validate_read_request(artifact_id, offset, limit)
        path, total = self._locate(artifact_id)
        if offset > total:
            raise ArtifactOffsetOutOfRangeError(f"offset={offset}, total_chars={total}")
        end = min(offset + limit, total)
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            rows = db.execute(
                "SELECT content FROM blocks WHERE artifact_id=? AND block_index>=? "
                "AND block_index<=? ORDER BY block_index",
                (artifact_id, offset // ARTIFACT_BLOCK_CHARS, (end - 1) // ARTIFACT_BLOCK_CHARS),
            )
            content = "".join(row[0] for row in rows)
        start = offset % ARTIFACT_BLOCK_CHARS
        content = content[start:start + end - offset]
        if len(content) != end - offset:
            raise ValueError("incomplete artifact blocks")
        return ArtifactChunk(
            artifact_id=artifact_id,
            content=content,
            offset=offset,
            next_offset=end if end < total else None,
            total_chars=total,
        )

    def _locate(self, artifact_id: str) -> tuple[Path, int]:
        if not is_valid_artifact_id(artifact_id):
            raise ValueError("artifact_id 格式无效")
        path = self._root / "contents.sqlite"
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            row = db.execute("SELECT size_chars FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
        if row is None:
            raise ArtifactNotFoundError(artifact_id)
        return path, row[0]

    def find(self, artifact_id: str, query: str, offset: int) -> int:
        _validate_read_request(artifact_id, offset, 1)
        path, total = self._locate(artifact_id)
        carry = ""
        position = offset
        expected_index = offset // ARTIFACT_BLOCK_CHARS
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            rows = db.execute(
                "SELECT block_index, content FROM blocks WHERE artifact_id=? AND block_index>=? ORDER BY block_index",
                (artifact_id, offset // ARTIFACT_BLOCK_CHARS),
            )
            for index, content in rows:
                if index != expected_index or len(content) != min(ARTIFACT_BLOCK_CHARS, total - index * ARTIFACT_BLOCK_CHARS):
                    raise ValueError("incomplete artifact blocks")
                expected_index += 1
                start = max(offset - index * ARTIFACT_BLOCK_CHARS, 0)
                part = content[start:]
                window = carry + part
                found = window.find(query)
                if found >= 0:
                    return position - len(carry) + found
                position += len(part)
                carry = window[-(len(query) - 1):] if len(query) > 1 else ""
        if position != total:
            raise ValueError("incomplete artifact blocks")
        return -1


class FileArtifactGateway:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def extensions_for(self, session_id: str) -> ExtensionStore:
        return ExtensionStore(self._session_root(session_id).parent)

    def for_session(self, session_id: str) -> FileArtifactStore:
        return FileArtifactStore(self._session_root(session_id))

    def existing_session(self, session_id: str) -> FileArtifactStore:
        return FileArtifactStore(self._session_root(session_id), create=False)

    def _session_root(self, session_id: str) -> Path:
        drawer = sha256(session_id.encode("utf-8")).hexdigest()
        return self._root / drawer / "artifacts"

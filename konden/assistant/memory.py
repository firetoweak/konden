"""One revisioned, token-bounded set of memories per Agent."""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
import re
import sqlite3

from pydantic import BaseModel, ConfigDict, Field
import tiktoken

LIMIT = 512
LABEL = re.compile(r"^\[(M[1-9]\d*\.[1-9]\d*)\] ")


@lru_cache(maxsize=1)
def _encoding():
    return tiktoken.get_encoding("o200k_base")


def token_count(content: str) -> int:
    return len(_encoding().encode_ordinary(content)) if content else 0


class Memory(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: int = Field(ge=0)
    content: str
    updated_by: str | None


class UpdateMemory(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: int = Field(ge=0, description="最新看到的记忆版本。")
    content: str = Field(description="全部保留的正文，每行一条，不带引用编号。空字符串清空。")


def _lines(content):
    return list(dict.fromkeys(LABEL.sub("", line.strip()).strip() for line in content.splitlines() if line.strip()))


def _render(current, lines):
    existing = {LABEL.sub("", line): line for line in current.content.splitlines()}
    return "\n".join(existing.get(text, f"[M{current.version + 1}.{i}] {text}")
                     for i, text in enumerate(lines, 1))


class MemoryStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS memory (
                version INTEGER PRIMARY KEY,
                content TEXT NOT NULL,
                updated_by TEXT NOT NULL,
                source TEXT NOT NULL,
                operation_id TEXT NOT NULL,
                based_on INTEGER NOT NULL,
                UNIQUE (source, operation_id)
            )""")

    def _current(self, db):
        row = db.execute("SELECT version, content, updated_by FROM memory ORDER BY version DESC LIMIT 1").fetchone()
        if row is None:
            return Memory(version=0, content="", updated_by=None)
        return Memory(version=row[0], content=row[1], updated_by=row[2])

    def read(self):
        with closing(sqlite3.connect(self.path)) as db:
            return self._current(db)

    def committed(self, author, operation_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT version, content FROM memory WHERE source=? AND operation_id=?",
                             (author, operation_id)).fetchone()
        return Memory(version=row[0], content=row[1], updated_by=author) if row else None

    def origin(self, ref):
        match = re.fullmatch(r"M([1-9]\d{0,17})\.[1-9]\d*", ref)
        if not match:
            return None
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT content, updated_by, operation_id FROM memory WHERE version=?",
                             (int(match[1]),)).fetchone()
        if row and any(line.startswith(f"[{ref}] ") for line in row[0].splitlines()):
            return row[1], row[2]
        return None

    def update(self, change: UpdateMemory, *, author: str, source: str, operation_id: str):
        lines = _lines(change.content)
        if lines:
            _encoding()  # Never wait for tokenizer initialization under the write lock.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT version, content, updated_by, based_on FROM memory WHERE source=? AND operation_id=?",
                (source, operation_id),
            ).fetchone()
            if previous is not None:
                if (_lines(previous[1]), previous[2], previous[3]) != (lines, author, change.version):
                    raise ValueError("同一次记忆修改的内容、版本或修改者不一致。")
                saved = Memory(version=previous[0], content=previous[1], updated_by=previous[2])
            else:
                current = self._current(db)
                if current.version != change.version:
                    return {"ok": False, "code": "PERSONAL_MEMORY_CHANGED", "data": current.model_dump(),
                            "error": "记忆已变化，请核对最新内容再修改。"}
                content = _render(current, lines)
                size = token_count(content)
                if size > LIMIT:
                    return {"ok": False, "code": "PERSONAL_MEMORY_TOO_LONG",
                            "error": f"含引用共 {size} tokens，超出 {LIMIT} 上限 {size - LIMIT} tokens。未保存，请精简。",
                            "data": {"tokens": size, "over": size - LIMIT}}
                saved = Memory(version=current.version + 1, content=content, updated_by=author)
                db.execute("INSERT INTO memory VALUES (?, ?, ?, ?, ?, ?)",
                           (saved.version, saved.content, author, source, operation_id, change.version))
        return {"ok": True, "code": "PERSONAL_MEMORY_UPDATED", "data": saved.model_dump()}

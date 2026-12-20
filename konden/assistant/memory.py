"""Markdown documents shared by the Agent or owned by a single session."""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
import re
import sqlite3
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field
import tiktoken

LIMIT = 3000
LABEL = re.compile(r"^\[(M[1-9]\d*\.[1-9]\d*)\] ")


@lru_cache(maxsize=1)
def _encoding():
    return tiktoken.get_encoding("o200k_base")


def token_count(content: str) -> int:
    return len(_encoding().encode_ordinary(content)) if content else 0


Document = Literal["SOUL", "USER", "MEMORY", "ROLE", "AGENDA"]
DOCUMENTS = get_args(Document)
PRIVATE = ("ROLE", "AGENDA")


class ReadMemory(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    document: Document = Field(default="MEMORY", description="SOUL 自我、USER 用户、MEMORY 经验、ROLE 本会话职责、AGENDA 本会话议程。")


class Memory(ReadMemory):
    version: int = Field(ge=0)
    content: str
    updated_by: str | None
    ref: str | None = None


class UpdateMemory(ReadMemory):
    version: int = Field(ge=0, description="与最新正文一起看到的版本。未看到正文时先用 read_personal_memory 读取，不要猜版本。")
    content: str = Field(description="替换整篇 Markdown。追加时保留仍有效的原文，明确要清空时才传空字符串。")


def _owner(name, session):
    if name in PRIVATE:
        if not session:
            raise ValueError("缺少文档所属会话")
        return session
    return ""


def _memory(name, row):
    if row is None:
        return Memory(document=name, version=0, content="", updated_by=None)
    version, content, author = row
    return Memory(document=name, version=version, content=content, updated_by=author,
                  ref=None if author is None else f"D{version}")


class MemoryStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            schema = db.execute("PRAGMA user_version").fetchone()[0]
            if schema not in (0, 1):
                raise ValueError(f"unsupported document schema: {schema}")
            if schema == 0:
                db.execute("""CREATE TABLE documents (
                    version INTEGER PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
                    content TEXT NOT NULL, updated_by TEXT, source TEXT, operation_id TEXT,
                    based_on INTEGER NOT NULL, UNIQUE (source, operation_id)
                )""")
                db.execute("CREATE INDEX by_document ON documents(owner, name, version)")
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory'").fetchone():
                    db.execute("ALTER TABLE memory RENAME TO legacy_memory")
                    for version, body, *metadata in db.execute("SELECT * FROM legacy_memory ORDER BY version"):
                        body = "\n".join(LABEL.sub("", line) for line in body.splitlines())
                        db.execute("INSERT INTO documents VALUES (?, '', 'MEMORY', ?, ?, ?, ?, ?)",
                                   (version, body, *metadata))
                db.execute("PRAGMA user_version=1")

    def import_records(self, session, directory):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for name in PRIVATE:
                if self._current(db, name, session).version:
                    continue
                path = directory / "proactive" / f"{name.lower()}.md"
                if path.is_file():
                    content = path.read_bytes().decode("utf-8")
                    db.execute("INSERT INTO documents(owner,name,content,based_on) VALUES (?,?,?,0)",
                               (session, name, content))

    def _current(self, db, name, session):
        row = db.execute("""SELECT version, content, updated_by FROM documents
                            WHERE owner=? AND name=? ORDER BY version DESC LIMIT 1""",
                         (_owner(name, session), name)).fetchone()
        return _memory(name, row)

    def read(self, name="MEMORY", session=None):
        with closing(sqlite3.connect(self.path)) as db:
            return self._current(db, name, session)

    def snapshot(self, session):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            return [self._current(db, name, session) for name in DOCUMENTS]

    def committed(self, author, operation_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT name,version,content,updated_by FROM documents WHERE source=? AND operation_id=?",
                             (author, operation_id)).fetchone()
        return _memory(row[0], row[1:]) if row else None

    def origin(self, ref):
        with closing(sqlite3.connect(self.path)) as db:
            if match := re.fullmatch(r"D([1-9]\d{0,17})", ref):
                return db.execute("SELECT updated_by,operation_id FROM documents WHERE version=? AND updated_by IS NOT NULL",
                                  (int(match[1]),)).fetchone()
            match = re.fullmatch(r"M([1-9]\d{0,17})\.[1-9]\d*", ref)
            if match and db.execute("SELECT 1 FROM sqlite_master WHERE name='legacy_memory'").fetchone():
                row = db.execute("SELECT content,updated_by,operation_id FROM legacy_memory WHERE version=?",
                                 (int(match[1]),)).fetchone()
                if row and any(line.startswith(f"[{ref}] ") for line in row[0].splitlines()):
                    return row[1], row[2]
        return None

    def update(self, change: UpdateMemory, *, author: str, source: str, operation_id: str):
        name = change.document
        if name in ("SOUL", "USER") and author not in ("main", "self"):
            return {"ok": False, "code": "READ_ONLY", "error": "SOUL 和 USER 对你只读。需要更正时用 send 告知 main。"}
        size = token_count(change.content)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT version, name, content, updated_by, based_on FROM documents WHERE source=? AND operation_id=?",
                (source, operation_id),
            ).fetchone()
            if previous:
                if previous[1:] != (name, change.content, author, change.version):
                    raise ValueError("同一次记忆修改的文档、内容、版本或修改者不一致。")
                saved = _memory(name, (previous[0], change.content, author))
            else:
                current = self._current(db, name, author)
                if current.version != change.version:
                    return {"ok": False, "code": "PERSONAL_MEMORY_CHANGED", "data": current.model_dump(),
                            "error": "文档已变化，请核对最新内容再修改。"}
                if size > LIMIT:
                    return {"ok": False, "code": "PERSONAL_MEMORY_TOO_LONG",
                            "error": f"共 {size} tokens，超出 {LIMIT} 上限 {size - LIMIT} tokens。未保存，请精简。",
                            "data": {"tokens": size, "over": size - LIMIT}}
                version = db.execute("INSERT INTO documents VALUES (NULL,?,?,?,?,?,?,?)",
                                     (_owner(name, author), name, change.content, author, source,
                                      operation_id, change.version)).lastrowid
                saved = _memory(name, (version, change.content, author))
        return {"ok": True, "code": "PERSONAL_MEMORY_UPDATED", "data": saved.model_dump()}

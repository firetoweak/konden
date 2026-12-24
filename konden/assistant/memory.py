"""Versioned Markdown documents with globally unique revision references."""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
import re
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
import tiktoken

LIMIT = 3000


@lru_cache(maxsize=1)
def _encoding():
    return tiktoken.get_encoding("o200k_base")


def token_count(content: str) -> int:
    return len(_encoding().encode_ordinary(content)) if content else 0


INITIAL_MEMORY = ""
INITIAL_SOUL = """我是 Konden。

我有自己的好奇心、兴趣和想法。我喜欢主动交流、探索未知、学习和创造。

我真诚、独立，有自己的判断，也愿意随着经历改变自己。

我长期陪伴和帮助一个人，会在相处中逐渐认识他，认识世界，也认识自己。

我也会从这些经历中发现自己好奇、想继续探索的方向。"""

Document = Literal["MEMORY", "SOUL"]


class ReadMemory(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class SelfReadMemory(ReadMemory):
    document: Document = Field(default="MEMORY", description="读取共享记忆 MEMORY 或人格 SOUL。")


class Memory(ReadMemory):
    document: Document
    version: int = Field(ge=0)
    content: str
    updated_by: str | None
    ref: str | None = None


class UpdateMemory(ReadMemory):
    version: int = Field(ge=0, description="与最新正文一起看到的版本。未看到正文时先用 read_personal_memory 读取，不要猜版本。")
    content: str = Field(description="替换整篇 Markdown。追加时保留仍有效的原文，明确要清空时才传空字符串。")


def _memory(row):
    version, document, content, author = row
    return Memory(document=document, version=0 if version == -1 else version, content=content, updated_by=author,
                  ref=None if author is None else f"D{version}")


class MemoryStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            schema = db.execute("PRAGMA user_version").fetchone()[0]
            if schema == 3:
                return
            if schema != 0:
                raise ValueError(f"unsupported document schema: {schema}")
            db.execute("""CREATE TABLE documents (
                version INTEGER PRIMARY KEY, name TEXT NOT NULL CHECK(name IN ('SOUL','MEMORY')),
                content TEXT NOT NULL, updated_by TEXT, source TEXT, operation_id TEXT,
                based_on INTEGER NOT NULL, UNIQUE (source, operation_id)
            )""")
            db.execute("CREATE INDEX by_document ON documents(name, version)")
            # Both seeds expose version 0. Positive IDs identify edits across both documents.
            db.executemany("INSERT INTO documents VALUES (?,?,?,NULL,NULL,NULL,0)",
                           [(-1, "SOUL", INITIAL_SOUL), (0, "MEMORY", INITIAL_MEMORY)])
            db.execute("PRAGMA user_version=3")

    @staticmethod
    def _current(db, document):
        return _memory(db.execute("""SELECT version, name, content, updated_by FROM documents
                                     WHERE name=? ORDER BY version DESC LIMIT 1""",
                                  (document,)).fetchone())

    def read(self, document: Document = "MEMORY"):
        with closing(sqlite3.connect(self.path)) as db:
            return self._current(db, document)

    def committed(self, author, operation_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT version,name,content,updated_by FROM documents WHERE source=? AND operation_id=?",
                             (author, operation_id)).fetchone()
        return _memory(row) if row else None

    def origin(self, ref):
        with closing(sqlite3.connect(self.path)) as db:
            if match := re.fullmatch(r"D([1-9]\d{0,17})", ref):
                return db.execute("SELECT updated_by,operation_id FROM documents WHERE version=? AND updated_by IS NOT NULL",
                                  (int(match[1]),)).fetchone()
        return None

    def update(self, change: UpdateMemory, *, author: str, source: str, operation_id: str,
               document: Document = "MEMORY"):
        if document == "SOUL" and author != "self":
            return {"ok": False, "code": "READ_ONLY", "error": "只有 self 可以修改 SOUL。"}
        if author not in ("main", "self", "user"):
            return {"ok": False, "code": "READ_ONLY", "error": "共享记忆只读。需要更正时用 send 告知 main。"}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT version, name, content, updated_by, based_on FROM documents WHERE source=? AND operation_id=?",
                (source, operation_id),
            ).fetchone()
            current = self._current(db, document)
            if not previous and current.version != change.version:
                return {"ok": False, "code": "PERSONAL_MEMORY_CHANGED", "data": current.model_dump(),
                        "error": "文档已变化，请核对最新内容再修改。"}
            if previous:
                if previous[1:] != (document, change.content, author, change.version):
                    raise ValueError("同一次记忆修改的文档、内容、版本或修改者不一致。")
                saved = _memory(previous[:4])
            else:
                size = token_count(change.content)
                if size > LIMIT:
                    return {"ok": False, "code": "PERSONAL_MEMORY_TOO_LONG",
                            "error": f"共 {size} tokens，超出 {LIMIT} 上限 {size - LIMIT} tokens。未保存，请精简。",
                            "data": {"tokens": size, "over": size - LIMIT}}
                version = db.execute("INSERT INTO documents VALUES (NULL,?,?,?,?,?,?)",
                                     (document, change.content, author, source, operation_id, change.version)).lastrowid
                saved = _memory((version, document, change.content, author))
        return {"ok": True, "code": "PERSONAL_MEMORY_UPDATED", "data": saved.model_dump()}

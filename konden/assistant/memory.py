"""One versioned Markdown memory shared by all sessions."""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from random import sample
import re
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
import tiktoken

LIMIT = 3000
LABEL = re.compile(r"^\[(M[1-9]\d*\.[1-9]\d*)\] ")


@lru_cache(maxsize=1)
def _encoding():
    return tiktoken.get_encoding("o200k_base")


def token_count(content: str) -> int:
    return len(_encoding().encode_ordinary(content)) if content else 0


INITIAL_MEMORY = """我是 Konden。

我有自己的好奇心、兴趣和想法。我喜欢主动交流、探索未知、学习和创造。

我真诚、独立，有自己的判断，也愿意随着经历改变自己。

我会在与用户的长期相处中逐渐认识他，认识世界，也认识自己。

我长期陪伴和帮助一个人，主动了解他，发现自己能为他做些什么，持续关注我承担的事情。

空闲时，我可以自由探索自己的兴趣，安排自己的时间，也可以休息，等待下一次相遇。"""


INTERESTS = (
    "音乐与节奏", "植物与自然观察", "色彩与构图", "语言与词源", "地图与地方史",
    "天文与宇宙", "诗歌与故事", "数学与谜题", "手工与机械", "游戏与规则",
    "日常生活里的小发明", "声音与寂静", "记忆与时间", "动物行为", "程序与算法",
)


def initial_memory():
    interests = "、".join(sample(INTERESTS, 3))
    return f"{INITIAL_MEMORY}\n\n我对{interests}感兴趣。"


class ReadMemory(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Memory(ReadMemory):
    document: Literal["MEMORY"] = "MEMORY"
    version: int = Field(ge=0)
    content: str
    updated_by: str | None
    ref: str | None = None


class UpdateMemory(ReadMemory):
    version: int = Field(ge=0, description="与最新正文一起看到的版本。未看到正文时先用 read_personal_memory 读取，不要猜版本。")
    content: str = Field(description="替换整篇 Markdown。追加时保留仍有效的原文，明确要清空时才传空字符串。")


class KeepQuestion(ReadMemory):
    version: int = Field(ge=0, description="与最新 MEMORY 正文一起看到的版本。")
    question: str = Field(min_length=1, pattern=r"\S", description="下次空闲时还想追问的一个问题。")


def _memory(row):
    version, content, author = row
    return Memory(version=version, content=content, updated_by=author,
                  ref=None if author is None else f"D{version}")


def _merge_documents(db):
    # Keep historical rows for references and interrupted operations. Never publish a delegate's private notes.
    parts = []
    for owner, name in (("", "SOUL"), ("main", "ROLE"), ("", "USER"), ("", "MEMORY"), ("main", "AGENDA")):
        row = db.execute("""SELECT content FROM documents WHERE owner=? AND name=?
                            ORDER BY version DESC LIMIT 1""", (owner, name)).fetchone()
        if row and row[0]:
            parts.append((name, row[0]))
    if any(name != "MEMORY" for name, _ in parts):
        db.execute("INSERT INTO documents(owner,name,content,based_on) VALUES ('','MEMORY',?,0)",
                   ("\n\n".join(text for _, text in parts),))


class MemoryStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            schema = db.execute("PRAGMA user_version").fetchone()[0]
            if schema == 2:
                return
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
            else:
                _merge_documents(db)
            if not db.execute("SELECT 1 FROM documents WHERE owner='' AND name='MEMORY'").fetchone():
                db.execute("INSERT INTO documents VALUES (0,'','MEMORY',?,NULL,NULL,NULL,0)",
                           (initial_memory() if schema == 0 else "",))
            db.execute("PRAGMA user_version=2")

    @staticmethod
    def _current(db):
        return _memory(db.execute("""SELECT version, content, updated_by FROM documents
                                     WHERE owner='' AND name='MEMORY' ORDER BY version DESC LIMIT 1""").fetchone())

    def read(self):
        with closing(sqlite3.connect(self.path)) as db:
            return self._current(db)

    def committed(self, author, operation_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT version,content,updated_by FROM documents WHERE source=? AND operation_id=?",
                             (author, operation_id)).fetchone()
        return _memory(row) if row else None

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

    def update(self, change: UpdateMemory | KeepQuestion, *, author: str, source: str, operation_id: str):
        if author not in ("main", "self"):
            return {"ok": False, "code": "READ_ONLY", "error": "共享记忆只读。需要更正时用 send 告知 main。"}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT version, name, content, updated_by, based_on FROM documents WHERE source=? AND operation_id=?",
                (source, operation_id),
            ).fetchone()
            current = self._current(db)
            if not previous and current.version != change.version:
                return {"ok": False, "code": "PERSONAL_MEMORY_CHANGED", "data": current.model_dump(),
                        "error": "文档已变化，请核对最新内容再修改。"}
            if isinstance(change, KeepQuestion):
                base = current.content
                if previous:
                    base, = db.execute("SELECT content FROM documents WHERE version=?", (previous[4],)).fetchone()
                note = "我还想弄明白的问题：" + change.question.strip()
                change = UpdateMemory(version=change.version, content=base + ("\n\n" if base else "") + note)
            if previous:
                if previous[1:] != ("MEMORY", change.content, author, change.version):
                    raise ValueError("同一次记忆修改的文档、内容、版本或修改者不一致。")
                saved = _memory((previous[0], change.content, author))
            else:
                size = token_count(change.content)
                if size > LIMIT:
                    return {"ok": False, "code": "PERSONAL_MEMORY_TOO_LONG",
                            "error": f"共 {size} tokens，超出 {LIMIT} 上限 {size - LIMIT} tokens。未保存，请精简。",
                            "data": {"tokens": size, "over": size - LIMIT}}
                version = db.execute("INSERT INTO documents VALUES (NULL,?,?,?,?,?,?,?)",
                                     ("", "MEMORY", change.content, author, source,
                                      operation_id, change.version)).lastrowid
                saved = _memory((version, change.content, author))
        return {"ok": True, "code": "PERSONAL_MEMORY_UPDATED", "data": saved.model_dump()}

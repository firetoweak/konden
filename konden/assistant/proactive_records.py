"""Bot-owned working files; observations only advertise where to read them."""
from __future__ import annotations

import asyncio
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from konden.file_lock import exclusive
from konden.runtime import DomainFactCommitted
from konden.runtime.json_values import thaw_value

RECORDS_FACT = "bot.proactive_records"
REVIEW_NAME = "每日工作回顾"
REVIEW_INTENT = (
    "读取个人目录 proactive/role.md 和 proactive/agenda.md，结合最近交流回顾职责与待办。"
    "根据价值和依赖关系推进职责内可做的工作，检查跟进安排是否仍需要；"
    "完成或过期的事项整理掉，并取消对应的提醒或订阅。"
    "用户明确的长期要求使用记忆工具，知识结论放在 proactive/notes；不重复保存。"
    "只在有新进展、重要发现或需要用户决定时通知。"
)
RecordName = Literal["role", "agenda"]


class RecordUpdate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    record: RecordName
    version: str = Field(min_length=1)
    content: str


class ProactiveRecords:
    def __init__(self, directory: Path):
        self.root = directory / "proactive"

    def initialize(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "notes").mkdir(exist_ok=True)
        for name in ("role", "agenda"):
            path = self.root / f"{name}.md"
            try:
                with path.open("x", encoding="utf-8"):
                    pass
            except FileExistsError:
                if not path.is_file():
                    raise

    def read(self, name: RecordName) -> dict:
        path = self.root / f"{name}.md"
        raw = path.read_bytes()
        return {"path": str(path), "version": sha256(raw).hexdigest(), "content": raw.decode("utf-8")}

    def all(self) -> dict:
        return {"role": self.read("role"), "agenda": self.read("agenda"),
                "notes_directory": str(self.root / "notes")}

    def update(self, change: RecordUpdate) -> dict:
        path = self.root / f"{change.record}.md"
        with exclusive(self.root / ".edit.lock"):
            current = self.read(change.record)
            if current["content"] == change.content:
                return {"ok": True, "code": "RECORD_SAVED", "data": current}
            if current["version"] != change.version:
                return {"ok": False, "code": "RECORD_CHANGED", "data": current,
                        "error": "正文已有更新。请读取最新内容，再整理需要保存的修改。"}
            temporary = path.with_suffix(".tmp")
            temporary.write_text(change.content, encoding="utf-8", newline="")
            temporary.replace(path)
            return {"ok": True, "code": "RECORD_SAVED", "data": self.read(change.record)}

    def observation(self) -> dict:
        records = self.all()
        return {"role": {k: v for k, v in records["role"].items() if k != "content"},
                "agenda": {k: v for k, v in records["agenda"].items() if k != "content"},
                "notes_directory": records["notes_directory"]}

    async def observe(self, runtime, session_id) -> None:
        current = await asyncio.to_thread(self.observation)
        previous = latest_observation(await runtime.snapshot(session_id))
        if current != previous:
            await runtime.receive_domain_fact(
                session_id, RECORDS_FACT, current, source=RECORDS_FACT,
                delivery_id=uuid4().hex, requests_decision=False,
            )


def latest_observation(events):
    return next((thaw_value(event.payload.data) for event in reversed(events)
                 if isinstance(event.payload, DomainFactCommitted)
                 and event.payload.fact_type == RECORDS_FACT), None)


def records_message(data):
    return {"role": "user", "content": json.dumps({
        "fact": RECORDS_FACT,
        "data": {"role": data["role"]["path"], "agenda": data["agenda"]["path"],
                 "notes_directory": data["notes_directory"],
                 "notice": "职责与议程记录已可用或有更新。主线与子任务共用这些文件。"
                 "主线先用 read_proactive_records 读取最新正文。子任务需要查阅或更新时用 load_toolset 加载 builtin:proactive。"
                 "不要用旧交接摘要覆盖当前记录。notes 使用文件工具按需读取。"
                 "议程文字不会自动安排唤醒；实际安排用例行任务、提醒或事件订阅工具查看和维护。"},
    }, ensure_ascii=False)}

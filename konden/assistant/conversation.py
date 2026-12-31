"""Bounded Web reads of the attention projection. Cursors are committed row sequences."""
from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from itertools import takewhile
import json
from pathlib import Path
import re
from typing import Literal

from konden.assistant.inputs import InputConflict
from konden.config import write_json

PAGE = 48
RECENT_TOPICS = 5
TOPIC_PAGE = 20
MAX_TOPIC_TITLE_LENGTH = 80
MAX_PINNED_TOPICS = 20
QUOTE = re.compile(r"^> \[(?:我|Konden)\]\(#message-\d+\)\n(?:> [^\n]*\n)+\n")


class TopicTitleStore:
    """Single owner of user-assigned topic titles under KondenHome.state_root."""

    def __init__(self, path: Path):
        self._path = path
        self._titles = self._load()
        self.version = 0

    def _load(self) -> dict[str, str]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw.items()):
            raise ValueError("topic_titles.json 格式无效。")
        return dict(raw)

    def get(self, topic_id: str) -> str | None:
        return self._titles.get(topic_id)

    def set(self, topic_id: str, title: str) -> str | None:
        updated = dict(self._titles)
        if title:
            updated[topic_id] = title
        else:
            updated.pop(topic_id, None)
        if updated != self._titles:
            write_json(self._path, updated)
            self._titles = updated
            self.version += 1
        return title or None


class TopicPinStore:
    """Single owner of user-pinned topic order under KondenHome.state_root."""

    def __init__(self, path: Path):
        self._path = path
        self._pins = self._load()
        self.version = 0

    def _load(self) -> list[str]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        if (not isinstance(raw, dict) or set(raw) != {"pinned"}
                or not isinstance(raw["pinned"], list)
                or not all(isinstance(k, str) for k in raw["pinned"])):
            raise ValueError("topic_pins.json 格式无效。")
        return list(dict.fromkeys(raw["pinned"]))

    def ids(self) -> tuple[str, ...]:
        return tuple(self._pins)

    def has(self, topic_id: str) -> bool:
        return topic_id in self._pins

    def set(self, topic_id: str, pinned: bool, *, valid: set[str] | None = None) -> bool:
        current = [tid for tid in self._pins if valid is None or tid in valid]
        if pinned:
            if topic_id not in current and len(current) >= MAX_PINNED_TOPICS:
                raise InputConflict(f"最多置顶 {MAX_PINNED_TOPICS} 个话题。")
            updated = [topic_id, *(tid for tid in current if tid != topic_id)]
        else:
            updated = [tid for tid in current if tid != topic_id]
        if updated != self._pins:
            write_json(self._path, {"pinned": updated})
            self._pins = updated
            self.version += 1
        return pinned


@dataclass(frozen=True)
class Page:
    topic: str | None = None
    before: int | None = None
    newer: int | None = None
    around: int | None = None
    target: str | None = None
    index: Literal["history", "speech", "topics"] | None = None
    query: str = ""
    author: Literal["user", "agent", ""] = ""
    files: bool = False
    since: int = 0
    start_at: float | None = None
    end_at: float | None = None
    through: int | None = None
    offset: int = 0


def _body(row):
    return QUOTE.sub("", row["text"]) if row.get("user") else row["text"]


def _preview(row):
    result = {k: row[k] for k in ("sequence", "at")}
    result["text"] = (_body(row) or next((a["name"] for a in row["attachments"]), ""))[:160]
    if card := row.get("question"):
        result["question"] = {"owner": card["owner"], "id": card["id"], "answer": bool(card.get("answer"))}
    return result


def _summary(h, key):
    m = h.messages[key]
    return {**_preview(m), "id": key, "user": m["user"], "topic": m["topic"],
            "files": [a["name"] for a in m["attachments"]]}


def _topic(h, root, titles: TopicTitleStore | None = None, pins: TopicPinStore | None = None):
    m = h.messages[root]
    latest = h.rows[h.by_topic[root][-1]]
    item = {"id": root, "user": m["user"], "tail": h.topic_tails[root],
            "latest": _preview(latest),
            "prompt": _preview(h.messages[h.last_user[root]]) if root in h.last_user else None,
            "reply": _summary(h, h.last_reply[root]) if root in h.last_reply else None}
    if titles and (title := titles.get(root)):
        item["title"] = title
    if pins and pins.has(root):
        item["pinned"] = True
    return item


def read_directory(h, titles: TopicTitleStore | None = None, pins: TopicPinStore | None = None):
    pinned_ids = [k for k in (pins.ids() if pins else ()) if k in h.by_topic]
    pinned_set = set(pinned_ids)
    unpinned = [k for k in reversed(h.by_topic) if k not in pinned_set]
    return deepcopy({
        "topics": [_topic(h, k, titles, pins) for k in (*pinned_ids, *unpinned[:RECENT_TOPICS])],
        "moreTopics": len(unpinned) > RECENT_TOPICS,
    })


def _sequences(h, topic):
    if not topic:
        return []
    if topic not in h.by_topic:
        raise InputConflict("找不到这个对话位置。")
    rows = h.by_topic[topic]
    key = h.messages[topic]["parent"]
    if not key:
        return rows
    prefix = []
    while key:
        entry = h.messages[key]
        prefix.append(entry["sequence"])
        key = entry["parent"]
    return prefix[::-1] + rows


def _speech(h, q):
    turns = []
    remaining = 500
    for sequence in reversed(_sequences(h, q.topic)):
        m = h.rows[sequence]
        text = _body(m)[-remaining:]
        if text:
            turns.append({"speaker": "user" if m["user"] else "bot", "text": text})
            remaining -= len(text)
            if not remaining:
                break
    return {"turns": turns[::-1]}


def _topics_page(h, q, titles: TopicTitleStore | None = None, pins: TopicPinStore | None = None):
    pinned_set = set(pins.ids()) if pins else set()
    entries = []
    skip = q.offset
    for key in reversed(h.by_topic):
        if key in pinned_set:
            continue
        if skip:
            skip -= 1
            continue
        if len(entries) == TOPIC_PAGE:
            return {"entries": entries, "more": True}
        entries.append(_topic(h, key, titles, pins))
    return {"entries": entries, "more": False}


def _index(h, q, titles: TopicTitleStore | None = None, pins: TopicPinStore | None = None):
    if q.index == "speech":
        return _speech(h, q)
    if q.index == "topics":
        return deepcopy(_topics_page(h, q, titles, pins))
    keys = h.messages
    term = q.query.strip().casefold()
    entries = []
    skip = q.offset
    for key in reversed(keys):
        m = h.messages[key]
        if m["sequence"] <= q.since:
            break
        if q.through is not None and m["sequence"] > q.through:
            continue
        if q.author and m["user"] != (q.author == "user"):
            continue
        if q.files and not m["attachments"]:
            continue
        if q.start_at is not None or q.end_at is not None:
            at = datetime.fromisoformat(m["at"]).timestamp()
            if (q.start_at is not None and at < q.start_at) or (q.end_at is not None and at >= q.end_at):
                continue
        body = _body(m)
        pos = body.casefold().find(term)
        if pos < 0 and not any(term in a["name"].casefold() for a in m["attachments"]):
            continue
        if skip:
            skip -= 1
            continue
        if len(entries) == PAGE:
            return {"entries": entries, "more": True}
        entry = _summary(h, key)
        if pos > 36:
            entry["text"] = "…" + body[pos-36:pos+124]
        entries.append(entry)
    return {"entries": entries, "more": False}


def _window(h, q, titles: TopicTitleStore | None = None, pins: TopicPinStore | None = None):
    target = q.target
    if q.around is not None:
        if q.around not in h.rows:
            raise InputConflict("找不到这条消息。")
        target = h.rows[q.around]["id"]
    if target and target not in h.messages:
        raise InputConflict("找不到这个对话位置。")
    topic = h.messages[target]["topic"] if target else q.topic or (h.head and h.messages[h.head]["topic"])
    rows = _sequences(h, topic)
    end = len(rows)
    if q.before is not None:
        end = bisect_left(rows, q.before)
    elif q.newer is not None:
        end = min(len(rows), bisect_right(rows, q.newer) + PAGE)
    elif q.around is not None or q.target:
        center = q.around or h.messages[q.target]["sequence"]
        end = min(len(rows), max(PAGE, bisect_left(rows, center) + PAGE//2))
    start = bisect_right(rows, q.newer) if q.newer is not None else max(0, end-PAGE)
    return rows[start:end], {"topic": topic, "start": start, "newer": end < len(rows),
                             "info": _topic(h, topic, titles, pins) if topic else None}


def _messages(h, sequences):
    result = {}
    for seq in sequences:
        m = h.rows[seq]
        key = m["id"]
        result[key] = dict(m)
        if m["parent"] and not m["user"]:
            result[key]["parentText"] = _body(h.messages[m["parent"]])[:160]
    return result


def read_page(h, q, previous=None, *, titles: TopicTitleStore | None = None, pins: TopicPinStore | None = None):
    if q.index:
        return _index(h, q, titles, pins)
    if previous is None:
        sequences, window = _window(h, q, titles, pins)
        view = {"window": window}
    else:
        sequence = previous
        changed = set(takewhile(lambda s: s > sequence, reversed(h.rows)))
        changed.update(s for s, edit in h.edits.items() if edit > sequence)
        sequences = sorted(changed)
        if len(sequences) > PAGE:
            return read_page(h, q, titles=titles, pins=pins)
        view = {"delta": True, "since": sequence}
    messages = _messages(h, sequences)
    if previous is None and any(v is not None for v in (q.before, q.newer, q.around, q.target)):
        return deepcopy({**view, "messages": messages})
    directory = read_directory(h, titles, pins)
    return deepcopy({**view, **directory, "messages": messages, "sequence": next(reversed(h.rows), 0),
                     "latestUserTopic": h.latest_user_topic,
                     "head": h.head, "active": h.head and h.messages[h.head]["topic"], "note": h.note})

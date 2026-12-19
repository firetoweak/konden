"""Bounded Web reads of the attention projection. Cursors are committed row sequences."""
from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import dataclass
from itertools import chain, islice, takewhile
import re
from typing import Literal

from konden.assistant.inputs import InputConflict

PAGE = 48
QUOTE = re.compile(r"^> \[(?:我|Konden)\]\(#message-\d+\)\n(?:> [^\n]*\n)+\n")


@dataclass(frozen=True)
class Page:
    topic: str | None = None
    path: str | None = None
    before: int | None = None
    newer: int | None = None
    around: int | None = None
    target: str | None = None
    index: Literal["history", "marks", "topics", "speech"] | None = None
    query: str = ""
    author: Literal["user", "agent", ""] = ""
    oldest: bool = False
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
    parent = h.messages.get(m["parent"])
    return {**_preview(m), "id": key, "user": m["user"], "topic": m["topic"],
            "bookmarkTitle": m.get("bookmarkTitle"), "saved": key in h.marks,
            "parentText": _body(parent)[:160] if parent else "", "updateCount": len(m["updates"])}


def _topic(h, root):
    m = h.messages[root]
    anchor = h.messages.get(m.get("topicAnchor"))
    _, latest = h.rows[h.by_topic[root][-1]]
    return {"id": root, "title": (anchor and anchor.get("bookmarkTitle")) or _preview(m)["text"],
            "user": m["user"], "tail": h.topic_tails[root], "latest": _preview(latest),
            "source": _summary(h, h.last_reply.get(root, root))}


def _directory(h, offset=0):
    roots = islice(reversed(h.by_topic), offset, offset + PAGE)
    return {"topics": [_topic(h, k) for k in roots], "topicCount": len(h.by_topic)}


def _path(h, key):
    if key not in h.messages:
        raise InputConflict("找不到这个对话位置。")
    path = set()
    while key:
        path.add(key)
        key = h.messages[key]["parent"]
    return path


def _speech(h, q):
    # A bookmark may be many pages away from the current composer.
    path = _path(h, q.path) if q.path else None
    topic = h.messages[q.path]["topic"] if path else q.topic
    turns = []
    remaining = 500
    for sequence in reversed(h.by_topic.get(topic, [])):
        m, reply = h.rows[sequence]
        if path and (m["id"] not in path or sequence > h.messages[q.path]["sequence"]):
            continue
        text = _body(reply)[-remaining:]
        if text:
            turns.append({"speaker": "user" if m["user"] and m is reply else "bot", "text": text})
            remaining -= len(text)
            if not remaining:
                break
    return {"turns": turns[::-1]}


def _index(h, q):
    if q.index == "speech":
        return _speech(h, q)
    if q.index == "topics":
        return _directory(h, q.offset)
    bookmarks = q.index == "marks"
    replies = {}
    if bookmarks:
        for m in h.messages.values():
            if not m["user"] and m["parent"] in h.marks:
                replies.setdefault(m["parent"], []).append(m)
    keys = h.marks if bookmarks else h.messages
    term = q.query.strip().casefold()
    entries = []
    skip = q.offset
    for key in keys if q.oldest else reversed(keys):
        m = h.messages[key]
        if q.author and m["user"] != (q.author == "user"):
            continue
        related = replies.get(key, [])
        parent = h.messages.get(m["parent"]) if bookmarks and not m["user"] else None
        if term and term not in m.get("bookmarkTitle", "").casefold() and not any(
            term in _body(row).casefold() for row in chain([m], m["updates"], related, [parent] if parent else [])
        ):
            continue
        if skip:
            skip -= 1
            continue
        if len(entries) == PAGE:
            return {"entries": entries, "more": True}
        updates = m["updates"]
        if term:
            matches = [r for r in updates if term in _body(r).casefold()]
            updates = matches or updates
        entries.append({**_summary(h, key), "replies": [_preview(r) for r in related[:3]],
                        "updates": [_preview(r) for r in updates[-3:]]})
    return {"entries": entries, "more": False}


def _window(h, q):
    target = q.path or q.target
    if q.around is not None:
        if q.around not in h.rows:
            raise InputConflict("找不到这条消息。")
        target = h.rows[q.around][0]["id"]
    if target and target not in h.messages:
        raise InputConflict("找不到这个对话位置。")
    topic = h.messages[target]["topic"] if target else q.topic or (h.head and h.messages[h.head]["topic"])
    if topic and topic not in h.by_topic:
        raise InputConflict("找不到这个话题。")
    rows = h.by_topic.get(topic, [])
    if q.path:
        path = _path(h, q.path)
        rows = [s for s in rows if h.rows[s][0]["id"] in path]
    end = len(rows)
    if q.before is not None:
        end = bisect_left(rows, q.before)
    elif q.newer is not None:
        end = min(len(rows), bisect_right(rows, q.newer) + PAGE)
    elif q.around is not None or q.target:
        center = q.around or h.messages[q.target]["sequence"]
        end = min(len(rows), max(PAGE, bisect_left(rows, center) + PAGE//2))
    start = bisect_right(rows, q.newer) if q.newer is not None else max(0, end-PAGE)
    return rows[start:end], {"topic": topic, "path": q.path, "start": start, "newer": end < len(rows),
                             "info": _topic(h, topic) if topic else None}


def _messages(h, sequences):
    result = {}
    for seq in sequences:
        m, row = h.rows[seq]
        key = m["id"]
        if key not in result:
            result[key] = {**m, "updates": [], "sourceOnly": True, "saved": key in h.marks,
                           "updateCount": len(m["updates"])}
            if m["parent"] and (m["branch"] or not m["user"]):
                result[key]["parentText"] = _body(h.messages[m["parent"]])[:160]
        item = result[key]
        if row is m:
            item["sourceOnly"] = False
        else:
            item["updates"].append({**row, "ordinal": bisect_left(m["updates"], seq, key=lambda r: r["sequence"])+1})
    for item in result.values():
        if item["sourceOnly"]:
            item.update(text="", attachments=[])
            item.pop("question", None)
    return result


def read_page(h, q, previous=None):
    if q.index:
        return _index(h, q)
    if previous is None:
        sequences, window = _window(h, q)
        view = {"window": window}
    else:
        sequence, answers = previous
        changed = set(takewhile(lambda s: s > sequence, reversed(h.rows)))
        changed.update(s for s, edit in h.edits.items() if edit > sequence)
        changed.update(h.forwarded[k] for k in answers if k in h.forwarded)
        sequences = sorted(changed)
        if len(sequences) > PAGE:
            return read_page(h, q)
        view = {"delta": True, "since": sequence}
    marks = list(islice(reversed(h.marks), 6))
    messages = _messages(h, sequences)
    if previous is None and any(v is not None for v in (q.before, q.newer, q.around, q.target)):
        return deepcopy({**view, "messages": messages})
    # Directory membership is bounded. Polls only need previews for touched topics.
    if previous is None:
        directory = _directory(h)
    else:
        touched = dict.fromkeys(m["topic"] for m in messages.values())
        directory = {"topics": [_topic(h, k) for k in touched], "topicCount": len(h.by_topic)}
    return deepcopy({**view, **directory, "messages": messages, "sequence": next(reversed(h.rows), 0),
                     "head": h.head, "active": h.head and h.messages[h.head]["topic"], "note": h.note,
                     "marks": marks, "markCount": len(h.marks), "userCount": len(h.users),
                     "links": {k: _summary(h, k) for k in [*marks, *h.users[-6:]]},
                     "turns": h.users[-6:][::-1]})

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
    before: int | None = None
    newer: int | None = None
    around: int | None = None
    target: str | None = None
    index: Literal["history", "marks", "speech"] | None = None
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
            "parentText": _body(parent)[:160] if parent else ""}


def _topic(h, root):
    m = h.messages[root]
    rows = h.by_topic.get(root)
    latest = h.rows[rows[-1]] if rows else m
    title = m.get("bookmarkTitle") or (m.get("inboxQuote") or {}).get("title") or _preview(m)["text"]
    return {"id": root, "title": title,
            "user": m["user"], "tail": h.topic_tails.get(root, root), "latest": _preview(latest),
            "source": _summary(h, h.last_reply.get(root, root))}


def _sequences(h, topic):
    if not topic:
        return []
    if topic not in h.messages:
        raise InputConflict("找不到这个对话位置。")
    # A saved position inherits only its ancestors, then accumulates its own turns.
    rows = h.by_topic.get(topic, [])
    key = h.messages[topic]["parent"] if h.messages[topic]["topic"] == topic else topic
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


def _index(h, q):
    if q.index == "speech":
        return _speech(h, q)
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
            term in _body(row).casefold() for row in chain([m], related, [parent] if parent else [])
        ):
            continue
        if skip:
            skip -= 1
            continue
        if len(entries) == PAGE:
            return {"entries": entries, "more": True}
        entries.append({**_summary(h, key), "replies": [_preview(r) for r in related[:3]]})
    return {"entries": entries, "more": False}


def _window(h, q):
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
                             "info": _topic(h, topic) if topic else None}


def _messages(h, sequences):
    result = {}
    for seq in sequences:
        m = h.rows[seq]
        key = m["id"]
        result[key] = {**m, "saved": key in h.marks}
        if m["parent"] and not m["user"]:
            result[key]["parentText"] = _body(h.messages[m["parent"]])[:160]
    return result


def read_page(h, q, previous=None):
    if q.index:
        return _index(h, q)
    if previous is None:
        sequences, window = _window(h, q)
        view = {"window": window}
    else:
        sequence = previous
        changed = set(takewhile(lambda s: s > sequence, reversed(h.rows)))
        changed.update(s for s, edit in h.edits.items() if edit > sequence)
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
        directory = {"topics": [_topic(h, k) for k in islice(reversed(h.by_topic), PAGE)]}
    else:
        touched = dict.fromkeys(m["topic"] for m in messages.values())
        directory = {"topics": [_topic(h, k) for k in touched]}
    return deepcopy({**view, **directory, "messages": messages, "sequence": next(reversed(h.rows), 0),
                     "latestUserTopic": h.latest_user_topic,
                     "head": h.head, "active": h.head and h.messages[h.head]["topic"], "note": h.note,
                     "marks": marks, "markCount": len(h.marks),
                     "links": {k: _summary(h, k) for k in marks}})

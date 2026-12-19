"""Exercise the browser contract with a synthetic committed Journal snapshot."""
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient

from konden.assistant.attention import BOOKMARK, BOOKMARK_TITLE
from konden.assistant.conversation import PAGE
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.assistant.main import MainSession
from konden.channels.web import create_app
from konden.paths import KondenHome
from konden.runtime.events import (
    EVENT_SCHEMA_VERSION,
    DeliveryIdentity,
    DomainFactCommitted,
    Event,
    UserMessageReceived,
)


def test_page_cursors_and_revisions_do_not_resend_history(tmp_path):
    events = []
    host = Mock(home=KondenHome(tmp_path), failures={})
    host.workers.live = {}
    host.inbox.list_pending.return_value = []
    host.external.approvals = AsyncMock(return_value=[])
    host.interactions.view = AsyncMock(return_value={})
    host.interactions.child_answers = {}
    host.store.journal.return_value.snapshot = AsyncMock(side_effect=lambda _: tuple(events))
    app = create_app(None, None, tmp_path)
    app.state.main = MainSession(host)
    client = TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"})

    def add(payload, parent=None):
        seq = len(events)+1
        key = f"m{seq:05}"
        events.append(Event(key, "main", seq, payload, datetime(2026, 1, 1, tzinfo=UTC),
                            parent, None, EVENT_SCHEMA_VERSION, (), DeliveryIdentity("child", key)))
        return key

    def read(**params):
        response = client.get("/api/conversation", params=params)
        response.raise_for_status()
        return response.json(), len(response.content)

    def measure(size):
        while len(events) < size:
            add(UserMessageReceived("示例" * 200))
        first, initial = read()
        assert len(first["messages"]) == PAGE
        assert first["window"]["start"] == size-PAGE
        new = add(UserMessageReceived("继续"))
        delta, update = read(space=first["space"], after=first["revision"])
        assert delta["delta"] and list(delta["messages"]) == [new]
        return initial, update

    short = measure(PAGE*3)
    long = measure(PAGE*100)
    assert all(b <= a*1.05 for a, b in zip(short, long, strict=True))
    root = events[0].event_id
    target = events[75].event_id
    add(DomainFactCommitted(BOOKMARK, {"message": target, "saved": True}))
    created = len(events)
    new = add(UserMessageReceived("第二话题", new_conversation=True))
    first, _ = read()
    assert list(first["messages"]) == [new] and first["marks"] == [target]
    add(DomainFactCommitted(BOOKMARK_TITLE, {"message": target, "created": created, "title": "行程"}))
    delta, _ = read(space=first["space"], after=first["revision"])
    assert list(delta["messages"]) == [target]
    assert delta["messages"][target]["bookmarkTitle"] == "行程"
    assert read(index="marks", query="行程")[0]["entries"][0]["id"] == target
    page, _ = read(target=target)
    assert target in page["messages"] and page["window"]["newer"]
    ids = list(page["messages"])
    end = page["messages"][ids[-1]]["sequence"]
    assert next(iter(read(topic=root, newer=end)[0]["messages"])) == events[end].event_id
    while page["window"]["start"]:
        page, _ = read(topic=root, before=page["messages"][ids[0]]["sequence"])
        ids = list(page["messages"]) + ids
    assert ids == [e.event_id for e in events[:end]]
    assert not read(topic=root, before=1)[0]["messages"]
    assert client.get("/api/conversation?before=2&newer=1").status_code == 422
    branch = add(UserMessageReceived("接续"), target)
    path, _ = read(path=branch)
    assert list(path["messages"])[-2:] == [target, branch]
    context = read(index="speech", path=branch)[0]["turns"]
    assert sum(len(turn["text"]) for turn in context) == 500
    assert context[-1] == {"speaker": "user", "text": "接续"}
    assert not any("第二话题" in turn["text"] for turn in context)
    card = add(DomainFactCommitted(USER_MESSAGE_SENT, {"text": "选择？", "question": True}))
    before, _ = read()
    host.interactions.child_answers["child", card] = "周日"
    answer, _ = read(space=before["space"], after=before["revision"])
    assert list(answer["messages"]) == [card]
    assert answer["messages"][card]["question"]["answer"] == "周日"

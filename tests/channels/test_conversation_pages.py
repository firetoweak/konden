"""Exercise the browser contract with a synthetic committed Journal snapshot."""
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient

from konden.assistant.attention import BOOKMARK, BOOKMARK_TITLE
from konden.assistant.clarification import ANSWER_SOURCE, QUESTION_SENT
from konden.assistant.conversation import PAGE
from konden.assistant.main import MainSession
from konden.channels.web import create_app
from konden.paths import KondenHome
from konden.runtime.events import (
    EVENT_SCHEMA_VERSION,
    DeliveryIdentity,
    DomainFactCommitted,
    Event,
    StepCommitted,
    UserMessageReceived,
)
from konden.runtime.model import Command, InvokeTool, ModelDecision, Step


def test_page_cursors_and_revisions_do_not_resend_history(tmp_path):
    events = []
    host = Mock(home=KondenHome(tmp_path), failures={})
    host.workers.live = {}
    host.inbox.list_pending.return_value = []
    host.external.approvals = AsyncMock(return_value=[])
    host.interactions.view = AsyncMock(return_value={})
    host.store.journal.return_value.snapshot = AsyncMock(side_effect=lambda _: tuple(events))
    app = create_app(None, None, tmp_path)
    app.state.main = MainSession(host)
    client = TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"})

    def add(payload, parent=None, delivery=None):
        seq = len(events)+1
        key = f"m{seq:05}"
        events.append(Event(key, "main", seq, payload, datetime(2026, 1, 1, tzinfo=UTC),
                            parent, None, EVENT_SCHEMA_VERSION, (), delivery or DeliveryIdentity("main", key)))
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
    assert list(first["messages"]) == [new] and first["marks"] == [new, target, root]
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
    path, _ = read(topic=branch)
    assert list(path["messages"])[-2:] == [target, branch]
    context = read(index="speech", topic=branch)[0]["turns"]
    assert sum(len(turn["text"]) for turn in context) == 500
    assert context[-1] == {"speaker": "user", "text": "接续"}
    assert not any("第二话题" in turn["text"] for turn in context)
    # The main session's question arrives after its originating turn has left the page.
    ask = InvokeTool("ask_user")
    add(StepCommitted(Step("ask", (branch,), len(events), "v1", len(events),
                           ModelDecision(command_requests=(ask,)), (Command("question", ask),))))
    for i in range(48):
        head = add(UserMessageReceived(f"追问{i}"))
    cursor, _ = read()
    card = add(DomainFactCommitted(QUESTION_SENT, {"question": "选择？", "options": []}), "question")
    delta, _ = read(space=cursor["space"], after=cursor["revision"])
    assert delta["delta"] and list(delta["messages"]) == [card]
    assert delta["messages"][card]["parent"] == branch
    assert delta["head"] == delta["topics"][0]["tail"] == head
    assert delta["topics"][0]["source"]["id"] == card
    add(DomainFactCommitted(BOOKMARK, {"message": card, "saved": True}))
    for index in ("history", "marks"):
        match, = read(index=index, query="选择", author="agent")[0]["entries"]
        assert match["id"] == card and match["saved"]
    page, _ = read(target=card)
    assert len(page["messages"]) == 48 and branch not in page["messages"]
    assert page["messages"][card]["saved"]
    assert list(read(topic=card)[0]["messages"])[-2:] == [branch, card]
    speech = read(index="speech", topic=card)[0]["turns"]
    assert speech[-1] == {"speaker": "bot", "text": "选择？"}
    assert not any("追问" in turn["text"] for turn in speech)
    assert read(index="speech", topic=target)[0]["turns"][-2:] == [
        {"speaker": "user", "text": "追问47"}, speech[-1],
    ]
    before, _ = read()
    add(UserMessageReceived("周日"), delivery=DeliveryIdentity(ANSWER_SOURCE, card))
    answer, _ = read(space=before["space"], after=before["revision"])
    assert list(answer["messages"]) == [card]
    assert answer["messages"][card]["question"]["answer"] == "周日"

"""Exercise the browser contract with a synthetic committed Journal snapshot."""
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient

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
    new = add(UserMessageReceived("第二话题", new_conversation=True))
    first, _ = read()
    assert list(first["messages"]) == [new]
    assert [t["id"] for t in first["topics"]] == [new, root]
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
    other = add(UserMessageReceived("另一条路径", new_conversation=True), target)
    branch = add(UserMessageReceived("接续", new_conversation=True), target)
    assert other not in read(topic=branch)[0]["messages"]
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
    assert delta["topics"][0]["reply"]["id"] == card
    match, = read(index="history", query="选择", author="agent")[0]["entries"]
    assert match["id"] == card
    assert delta["topics"][0]["prompt"]["text"] == "追问47"
    page, _ = read(target=card)
    assert len(page["messages"]) == 48 and branch not in page["messages"]
    assert read(index="speech", topic=branch)[0]["turns"][-2:] == [
        {"speaker": "user", "text": "追问47"}, {"speaker": "bot", "text": "选择？"},
    ]
    assert not read(index="history", since=match["sequence"], author="agent")[0]["entries"]
    assert not read(index="history", end_at=1)[0]["entries"]
    long_text = "摘要之外的正文" * 40 + "路线规划"
    add(UserMessageReceived(long_text))
    hit, = read(index="history", query="路线规划")[0]["entries"]
    assert "路线规划" in hit["text"]
    before, _ = read()
    add(UserMessageReceived("周日"), delivery=DeliveryIdentity(ANSWER_SOURCE, card))
    answer, _ = read(space=before["space"], after=before["revision"])
    assert list(answer["messages"]) == [card]
    assert answer["messages"][card]["question"]["answer"] == "周日"


def test_topic_title_persists_syncs_and_validates(tmp_path):
    """Protect server-owned topic naming: validation, persistence across restarts, and multi-tab poll sync."""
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

    def add(payload, parent=None):
        seq = len(events) + 1
        key = f"t{seq:03}"
        events.append(Event(key, "main", seq, payload, datetime(2026, 1, 1, tzinfo=UTC),
                            parent, None, EVENT_SCHEMA_VERSION, (), DeliveryIdentity("main", key)))
        return key

    first = add(UserMessageReceived("原问题"))
    second = add(UserMessageReceived("第二个话题", new_conversation=True))

    initial = client.get("/api/conversation").json()
    assert initial["titleVersion"] == 0
    assert all("title" not in topic for topic in initial["topics"])

    # Invalid inputs and unknown topics fail cleanly at the boundary without mutating state.
    assert client.post("/api/topics/missing/title", json={"title": "不存在"}).status_code == 409
    assert client.post(f"/api/topics/{first}/title", json={"title": "长" * 81}).status_code == 422
    assert client.get("/api/conversation?title_version=-1").status_code == 422

    # Rename normalizes whitespace and bumps titleVersion so another polling client sees topics immediately.
    renamed = client.post(f"/api/topics/{first}/title", json={"title": "  听写\n开发  "})
    assert renamed.status_code == 200
    assert renamed.json() == {"id": first, "title": "听写 开发"}

    poll = client.get("/api/conversation", params={
        "space": initial["space"], "after": initial["revision"], "title_version": initial["titleVersion"],
    }).json()
    assert poll["titleVersion"] == 1
    assert "messages" not in poll
    by_id = {t["id"]: t for t in poll["topics"]}
    assert by_id[first]["title"] == "听写 开发"
    assert "title" not in by_id[second]

    # Follow-up messages in the same topic must not overwrite the custom title.
    add(UserMessageReceived("暂时不用"), parent=first)
    after_followup = client.get("/api/conversation").json()
    assert after_followup["topics"][0]["id"] == first
    assert after_followup["topics"][0]["title"] == "听写 开发"
    assert after_followup["topics"][0]["prompt"]["text"] == "暂时不用"

    # Restarting MainSession on the same KondenHome preserves the custom title from disk.
    app.state.main = MainSession(host)
    restarted = client.get("/api/conversation").json()
    assert restarted["topics"][0]["title"] == "听写 开发"
    assert restarted["window"]["info"]["title"] == "听写 开发"

    # Blank title clears the custom override and reverts to default excerpt.
    cleared = client.post(f"/api/topics/{first}/title", json={"title": "   "})
    assert cleared.status_code == 200
    assert cleared.json() == {"id": first, "title": None}
    after_clear = client.get("/api/conversation").json()
    assert "title" not in after_clear["topics"][0]


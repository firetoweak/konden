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
    assert initial["directoryVersion"] == 0
    assert initial["moreTopics"] is False
    assert all("title" not in topic for topic in initial["topics"])

    # Invalid inputs and unknown topics fail cleanly at the boundary without mutating state.
    assert client.post("/api/topics/missing/title", json={"title": "不存在"}).status_code == 409
    assert client.post(f"/api/topics/{first}/title", json={"title": "长" * 81}).status_code == 422
    assert client.get("/api/conversation?directory_version=-1").status_code == 422

    # Rename normalizes whitespace and bumps directoryVersion so another polling client sees topics immediately.
    renamed = client.post(f"/api/topics/{first}/title", json={"title": "  听写\n开发  "})
    assert renamed.status_code == 200
    assert renamed.json() == {"id": first, "title": "听写 开发"}

    poll = client.get("/api/conversation", params={
        "space": initial["space"], "after": initial["revision"], "directory_version": initial["directoryVersion"],
    }).json()
    assert poll["directoryVersion"] == 1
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


def test_topic_pins_and_topics_pagination(tmp_path):
    """Protect pinned topic order, persistence across restarts, quota boundary, and older-topic pagination."""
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
        key = f"p{seq:03}"
        events.append(Event(key, "main", seq, payload, datetime(2026, 1, 1, tzinfo=UTC),
                            parent, None, EVENT_SCHEMA_VERSION, (), DeliveryIdentity("main", key)))
        return key

    ids = [add(UserMessageReceived(f"话题{i}", new_conversation=(i > 0))) for i in range(1, 28)]
    # 27 unpinned topics: directory returns latest 5 + moreTopics=True; index=topics paginates the rest.
    initial = client.get("/api/conversation").json()
    assert [t["id"] for t in initial["topics"]] == list(reversed(ids[-5:]))
    assert initial["moreTopics"] is True

    page1 = client.get("/api/conversation", params={"index": "topics", "offset": 5}).json()
    assert len(page1["entries"]) == 20 and page1["more"] is True
    assert page1["entries"][0]["id"] == ids[-6]
    page2 = client.get("/api/conversation", params={"index": "topics", "offset": 25}).json()
    assert [t["id"] for t in page2["entries"]] == [ids[1], ids[0]]
    assert page2["more"] is False

    # Invalid / unknown pin requests fail cleanly at the boundary.
    assert client.post("/api/topics/missing/pin", json={"pinned": True}).status_code == 409
    assert client.post(f"/api/topics/{ids[0]}/pin", json={"pinned": "yes"}).status_code == 422

    # Pin the oldest topic (ids[0]) then ids[2]: newest pinned stays on top, followed by 5 recent unpinned.
    p1 = client.post(f"/api/topics/{ids[0]}/pin", json={"pinned": True})
    assert p1.status_code == 200
    assert p1.json()["pinned"] is True
    p2 = client.post(f"/api/topics/{ids[2]}/pin", json={"pinned": True})
    assert p2.status_code == 200
    body = p2.json()
    assert [t["id"] for t in body["topics"]] == [ids[2], ids[0], *reversed(ids[-5:])]
    assert body["topics"][0]["pinned"] is True and body["topics"][1]["pinned"] is True
    assert all("pinned" not in t for t in body["topics"][2:])

    # Polling with stale directory_version returns updated topics & moreTopics immediately.
    poll = client.get("/api/conversation", params={
        "space": initial["space"], "after": initial["revision"], "directory_version": initial["directoryVersion"],
    }).json()
    assert poll["directoryVersion"] == 2
    assert [t["id"] for t in poll["topics"][:2]] == [ids[2], ids[0]]

    # New messages in unpinned or pinned topics never disturb the pinned section order.
    add(UserMessageReceived("新追问"), parent=ids[0])
    add(UserMessageReceived("未置顶新消息"), parent=ids[4])
    after_msgs = client.get("/api/conversation").json()
    assert [t["id"] for t in after_msgs["topics"][:3]] == [ids[2], ids[0], ids[4]]

    # Pinned topics are excluded from index=topics unpinned pagination.
    unpinned_all = []
    offset = 0
    while True:
        chunk = client.get("/api/conversation", params={"index": "topics", "offset": offset}).json()
        unpinned_all.extend(t["id"] for t in chunk["entries"])
        if not chunk["more"]:
            break
        offset += len(chunk["entries"])
    assert ids[0] not in unpinned_all and ids[2] not in unpinned_all
    assert len(unpinned_all) == len(ids) - 2

    # Restarting MainSession on the same KondenHome preserves pin order from topic_pins.json.
    app.state.main = MainSession(host)
    restarted = client.get("/api/conversation").json()
    assert [t["id"] for t in restarted["topics"][:2]] == [ids[2], ids[0]]
    assert restarted["topics"][0]["pinned"] is True

    # Pinning beyond the 20-topic limit fails cleanly with 409; unpinning frees a slot.
    for tid in ids[3:21]:
        assert client.post(f"/api/topics/{tid}/pin", json={"pinned": True}).status_code == 200
    assert client.post(f"/api/topics/{ids[22]}/pin", json={"pinned": True}).status_code == 409
    unpin = client.post(f"/api/topics/{ids[2]}/pin", json={"pinned": False})
    assert unpin.status_code == 200 and unpin.json()["pinned"] is False
    assert client.post(f"/api/topics/{ids[22]}/pin", json={"pinned": True}).status_code == 200


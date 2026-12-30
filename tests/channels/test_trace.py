from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.external_execution.registry import (
    ExternalAgent,
    ExternalAgentRegistry,
    ExternalAgents,
)
from konden.paths import KondenHome
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_main_session import reply
from tests.assistant.test_session_commands_process import action

pytestmark = pytest.mark.usefixtures("manual_self")


def test_self_trace_resolves_its_own_calls_and_model_archives(tmp_path):
    llm = AsyncMock()
    llm.chat.side_effect = [action("update_personal_memory", version=0, content="内我修订"), action("rest")]
    app = create_app(KondenHome(tmp_path), AssistantConfig("openai/test", 200000, llm), tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"}) as client:
        client.post("/api/dream", json={"delivery_id": "review"}).raise_for_status()
        client.portal.call(app.state.main._host.workers.wait_idle, "self")
        rows = client.get("/api/trace?trail=self").json()["entries"]
        assert any(r["title"] == "手动回顾" for r in rows)
        seq = next(r["sequence"] for r in rows if r["title"] == "update_personal_memory")
        call = client.get(f"/api/trace/detail?trail=self&seq={seq}&command=0").json()
        assert call["arguments"]["content"] == "内我修订"
        assert call["outcome"]["value"]["code"] == "PERSONAL_MEMORY_UPDATED"
        archive = client.get(f"/api/trace/archive?trail=self&seq={seq}").json()
        assert "你的通信地址是 self" in archive["request"]["messages"][0]["content"]
        assert archive["response"]["calls"][0]["name"] == "update_personal_memory"
        assert not any(r["title"] == "手动回顾" for r in client.get("/api/trace").json()["entries"])
        assert client.get("/api/trace?trail=self.1").status_code == 404
        assert client.get("/api/trace?trail=self.main").status_code == 422
        assert llm.chat.await_count == 2


def test_self_trace_follows_both_delegations_without_a_main_conversation(tmp_path):
    """A valid inner branch must not resolve against a similarly numbered main event."""
    llm = AsyncMock()
    llm.chat.side_effect = [
        result("delegate", task="研究计数", role="研究员"),
        result("delegate", task="检验计数"),
        result("send", target="self", text="检验完毕"),
        action("rest"),
    ]
    app = create_app(KondenHome(tmp_path), AssistantConfig("openai/test", 200000, llm), tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"}) as client:
        client.post("/api/dream", json={"delivery_id": "review"}).raise_for_status()
        host = app.state.main._host
        trail = owner = "self"
        for task in ("研究计数", "检验计数"):
            client.portal.call(host.workers.wait_idle, owner)
            rows = client.get("/api/trace", params={"trail": trail}).json()["entries"]
            branch, = [r["branch"] for r in rows if r["kind"] == "subtask"]
            trail += "." + branch
            owner, = [s for s in client.portal.call(host.store.identities) if s.rpartition("/")[0] == owner]
            client.portal.call(host.workers.wait_idle, owner)
            rows = client.get("/api/trace", params={"trail": trail}).json()["entries"]
            seq = next(r["sequence"] for r in rows if r["kind"] == "model")
            archive = client.get("/api/trace/archive", params={"trail": trail, "seq": seq}).json()
            assigned = assignment(archive["request"]["messages"])
            assert assigned["address"] == owner and assigned["task"] == task
        client.portal.call(host.workers.wait_idle, "self")
        assert "检验完毕" in str(llm.chat.await_args.args[0])
        assert not client.get("/api/conversation").json()["head"]
        assert not any(r["kind"] == "model" for r in client.get("/api/trace").json()["entries"])


def test_failed_delivery_is_filterable_and_its_correction_is_a_separate_call(tmp_path):
    llm = AsyncMock()
    llm.chat.side_effect = [
        result("ask_user", question="是否保留？", options=["是", " 是 "]),
        result("ask_user", question="是否保留？", options=["是", "否"]),
    ]
    app = create_app(KondenHome(tmp_path), AssistantConfig("openai/test", 200000, llm), tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"}) as client:
        client.post("/api/send", json={"text": "请提问", "delivery_id": "one"}).raise_for_status()
        client.portal.call(client.app.state.main.wait_idle)
        rows = client.get("/api/trace").json()["entries"]
        calls = [r for r in rows if r["kind"] == "tool" and r["title"] == "ask_user"]
        assert [call["status"] for call in calls] == ["failed", "passed"]
        detail = client.get(f"/api/trace/detail?seq={calls[0]['sequence']}&command=0").json()
        assert detail["outcome"]["status"] == "rejected"


def test_trace_reads_the_original_exchange_without_replaying_or_exposing_unrelated_data(tmp_path):
    home = KondenHome(tmp_path)
    llm = AsyncMock()
    llm.chat.return_value = reply("一次回复")
    app = create_app(home, AssistantConfig("openai/test", 200000, llm), tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"}) as client:
        text = "只存在于这次请求里" + "abc123" * 23000
        client.post("/api/send", json={"text": text, "delivery_id": "one"}).raise_for_status()
        main = client.app.state.main
        client.portal.call(main.wait_idle)
        state = client.get("/api/conversation").json()
        anchor = state["head"]

        async def pad():
            for i in range(100):
                await main._host.fact("main", "test.padding", {}, source="padding", delivery_id=str(i))

        client.portal.call(pad)
        recent = client.get("/api/trace").json()
        start = recent["first"]
        assert start > 1
        assert client.get(f"/api/trace?before={start}").json()["end"] == start - 1
        page = client.get("/api/trace", params={"anchor": anchor}).json()
        assert len(json.dumps(page)) < 50000
        rows = page["entries"]
        sent = page["focus"]
        seq = client.get(f"/api/trace/detail?seq={sent}").json()["model"]
        calls = [r for r in rows if r["kind"] == "tool" and r["title"] == "send_message"]
        assert len(calls) == 1
        call = calls[0]
        assert call["sequence"] == seq and call["end"] >= call["start"] and call["status"] == "passed"
        assert call["preview"] == "一次回复" and call["result"]
        tool = client.get(f"/api/trace/detail?seq={seq}&command=0").json()
        assert tool["arguments"]["text"] == "一次回复" and tool["outcome"]["status"] == "succeeded"
        assert client.get(f"/api/trace/detail?seq={seq}&command=500").status_code == 404
        step_detail = client.get(f"/api/trace/detail?seq={seq}").json()
        assert step_detail["archive"] is True
        assert step_detail["response"]["calls"][0]["name"] == "send_message"
        archive = client.get(f"/api/trace/archive?seq={seq}").json()
        assert text in json.dumps(archive["request"]["messages"], ensure_ascii=False)
        assert "visible_event_ids" not in archive["decision_basis"]
        assert archive["response"]["calls"][0]["name"] == "send_message"
        assert archive["usage"]["input_tokens"] == 100
        # Model trace must live in model_trace.sqlite, never written into artifacts/contents.sqlite.
        session_dir = next(p for p in home.runtime_sessions_root.iterdir() if p.is_dir() and (p / "model_trace.sqlite").is_file())
        assert (session_dir / "model_trace.sqlite").is_file()
        contents_db = session_dir / "artifacts" / "contents.sqlite"
        if contents_db.exists():
            with closing(sqlite3.connect(contents_db)) as db:
                assert db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 0
        assert client.get(f"/api/trace/archive?seq={sent}").status_code == 404
        assert client.get(f"/api/trace?trail={seq}").status_code == 404
        assert client.get("/api/trace?trail=../other").status_code == 422
        assert client.get("/api/trace").json() == recent
        assert sum(call.kwargs["tools"] is not None for call in llm.chat.await_args_list) == 1


def test_trace_projects_external_agent_nodes_labels_and_omits_internal_catalog(tmp_path):
    """Ensure external delegations appear as subtask nodes pointing to their call without leaking internal catalog facts."""
    home = KondenHome(tmp_path)
    home.initialize()
    fixture = str(Path(__file__).resolve().parents[1] / "fixtures/acp_agent.py")
    ExternalAgentRegistry(home.state_root / "external_agents.json").save(ExternalAgents(
        default="antigravity",
        agents=[ExternalAgent(id="antigravity", name="Antigravity", command=[sys.executable, "-u", fixture], mode=None)],
    ))
    llm = AsyncMock()
    llm.chat.side_effect = [
        action("delegate_external", brief="核对外部执行轨迹展示"),
        action("rest"),
        reply("外部任务已完成"),
    ]
    app = create_app(home, AssistantConfig("openai/test", 200000, llm), tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-Konden": "1"}) as client:
        client.post("/api/send", json={"text": "派给外部助手", "delivery_id": "ext"}).raise_for_status()
        main = client.app.state.main
        client.portal.call(main.wait_idle)
        # Wait until the external round finishes and wakes main to reply.
        for _ in range(150):
            rows = client.get("/api/trace").json()["entries"]
            if any(r["kind"] == "fact" and r["title"] == "外部任务完成" for r in rows):
                break
            time.sleep(0.05)
        client.portal.call(main.wait_idle)
        rows = client.get("/api/trace").json()["entries"]
        call = next(r for r in rows if r["kind"] == "tool" and r["title"] == "delegate_external")
        assert "核对外部执行轨迹展示" in call["preview"]
        node = next(r for r in rows if r["kind"] == "subtask" and r["title"] == "Antigravity")
        assert node["target"] == call["id"]
        assert "branch" not in node
        assert "核对外部执行轨迹展示" in node["preview"]
        titles = {r["title"] for r in rows if r["kind"] == "fact"}
        assert "外部派单" in titles
        assert "外部任务完成" in titles
        assert "external.execution.catalog" not in titles

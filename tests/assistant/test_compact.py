import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.artifacts import FileArtifactGateway
from konden.assistant.compact.core import (
    IMAGE_TOKEN_ESTIMATE,
    MAX_RETAINED_HANDOFF_IMAGES,
    PURPOSE,
    REALTIME_STOP_COMPACT_MIN_IMAGES,
    REALTIME_VISUAL_COMPACT_COUNT,
    load_document,
    projected_tail,
    realtime_pressure,
    window_fact,
    window_preamble,
)
from konden.assistant.compact.store import CompactStore
from konden.assistant.context.memory import (
    PERSONAL_MEMORY,
    SOUL,
    memory_message,
    soul_message,
)
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import SessionWorkers
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig, write_json
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage
from konden.paths import KondenHome
from tests.assistant.test_fork import assignment, rest, result
from tests.assistant.test_session_commands_process import action

pytestmark = pytest.mark.usefixtures("manual_self")


@pytest.mark.parametrize("source", ["main", "self", "main/worker"])
def test_window_restates_only_missing_observations_at_snapshot(source):
    soul = {"version": 1, "content": "principle"}
    memory = {"version": 2, "content": "working notes"}
    observations = {SOUL: soul, PERSONAL_MEMORY: memory}
    # A later observation after the snapshot must not suppress the earlier version.
    later = {"sequence": 4, "fact": SOUL}
    for retained in (SOUL, PERSONAL_MEMORY):
        tail = [{"sequence": 2, "fact": retained}, later]
        before = window_preamble("summary", 3, None, None, observations, [], tail=tail, source=source)
        assert before.count(soul_message(soul)) == int(retained != SOUL)
        assert before.count(memory_message(memory)) == int(source in ("main", "self") and retained != PERSONAL_MEMORY)


def test_recent_suffix_counts_new_messages_and_never_splits_an_event(monkeypatch):
    # Charge each message one token to pin exact boundaries without a tokenizer fixture.
    monkeypatch.setattr("konden.assistant.compact.core.token_count", lambda text: 1)
    records = [
        {"sequence": seq, "message": {"role": role}}
        for seq, role in [(0, "user"), (1, "system"), (1, "user"),
                          (2, "assistant"), (2, "tool"), (2, "tool"),
                          (3, "system"), (3, "user")]
    ]
    assert projected_tail(records, 2, 3, 0) == records[6:]
    assert projected_tail(records, 2, 3, 1) == records[6:]
    assert projected_tail(records, 2, 3, 4) == records[6:]
    assert projected_tail(records, 2, 3, 5) == records[3:]
    assert projected_tail(records, 3, 3, 6) == records[3:]
    assert projected_tail(records, 3, 3, 100) == records[1:]
    assert projected_tail(records, 3, 3, 1) == []


def test_recent_suffix_counts_image_tokens_and_caps_covered_screenshots(monkeypatch):
    # Protects against visual frames blowing past the tail budget or carrying dozens of stale screenshots across rollover.
    monkeypatch.setattr("konden.assistant.compact.core.token_count", lambda text: 1)

    def img_record(seq):
        return {
            "sequence": seq,
            "message": {"role": "user", "content": [{"type": "text", "text": f"frame-{seq}"},
                                                    {"type": "image", "id": f"att_img_{seq:032x}", "mime": "image/jpeg"}]},
        }

    records = [img_record(seq) for seq in range(1, 9)]
    # Even with a generous token budget, at most MAX_RETAINED_HANDOFF_IMAGES covered frames (<= p=6) are kept,
    # while every new frame (> p=6) stays mandatory.
    kept = projected_tail(records, p=6, q=8, target=IMAGE_TOKEN_ESTIMATE * 50)
    assert [r["sequence"] for r in kept] == [*range(7 - MAX_RETAINED_HANDOFF_IMAGES, 7), 7, 8]
    # A tight token budget accounts for IMAGE_TOKEN_ESTIMATE per image, still keeping mandatory frames (> p).
    tight = projected_tail(records, p=6, q=8, target=IMAGE_TOKEN_ESTIMATE * 2 + 5)
    assert [r["sequence"] for r in tight] == [7, 8]


def test_realtime_pressure_triggers_on_visual_count_or_stop_and_resets_after_rollover():
    from types import SimpleNamespace

    from konden.runtime import DomainFactCommitted

    def obs(kind, with_img=True):
        return SimpleNamespace(
            payload=DomainFactCommitted(fact_type="workspace.observation", data={"kind": kind}),
            artifact_refs=("sha256:" + "a" * 64,) if with_img else (),
        )

    def rollover():
        return SimpleNamespace(
            payload=DomainFactCommitted(fact_type="compact.window_rolled_over", data={"id": "w1"}),
            artifact_refs=(),
        )

    few = [obs("change") for _ in range(REALTIME_STOP_COMPACT_MIN_IMAGES - 1)]
    assert not realtime_pressure(few)
    assert not realtime_pressure([*few, obs("stop", with_img=False)])
    stop_ready = [*few, obs("change"), obs("stop", with_img=False)]
    assert realtime_pressure(stop_ready)
    assert not realtime_pressure([*stop_ready, rollover()])
    many = [obs("change") for _ in range(REALTIME_VISUAL_COMPACT_COUNT)]
    assert realtime_pressure(many)
    assert not realtime_pressure([*many, rollover(), obs("change")])


@pytest.mark.parametrize("threshold", [100, 20000])
def test_handoff_keeps_main_responsive_and_replays_tail_once_after_restart(tmp_path, threshold):
    async def run():
        home = KondenHome(tmp_path)
        llm, sink = AsyncMock(), Mock()
        config = AssistantConfig("openai/gpt-6.1-sol", threshold, llm)
        started, release = asyncio.Event(), asyncio.Event()
        requests = []

        async def chat(messages, model, tools, **kwargs):
            if any(PURPOSE in m["content"] for m in messages if m["role"] == "user"):
                assert messages[:len(requests[0])] == requests[0]
                reader_prompt = next(m["content"] for m in messages if m["role"] == "user" and PURPOSE in m["content"])
                assert reader_prompt.startswith("<self_handoff>\n") and reader_prompt.endswith("\n</self_handoff>")
                started.set()
                await release.wait()
                return LLMCallResult(LLMResponse(content="HANDOVER"), LLMUsage(input_tokens=120, output_tokens=8))
            requests.append(messages)
            reply = result("send_message", recipient="user", text=f"reply-{len(requests)}")
            if len(requests) == 1:
                return LLMCallResult(reply.response, LLMUsage(input_tokens=threshold, output_tokens=20))
            return reply

        llm.chat.side_effect = chat
        async with open_main_session(home, config, sink) as main:
            store = CompactStore(home.runtime_sessions_root)
            await main.send("ORIGINAL", delivery_id="a")
            await main.wait_idle()
            await started.wait()
            await main.send("TAIL_KEEP", delivery_id="b")
            await main.wait_idle()
            assert sink.call_count == 2
            release.set()
            while store.status("main").compact_count == 0:
                await asyncio.sleep(.02)
        async with open_main_session(home, AssistantConfig(config.model_name, 10000, llm), sink) as main:
            await main.send("TAIL_KEEP", delivery_id="b")
            await main.send("CONTINUE", delivery_id="c")
            await main.wait_idle()
            view = str(requests[-1])
            assert "HANDOVER" in view
            assert view.count("ORIGINAL") == int(threshold == 20000)
            if threshold == 20000:
                original = requests[0][-3:]
                start = requests[-1].index(original[0])
                assert requests[-1][start:start + len(original)] == original
                assert view.index("HANDOVER") < view.index("ORIGINAL") < view.index("TAIL_KEEP")
            assert view.count("TAIL_KEEP") == 1
            assert view.index("HANDOVER") < view.index("TAIL_KEEP") < view.index("CONTINUE")
            assert sink.call_count == 3

    asyncio.run(asyncio.wait_for(run(), 20))


@pytest.mark.parametrize("source", ["main", "self"])
def test_reader_can_look_up_originals_and_hands_off_a_usable_source(tmp_path, source):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        requests, lookups = [], []
        first = {"model": "vllm/first", "compact_threshold_tokens": 400}
        second = {"model": "vllm/second", "compact_threshold_tokens": 64000, "reasoning_effort": "high"}
        write_json(home.config_path, {"model": {"default": first["model"], "candidates": [first]}})
        record = {}

        async def chat(messages, model, tools, **kwargs):
            names = {item["function"]["name"] for item in tools}
            if any(PURPOSE in str(m["content"]) for m in messages):
                assert names == {"find_history", "read_content"}
                assert model == first["model"] and kwargs.get("reasoning_effort") is None
                lookups.append(messages)
                if len(lookups) == 1:
                    # Later reader calls still belong to this handoff even if the original model is removed.
                    write_json(home.config_path, {"model": {"default": second["model"], "candidates": [second]}})
                    return action("find_history", query="ORIGINAL" if source == "main" else "dream.review")
                data = json.loads(messages[-2]["content"])["data"]
                if len(lookups) == 2:
                    record.update(data["records"][0])
                    return action("read_content", reference=record["reference"])
                assert ("ORIGINAL" if source == "main" else "dream.review") in str(data["fragments"])
                link = record["reference"] if source == "main" else str(record["sequence"])
                return LLMCallResult(LLMResponse(content=f"<summary>证据 {link}</summary>"),
                                     LLMUsage(input_tokens=50, output_tokens=8))
            requests.append(messages)
            assert ("update_soul" in names) == (source == "self")
            if source == "self":
                assert "update_soul" in messages[0]["content"]
            if len(requests) == 1:
                return LLMCallResult(rest().response, LLMUsage(input_tokens=500, output_tokens=8))
            if len(requests) == 2:
                assert model == second["model"] and kwargs["reasoning_effort"] == "high"
                handoff = next(m["content"] for m in messages if "<summary>证据" in str(m["content"]))
                if source == "main":
                    assert record["reference"] in handoff
                    return action("read_content", reference=record["reference"])
                assert "find_history" not in handoff and "read_content" not in handoff
                assert "read_experience" in handoff and "read_experience" in names
                return action("read_experience", session=source, start=record["sequence"], end=record["sequence"])
            return rest()

        llm.chat.side_effect = chat
        config = AssistantConfig("", 50000, llm, use_model_settings=True)
        async with open_main_session(home, config, None) as main:
            store = CompactStore(home.runtime_sessions_root)
            if source == "main":
                await main.send("ORIGINAL", delivery_id="a")
            else:
                await main.dreams.request("first")
            await main._host.workers.wait_idle(source)
            while not store.status(source).compact_count:
                job = store.job(source)
                assert not (job and job["failure"]), job
                await asyncio.sleep(.02)
            if source == "main":
                await main.send("核对", delivery_id="b")
            else:
                await main.dreams.request("second")
            await main._host.workers.wait_idle(source)
            assert len(lookups) == 3 and len(requests) == 3
            assert all(req[-1]["content"].startswith("<current_time>") for req in requests)
            result_data = json.loads(requests[-1][-2]["content"])
            assert result_data["ok"]
            assert ("ORIGINAL" if source == "main" else "dream.review") in str(result_data["data"])

    asyncio.run(asyncio.wait_for(run(), 35))


def test_repeated_rollover_keeps_recent_originals_once_without_old_summaries(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 20000, llm)
        usage = LLMUsage(input_tokens=20000, output_tokens=10)
        llm.chat.side_effect = [
            LLMCallResult(action("rest").response, usage),
            LLMCallResult(LLMResponse(content="FIRST_SUMMARY"), usage),
            LLMCallResult(action("rest").response, usage),
            LLMCallResult(LLMResponse(content="SECOND_SUMMARY"), usage),
            action("rest"),
        ]
        async with open_main_session(home, config, None) as main:
            store = CompactStore(home.runtime_sessions_root)
            for index, text in enumerate(("FIRST_RAW", "SECOND_RAW"), 1):
                await main.send(text, delivery_id=text)
                await main.wait_idle()
                while store.status("main").compact_count < index:
                    await asyncio.sleep(.02)
        async with open_main_session(home, config, None) as main:
            await main.send("CONTINUE", delivery_id="c")
            await main.wait_idle()
            view = str(llm.chat.await_args.args[0])
            assert "FIRST_SUMMARY" not in view
            assert view.count("FIRST_RAW") == view.count("SECOND_RAW") == 1
            assert view.index("SECOND_SUMMARY") < view.index("FIRST_RAW") < view.index("SECOND_RAW")
            assert llm.chat.await_count == 5

    asyncio.run(asyncio.wait_for(run(), 30))


def test_prepared_window_survives_shutdown_without_repeating_summary(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 100, llm)
        blocked = asyncio.Event()

        request = SessionWorkers.request

        async def interrupt(self, identity, operation, **arguments):
            if operation == "compact_publish":
                blocked.set()
                await asyncio.Future()
            return await request(self, identity, operation, **arguments)

        llm.chat.side_effect = [
            action("rest"),
            LLMCallResult(LLMResponse(content="ready"), LLMUsage(input_tokens=110, output_tokens=5)),
        ]
        with monkeypatch.context() as patch:
            patch.setattr(SessionWorkers, "request", interrupt)
            async with open_main_session(home, config, None) as main:
                await main.send("preserve this", delivery_id="a")
                await blocked.wait()
        store = CompactStore(home.runtime_sessions_root)
        assert store.job("main")["prepared"]
        async with open_main_session(home, config, None) as main:
            await main.wait_idle()
            assert store.status("main").compact_count == 1
            assert llm.chat.await_count == 2

    asyncio.run(asyncio.wait_for(run(), 20))


def test_reader_cannot_send_and_failure_keeps_old_window_without_retry(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm, sink = AsyncMock(), Mock()
        config = AssistantConfig("openai/gpt-6.1-sol", 100, llm)
        llm.chat.side_effect = [action("rest"), action("send_message", recipient="user", text="forbidden"),
                                action("rest")]
        async with open_main_session(home, config, sink) as main:
            store = CompactStore(home.runtime_sessions_root)
            await main.send("KEEP_THIS", delivery_id="a")
            while store.status("main").compact_phase != "failed":
                await asyncio.sleep(.02)
        async with open_main_session(home, config, sink) as main:
            await main.send("new message", delivery_id="b")
            await main.wait_idle()
            assert "KEEP_THIS" in str(llm.chat.await_args.args[0])
            assert store.status("main").compact_count == 0
            assert llm.chat.await_count == 3
            sink.assert_not_called()

    asyncio.run(asyncio.wait_for(run(), 20))


def test_child_reader_keeps_only_own_request_and_assignment(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 20000, llm)
        requests = []
        inherited = []

        async def chat(messages, model, tools, **kwargs):
            if any(PURPOSE in m["content"] for m in messages if m["role"] == "user"):
                inherited.append(messages)
                assert {t["function"]["name"] for t in tools} == {"find_history", "read_content"}
                return LLMCallResult(LLMResponse(content="child summary"), LLMUsage(input_tokens=301, output_tokens=5))
            if assignment(messages):
                requests.append(messages)
                return LLMCallResult(action("rest").response, LLMUsage(input_tokens=20000, output_tokens=5))
            if llm.chat.await_count == 1:
                return result("delegate", task="check")
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main.send("PARENT_CONTEXT", delivery_id="start")
            store = CompactStore(home.runtime_sessions_root)
            sessions = SessionStore(home.runtime_sessions_root)
            while not inherited:
                await asyncio.sleep(.02)
            child = assignment(requests[0])["address"]
            while store.status(child).compact_count == 0:
                await asyncio.sleep(.02)
            window = window_fact(await sessions.journal(child).snapshot(child))
            context = load_document(FileArtifactGateway(sessions.root), child, window["context"])
            assert assignment(context["messages"]) == assignment(requests[0])
            assert str(context["messages"]).count("session.delegated") == 1
            for messages in (requests[0], inherited[0], context["messages"]):
                assert "PARENT_CONTEXT" not in str(messages)
                assert str(messages).count("<soul>") == 1
                assert "<working_memory>" not in str(messages)
            assert any(m["role"] == "tool" for m in context["messages"])
            assert len(requests) == 1
            assert inherited[0][:len(requests[0])] == requests[0]
            assert store.job("main") is None

    asyncio.run(asyncio.wait_for(run(), 20))

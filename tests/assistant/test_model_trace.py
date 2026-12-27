"""Tests for deduplicated, prefix-delta model trace storage."""

from __future__ import annotations

from contextlib import closing
import json
import sqlite3
import zlib

import pytest

from konden.assistant.model_trace import (
    KEYFRAME_INTERVAL,
    TRACE_SCHEMA,
    ModelTraceNotFoundError,
    SqliteModelTraceStore,
)


def _manifest(messages, tools, step_index):
    return {
        "schema": TRACE_SCHEMA,
        "decision_basis": {
            "trigger_event_ids": [f"event_{step_index}"],
            "decision_cursor": step_index,
            "basis_state_version": f"v{step_index}",
            "observed_journal_position": step_index * 3,
        },
        "request": {
            "projector": "model-context/v1",
            "model": "deepseek/deepseek-flash",
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
        },
        "response": {
            "content": f"reply-{step_index}",
            "calls": [{"id": f"call_{step_index}", "name": "rest", "arguments": {}}],
            "message_extensions": {"reasoning_content": f"think-{step_index}"},
        },
        "usage": {
            "input_tokens": 100 + step_index,
            "output_tokens": 12,
            "cache_read_input_tokens": 90,
            "cache_write_input_tokens": None,
        },
    }


def test_prefix_delta_keyframes_restart_and_compaction_round_trip(tmp_path):
    """Protects O(N) dedup, keyframe cap, restart continuity, and exact request restoration."""
    db_path = tmp_path / "model_trace.sqlite"
    store = SqliteModelTraceStore(db_path)

    tools_v1 = [{"type": "function", "function": {"name": "rest", "description": "x" * 2000}}]
    tools_v2 = [*tools_v1, {"type": "function", "function": {"name": "read_file", "description": "y" * 2000}}]

    history = [{"role": "system", "content": "sys-" + "s" * 2000}]
    saved: list[tuple[str, dict[str, object]]] = []
    raw_total_bytes = 0

    total_steps = KEYFRAME_INTERVAL + 12
    for step in range(total_steps):
        if step == KEYFRAME_INTERVAL // 2:
            # Simulate worker restart: cold store must resume delta chain from SQLite.
            store = SqliteModelTraceStore(db_path)
        if step == KEYFRAME_INTERVAL + 5:
            # Simulate compaction rollover with a brand-new prefix.
            history = [{"role": "system", "content": "sys-compacted"}, {"role": "user", "content": "<summary>ok</summary>"}]
        else:
            history = [*history, {"role": "user", "content": f"msg-{step}-" + ("z" * 400)}]
        ephemeral = [*history, {"role": "user", "content": f"<current_time>2026-12-24T16:00:{step:02d}</current_time>"}]
        tools = tools_v1 if step < 10 else tools_v2
        manifest = _manifest(ephemeral, tools, step)
        raw_total_bytes += len(json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
        trace_id, _ = store.save(manifest)
        saved.append((trace_id, manifest))

    # Every single step (first, mid, post-restart, keyframe, post-compaction, last) restores verbatim.
    reader = SqliteModelTraceStore(db_path, create=False)
    for trace_id, expected in saved:
        assert reader.load(trace_id) == expected
        assert reader.load_response(trace_id) == expected["response"]

    # Verify dedup invariants and bounded delta chain.
    with closing(sqlite3.connect(db_path)) as db:
        blob_count = db.execute("SELECT COUNT(*) FROM blobs").fetchone()[0]
        rows = db.execute("SELECT id, base_id, prefix_len FROM exchanges ORDER BY seq").fetchall()

    # Unique messages: 1 initial sys + (total_steps - 1) user msgs + 2 compacted + total_steps current_time + 2 tools.
    assert blob_count == 1 + (total_steps - 1) + 2 + total_steps + 2
    # Keyframe boundaries: step 0, step KEYFRAME_INTERVAL, and compaction reset (KEYFRAME_INTERVAL + 5).
    keyframes = [index for index, (_, base_id, _) in enumerate(rows) if base_id is None]
    assert keyframes == [0, KEYFRAME_INTERVAL, KEYFRAME_INTERVAL + 5]
    # Post-restart step must still attach as a delta, not an unnecessary keyframe.
    assert rows[KEYFRAME_INTERVAL // 2][1] is not None
    # Storage must be dramatically smaller than raw O(N^2) JSON concatenation.
    assert db_path.stat().st_size * 10 < raw_total_bytes


def test_corrupt_blobs_broken_chain_and_cycles_fail_loudly(tmp_path):
    """Protects fail-loudly contract: trace DB corruption must raise, never return partial prompts."""
    db_path = tmp_path / "model_trace.sqlite"
    store = SqliteModelTraceStore(db_path)
    first_id, _ = store.save(_manifest([{"role": "system", "content": "s"}, {"role": "user", "content": "u1"}], None, 1))
    second_id, _ = store.save(_manifest([{"role": "system", "content": "s"}, {"role": "user", "content": "u1"}, {"role": "user", "content": "u2"}], None, 2))
    third_id, _ = store.save(_manifest([{"role": "system", "content": "s"}, {"role": "user", "content": "u1"}, {"role": "user", "content": "u2"}, {"role": "user", "content": "u3"}], None, 3))

    with pytest.raises(ValueError, match="trace_id"):
        store.load("art_" + "0" * 32)
    with pytest.raises(ModelTraceNotFoundError):
        store.load("trc_" + "0" * 32)
    with pytest.raises(ModelTraceNotFoundError):
        store.load_response("trc_" + "0" * 32)

    # Missing blob must raise on load(), while load_response() remains unaffected.
    with closing(sqlite3.connect(db_path)) as db, db:
        first_blob = db.execute("SELECT sha256 FROM blobs LIMIT 1").fetchone()[0]
        saved_blob = db.execute("SELECT data FROM blobs WHERE sha256=?", (first_blob,)).fetchone()[0]
        db.execute("DELETE FROM blobs WHERE sha256=?", (first_blob,))
    with pytest.raises(ValueError, match="incomplete model trace blobs"):
        store.load(third_id)
    assert store.load_response(third_id)["content"] == "reply-3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("INSERT INTO blobs (sha256, data) VALUES (?, ?)", (first_blob, saved_blob))

    # Cycle in base_id must raise instead of looping forever.
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE exchanges SET base_id=? WHERE id=?", (third_id, first_id))
    with pytest.raises(ValueError, match="cycle"):
        store.load(third_id)

    # Missing intermediate base exchange must raise.
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE exchanges SET base_id=NULL WHERE id=?", (first_id,))
        db.execute("DELETE FROM exchanges WHERE id=?", (second_id,))
    with pytest.raises(ValueError, match="incomplete model trace chain"):
        store.load(third_id)


def test_request_and_response_share_one_verified_extension(tmp_path):
    """Neither the response row nor compressed request blobs should duplicate opaque data."""
    path = tmp_path / "model_trace.sqlite"
    store = SqliteModelTraceStore(path)
    extra = {"vendor_field": [{"payload": "opaque" * 31000}], "other": "你好"}
    request = [{"role": "assistant", "content": None, **extra}]
    manifest = _manifest(request, None, 1)
    manifest["response"]["message_extensions"] = extra
    trace_id, ref = store.save(manifest)
    reader = SqliteModelTraceStore(path, create=False)
    assert reader.load(trace_id) == manifest
    with closing(sqlite3.connect(path)) as db:
        assert json.loads(db.execute("SELECT response_json FROM exchanges").fetchone()[0])["message_extensions"] == ref
        message, = db.execute("SELECT data FROM blobs").fetchall()
        assert b"opaque" not in zlib.decompress(message[0])
    with closing(sqlite3.connect(tmp_path / "artifacts/extensions.sqlite")) as db, db:
        assert db.execute("SELECT sha256 FROM blobs").fetchall() == [(ref,)]
        db.execute("UPDATE blobs SET data=?", (zlib.compress(b"{}"),))
    with pytest.raises(ValueError, match="corrupt message extension"):
        reader.load_response(trace_id)

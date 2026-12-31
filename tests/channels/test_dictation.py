import asyncio
from base64 import b64decode
from contextlib import asynccontextmanager
import gzip
import json
import struct
from threading import Event
from uuid import UUID

from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
import pytest

from konden.channels import dictation
from konden.channels.web import create_app
from konden.config import write_json
from konden.llm.config import initial_connections, load_connections
from konden.media import doubao
from konden.paths import KondenHome

URL = "ws://localhost:8123/api/dictation"
ORIGIN = "http://localhost:8123"


def response(text, *, last=False, utterances=None):
    result = {"text": text}
    if utterances is not None:
        result["utterances"] = utterances
    body = gzip.compress(json.dumps({"result": result}).encode())
    return struct.pack(">BBBBiI", 0x11, 0x93 if last else 0x91, 0x11, 0, -2 if last else 1, len(body)) + body


class Cloud:
    def __init__(self):
        self.frames = []
        self.closed = Event()
        self.replies = asyncio.Queue()

    @asynccontextmanager
    async def connect(self, url, *, additional_headers, **options):
        assert url == "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel"
        self.headers = additional_headers
        try:
            yield self
        finally:
            self.closed.set()

    async def send(self, packet):
        self.frames.append(packet)
        if packet[1] == 0x20:
            self.replies.put_nowait(response("康", utterances=[{"words": [
                {"text": "康", "start_time": 100, "end_time": 240, "other": "private"},
            ]}]))
        if packet[1] == 0x22:
            self.replies.put_nowait(response(" Konden！", last=True))

    async def recv(self):
        return await self.replies.get()


@pytest.fixture
def service(tmp_path, monkeypatch):
    home = KondenHome(tmp_path)
    settings = initial_connections()
    settings["doubao-asr"]["api_key"] = "mock-key"
    write_json(home.connections_path, settings)
    cloud = Cloud()
    monkeypatch.setattr(doubao, "_DirectConnection", cloud.connect)
    client = TestClient(create_app(home, None, tmp_path), base_url=ORIGIN, client=("127.0.0.1", 4567))
    client.headers.update({"X-Konden": "1"})
    return client, cloud


def open_socket(client):
    return client.websocket_connect(URL, headers={"origin": ORIGIN}, subprotocols=["konden.dictation.v4"])


@pytest.mark.parametrize(("origin", "protocols"), [
    (None, [dictation.PROTOCOL]), ("null", [dictation.PROTOCOL]),
    ("http://localhost:8124", [dictation.PROTOCOL]), ("https://localhost:8123", [dictation.PROTOCOL]),
    ("http://evil.example", [dictation.PROTOCOL]), (ORIGIN, []),
])
def test_disallow_cross_origin_or_unmarked_handshake(service, origin, protocols):
    client, cloud = service
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(
        URL, headers={"origin": origin} if origin else {}, subprotocols=protocols,
    ):
        pytest.fail("未经授权不能建立听写连接")
    assert not cloud.frames


def test_old_connections_require_explicit_key_and_reject_history(service, tmp_path):
    client, cloud = service
    settings = initial_connections()
    del settings["doubao-asr"]
    path = KondenHome(tmp_path).connections_path
    write_json(path, settings)
    with open_socket(client) as browser:
        assert "语音识别" in browser.receive_json()["message"]
    write_json(path, {**settings, "doubao-asr": {"api_key": "mock-key"}})
    with open_socket(client) as browser:
        assert browser.receive_json() == {"type": "configured", "recent": False}
        browser.send_json({"dialog": [], "history": ["private"]})
        assert browser.receive_json()["type"] == "error"
    with open_socket(client) as browser:
        assert browser.receive_json() == {"type": "configured", "recent": False}
        browser.send_json({"dialog": [{"speaker": "user", "text": "鸟" * 500}, {"speaker": "bot", "text": "多"}]})
        assert browser.receive_json()["type"] == "error"
    with open_socket(client) as browser:
        browser.receive_json()
        browser.send_json({"dialog": [{"speaker": "system", "text": "private"}]})
        assert browser.receive_json()["type"] == "error"
    assert not cloud.frames


def test_external_connections_allow_status_but_never_write(tmp_path):
    path = tmp_path / "shared.json"
    write_json(path, initial_connections())
    original = path.read_bytes()
    home = KondenHome(tmp_path, connection_file=path)
    client = TestClient(create_app(home, None, tmp_path), base_url=ORIGIN, client=("127.0.0.1", 4567))
    client.headers.update({"X-Konden": "1", "Origin": ORIGIN})
    url = "/api/connections/doubao-asr"
    assert client.get("/api/connections").json()["readonly"] is True
    assert client.post(url, json={"api_key": "demo"}).status_code == 403
    assert path.read_bytes() == original


def test_local_settings_preserve_other_providers_and_apply_without_restart(service, tmp_path):
    client, cloud = service
    path = KondenHome(tmp_path).connections_path
    original = initial_connections()
    del original["doubao-asr"]
    write_json(path, original)
    url = "/api/connections/doubao-asr"
    client.headers.update({"X-Konden": "1", "Origin": ORIGIN})
    assert client.get("/api/connections").json() == {"providers": {"doubao-asr": {"configured": False}}, "readonly": False}
    saved = client.post(url, json={"api_key": " secret-for-test "})
    assert saved.json() == {"providers": {"doubao-asr": {"configured": True}}, "readonly": False}
    assert client.get("/api/connections").json() == saved.json()
    invalid = client.post(url, json={"api_key": "secret-for-test invalid"})
    assert invalid.status_code == 400 and "secret-for-test" not in invalid.text
    assert not cloud.closed.is_set()
    assert client.post("/api/dictation/test", json={}).json() == {"connected": True}
    assert cloud.headers["X-Api-Key"] == "secret-for-test" and not cloud.frames
    assert client.post(url, json={"remove": True}, headers={"origin": "http://other"}).status_code == 403
    assert client.post(url, json={"remove": True}).json()["providers"]["doubao-asr"]["configured"] is False
    assert load_connections(path) == {**original, "doubao-asr": {"api_key": ""}}


def test_full_revisions_and_tail_preserve_provider_text(service):
    client, cloud = service
    assert client.post("/api/dictation/settings", json={"recent": True}).is_success
    with open_socket(client) as browser:
        assert browser.receive_json() == {"type": "configured", "recent": True}
        dialog = [{"speaker": "bot", "text": "项目 Konden"}, {"speaker": "user", "text": "thinllm ASR"}]
        browser.send_json({"dialog": dialog})
        assert browser.receive_json() == {"type": "ready"}
        browser.send_bytes(bytes(6400))
        assert browser.receive_json() == {"type": "partial", "text": "康"}
        browser.send_bytes(b"\x10\x00")
        assert browser.receive_json() == {"type": "final", "text": " Konden！"}
    assert cloud.closed.wait(1)
    assert cloud.headers["X-Api-Key"] == "mock-key"
    assert cloud.headers["X-Api-Resource-Id"] == "volc.seedasr.sauc.duration"
    for name in ("X-Api-Request-Id", "X-Api-Connect-Id"):
        assert UUID(cloud.headers[name]).version == 4
    start, audio, tail = cloud.frames
    assert [packet[:4].hex() for packet in cloud.frames] == ["11101100", "11200100", "11220100"]
    for packet in cloud.frames:
        assert int.from_bytes(packet[4:8]) == len(packet) - 8
    body = json.loads(gzip.decompress(start[8:]))
    assert body["audio"] == {"format": "pcm", "codec": "raw", "bits": 16, "rate": 16000, "channel": 1}
    assert body["request"]["model_name"] == "bigmodel"
    assert "show_utterances" not in body["request"]
    assert json.loads(body["request"]["corpus"]["context"]) == {
        "context_type": "dialog_ctx", "context_data": dialog,
        "hotwords": [{"word": "Konden"}, {"word": "ASR"}, {"word": "thinllm"}],
    }
    assert gzip.decompress(audio[8:]) == bytes(6400)
    assert gzip.decompress(tail[8:]) == b"\x10\x00"


@pytest.mark.parametrize("bad", [None, b"x", bytes(6402)])
def test_cancel_or_bad_pcm_closes_cloud_without_sending_tail(service, bad):
    client, cloud = service
    with open_socket(client) as browser:
        browser.receive_json()
        browser.send_json({"dialog": []})
        assert browser.receive_json() == {"type": "ready"}
        if bad is not None:
            browser.send_bytes(bad)
            assert browser.receive_json()["type"] == "error"
        else:
            browser.close()
        assert cloud.closed.wait(2)
    start, = cloud.frames
    request = json.loads(gzip.decompress(start[8:]))["request"]
    assert json.loads(request["corpus"]["context"]) == {"hotwords": [{"word": "Konden"}]}


def test_malformed_and_error_responses_never_expose_provider_payload():
    for packet in (response(["mock-key"]), response("hello")[:-1], b"\x11\xf0\x10\0mock-key", "mock-key"):
        with pytest.raises(doubao.RecognitionError) as error:
            doubao.transcript(packet)
        assert "mock-key" not in str(error.value)


def test_disabled_context_rejects_dialog_and_old_protocol(service):
    client, cloud = service
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(
        URL, headers={"origin": ORIGIN}, subprotocols=["konden.dictation.v3"],
    ):
        pytest.fail("旧页面不能发送草稿")
    with open_socket(client) as browser:
        browser.receive_json()
        browser.send_json({"dialog": [{"speaker": "user", "text": "未发送草稿"}]})
        assert browser.receive_json()["type"] == "error"
    assert not cloud.frames


@pytest.mark.parametrize("hotwords", [["字" * 59, "ab"], [1], "Konden", None])
def test_invalid_hotwords_preserve_saved_preferences(service, hotwords):
    client, _ = service
    url = "/api/dictation/settings"
    assert client.post(url, json={"hotwords": ["原词"]}).is_success
    assert client.post(url, json={"hotwords": hotwords}).status_code == 422
    assert client.get(url).json() == {"model": "", "smart": False, "recent": False, "hotwords": ["原词"]}


def test_cleared_hotwords_survive_new_app_and_omit_hints(service, tmp_path):
    client, cloud = service
    url = "/api/dictation/settings"
    assert client.post(url, json={"hotwords": []}).is_success
    client = TestClient(create_app(KondenHome(tmp_path), None, tmp_path), base_url=ORIGIN)
    assert client.get(url, headers={"X-Konden": "1"}).json() == {"model": "", "smart": False, "recent": False, "hotwords": []}
    with open_socket(client) as browser:
        browser.receive_json()
        browser.send_json({"dialog": []})
        assert browser.receive_json() == {"type": "ready"}
        browser.send_bytes(b"")
        assert browser.receive_json()["type"] == "final"
    start, _ = cloud.frames
    assert "corpus" not in json.loads(gzip.decompress(start[8:]))["request"]


def test_full_fixed_budget_still_leaves_room_for_recent_dialog(service):
    client, cloud = service
    word = "🌱" * 57
    url = "/api/dictation/settings"
    assert client.post(url, json={"hotwords": [" ASR ", "asr", "  ", word]}).is_success
    assert client.post(url, json={"recent": True}).json() == {"model": "", "smart": False, "recent": True, "hotwords": ["ASR", word]}
    dialog = [{"speaker": "bot", "text": "字" * 497 + "ABC"}]
    with open_socket(client) as browser:
        browser.receive_json()
        browser.send_json({"dialog": dialog})
        assert browser.receive_json() == {"type": "ready"}
        browser.send_bytes(b"")
        assert browser.receive_json()["type"] == "final"
    start, _ = cloud.frames
    request = json.loads(gzip.decompress(start[8:]))["request"]
    context = json.loads(request["corpus"]["context"])
    assert context["hotwords"] == [{"word": "ASR"}, {"word": word}]
    assert context["context_data"] == [{"speaker": "bot", "text": "字" * 17 + "ABC"}]


def test_recent_terms_supplement_fixed_words_without_repeating_them():
    dialog = [{"speaker": "bot", "text": "oldterm " + "字" * 450},
              {"speaker": "user", "text": "konden ASR asr thinllm 「火山引擎」 ChatGPT"}]
    request = json.loads(gzip.decompress(doubao.start_frame(dialog, ["ASR", "项目"])[8:]))["request"]
    context = json.loads(request["corpus"]["context"])
    assert [item["word"] for item in context["hotwords"]] == ["ASR", "项目", "ChatGPT", "火山引擎", "thinllm"]
    older, latest = context["context_data"]
    assert latest == dialog[-1]
    assert older["speaker"] == "bot" and set(older["text"]) == {"字"}
    assert sum(len(t["text"]) for t in context["context_data"]) + sum(len(h["word"]) for h in context["hotwords"]) == 80


SETTINGS = "/api/dictation/settings"
TRANSCRIPTION = "conversation.item.input_audio_transcription."


class RealtimeCloud:
    def __init__(self):
        self.sessions = []
        self.created = "session.created"
        self.tail = []

    @asynccontextmanager
    async def connect(self, url, *, additional_headers, **options):
        assert url == "wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime"
        assert additional_headers == {"X-Api-Key": "mock-key"}
        assert options["proxy"] is None
        self.replies = asyncio.Queue()
        self.sessions.append([])
        yield self

    async def send(self, packet):
        assert isinstance(packet, str)
        event = json.loads(packet)
        self.sessions[-1].append(event)
        if event["type"] == "session.create":
            self.replies.put_nowait({"type": self.created, "error": {"message": "mock-key"}})
        elif event["type"] == "session.close":
            for reply in self.tail:
                self.replies.put_nowait(reply)
            self.replies.put_nowait({"type": "session.closed"})
        elif len(self.sessions[-1]) == 2:
            for item in ("one", "two"):
                self.replies.put_nowait({"type": "input_audio_buffer.speech_started", "item_id": item})
            self.replies.put_nowait({"type": TRANSCRIPTION + "partial", "item_id": "one", "partial_transcript": "草"})
            self.replies.put_nowait({"type": TRANSCRIPTION + "completed", "item_id": "two", "transcript": "第二句。"})

    async def recv(self):
        return json.dumps(await self.replies.get())


@pytest.fixture
def realtime(service, monkeypatch):
    client, _ = service
    client.headers.update({"Origin": ORIGIN})
    cloud = RealtimeCloud()
    monkeypatch.setattr(doubao, "_DirectConnection", cloud.connect)
    return client, cloud


def test_saved_model_drives_probe_and_next_dictation_after_restart(realtime, tmp_path):
    client, cloud = realtime
    old = {"recent": False, "hotwords": ["固定词"]}
    write_json(tmp_path / "dictation.json", old)
    assert client.get(SETTINGS).json() == {**old, "smart": False, "model": ""}
    model = "future-asr-42.9-preview"
    assert client.post(SETTINGS, json={"model": f" {model} "}).json() == {**old, "smart": False, "model": model}
    for bad in ({"model": "x\ny"}, {"model": "a" * 257}, {"model": None}, {"model": "x", "url": "ws://other"}):
        assert client.post(SETTINGS, json=bad).status_code == 422
    assert client.post(SETTINGS, json={"recent": True}).is_success
    assert client.post("/api/dictation/test", json={}).json() == {"connected": True}
    create, close = cloud.sessions[0]
    assert [create["type"], close["type"]] == ["session.create", "session.close"]
    assert create["session"]["audio"]["input"]["transcription"]["model"] == model
    assert "context" not in create["extension"]["request"]
    assert "keywords" not in create["session"]["audio"]["input"]["transcription"]

    client = TestClient(create_app(KondenHome(tmp_path), None, tmp_path), base_url=ORIGIN)
    cloud.tail = [{"type": TRANSCRIPTION + "completed", "item_id": "one", "transcript": "第一句。",
                   "words": [{"text": ":"}, {"text": " "}]}]
    with open_socket(client) as browser:
        assert browser.receive_json()["recent"] is True
        browser.send_json({"dialog": [{"speaker": "bot", "text": "项目"}, {"speaker": "user", "text": "Demo"}]})
        assert browser.receive_json() == {"type": "ready"}
        browser.send_bytes(bytes(6400))
        assert browser.receive_json()["text"] == "草"
        assert browser.receive_json()["text"] == "草第二句。"
        browser.send_bytes(b"\x10\0")
        update = browser.receive_json()
        assert update == {"type": "partial", "text": "第一句。第二句。"}
        assert browser.receive_json() == {**update, "type": "final"}
    frames = cloud.sessions[1]
    assert len({event["event_id"] for event in frames}) == len(frames)
    assert [event["type"] for event in frames] == ["session.create", *["input_audio_buffer.append"] * 3, "session.close"]
    assert b"".join(b64decode(frame["audio"]) for frame in frames[1:-1]) == bytes(6400) + b"\x10\0"
    assert frames[0]["session"]["audio"]["input"] == {
        "format": {"type": "pcm", "rate": 16000},
        "transcription": {"model": model, "keywords": ["固定词", "Demo"], "delay": "high"},
        "turn_detection": {"type": "server_vad", "silence_duration_ms": 800},
    }
    assert frames[0]["extension"]["request"] == {
        "noise_suppression": 1,
        "context": [{"role": "assistant", "content": [{"type": "text", "text": "项目"}]},
                    {"role": "user", "content": [{"type": "input_text", "text": "Demo"}]}],
    }


def test_rejected_model_never_becomes_ready_or_falls_back_and_can_be_replaced(realtime):
    client, cloud = realtime
    assert client.post(SETTINGS, json={"model": "unsupported"}).is_success
    cloud.created = "error"
    probe = client.post("/api/dictation/test", json={})
    assert probe.status_code == 400 and "mock-key" not in probe.text
    cloud.created = "session.failed"
    with open_socket(client) as browser:
        browser.receive_json()
        browser.send_json({"dialog": []})
        error = browser.receive_json()
        assert error["type"] == "error" and "模型 ID" in error["message"] and "mock-key" not in error["message"]
    assert client.get(SETTINGS).json()["model"] == "unsupported"
    assert client.post(SETTINGS, json={"model": "replacement"}).is_success
    cloud.created = "session.created"
    with open_socket(client) as browser:
        browser.receive_json()
        browser.send_json({"dialog": []})
        assert browser.receive_json()["type"] == "ready"
        browser.send_bytes(b"")
        assert browser.receive_json() == {"type": "final", "text": ""}
    assert [s[0]["session"]["audio"]["input"]["transcription"]["model"] for s in cloud.sessions] == [
        "unsupported", "unsupported", "replacement",
    ]


def test_incomplete_realtime_tail_cannot_finalize_provisional_text(realtime):
    client, _ = realtime
    assert client.post(SETTINGS, json={"model": "test"}).is_success
    with open_socket(client) as browser:
        browser.receive_json()
        browser.send_json({"dialog": []})
        browser.receive_json()
        browser.send_bytes(bytes(6400))
        browser.receive_json()
        browser.receive_json()
        browser.send_bytes(b"")
        assert browser.receive_json()["type"] == "error"


@pytest.mark.parametrize("edited", [True, False])
def test_smart_edit_replaces_multiple_originals_and_never_sends_unedited_tail(realtime, edited):
    client, cloud = realtime
    assert client.post(SETTINGS, json={"smart": True}).status_code == 400
    client.post(SETTINGS, json={"model": "smart-model"})
    assert client.post(SETTINGS, json={"smart": True}).json()["smart"]
    assert client.post("/api/dictation/test", json={}).is_success
    cloud.tail = [{"type": TRANSCRIPTION + "completed", "item_id": "one", "transcript": "第一句。"}]
    if edited:
        cloud.tail.append({"type": "conversation.transcript_edit.completed",
                           "source_item_ids": ["one", "two"], "text": "合并稿。"})
    with open_socket(client) as browser:
        browser.receive_json()
        browser.send_json({"dialog": []})
        assert browser.receive_json()["type"] == "ready"
        browser.send_bytes(bytes(6400))
        assert browser.receive_json()["text"] == "草"
        assert browser.receive_json()["text"] == "草第二句。"
        browser.send_bytes(b"")
        assert browser.receive_json()["text"] == "第一句。第二句。"
        if edited:
            assert browser.receive_json() == {"type": "partial", "text": "合并稿。"}
            assert browser.receive_json() == {"type": "final", "text": "合并稿。"}
        else:
            assert browser.receive_json()["type"] == "error"
    assert all(s[0]["extension"]["request"] == {"noise_suppression": 1, "mode": "smart"} for s in cloud.sessions)
    assert not client.post(SETTINGS, json={"model": ""}).json()["smart"]

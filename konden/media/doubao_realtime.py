"""豆包 Realtime 标准转写。按语音段归并修订，session.closed 才结束整次听写。"""
import asyncio
from base64 import b64encode
from dataclasses import dataclass, field
import json
import math
from uuid import uuid4

from konden.media.doubao import RecognitionError, hints

_TRANSCRIPTION = "conversation.item.input_audio_transcription."
_INVALID = "豆包返回的识别数据格式异常。"


def _event(packet: str | bytes) -> dict:
    if not isinstance(packet, str):
        raise RecognitionError(_INVALID)
    try:
        event = json.loads(packet)
    except (ValueError, RecursionError) as error:
        raise RecognitionError(_INVALID) from error
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise RecognitionError(_INVALID)
    if event["type"] in ("error", "session.failed", _TRANSCRIPTION + "failed"):
        raise RecognitionError("豆包识别请求失败，请检查语音识别模型 ID、服务权限和音频输入。")
    return event


def _words(words: list) -> list[dict]:
    if not isinstance(words, list):
        raise RecognitionError(_INVALID)
    result = []
    for word in words:
        match word:
            case {"text": str(text), "start_ms": start, "end_ms": end} if (
                type(start) in (int, float) and type(end) in (int, float)
                and -math.inf < start <= end < math.inf
            ):
                result.append({"text": text, "start": start, "end": end})
            case _:
                raise RecognitionError(_INVALID)
    return result


@dataclass
class _Segment:
    text: str = ""
    words: list[dict] = field(default_factory=list)
    completed: bool = False


class Realtime:
    def __init__(self, cloud, model: str):
        self.cloud = cloud
        self.model = model
        self.segments: dict[str, _Segment] = {}

    async def _send(self, kind: str, **body):
        await self.cloud.send(json.dumps({"type": kind, "event_id": str(uuid4()), **body}, ensure_ascii=False))

    async def start(self, dialog: list[dict[str, str]], hotwords: list[str]):
        terms, recent = hints(dialog, hotwords)
        transcription = {"model": self.model, "delay": "high"}
        if terms:
            transcription["keywords"] = terms
        request = {"mode": "transcribe", "show_words_timestamps": True}
        if recent:
            request["context"] = [{
                "role": "user" if turn["speaker"] == "user" else "assistant",
                "content": [{"type": "input_text" if turn["speaker"] == "user" else "text", "text": turn["text"]}],
            } for turn in recent]
        session = {"type": "transcription", "audio": {"input": {
            "format": {"type": "pcm", "rate": 16000},
            "transcription": transcription,
            "turn_detection": {"type": "server_vad", "silence_duration_ms": 800},
        }}}
        await self._send("session.create", session=session, extension={"request": request})
        async with asyncio.timeout(8):
            if _event(await self.cloud.recv())["type"] != "session.created":
                raise RecognitionError("豆包未确认识别会话，请检查语音识别模型 ID 和服务权限。")

    async def probe(self):
        # Check the configured model without sending audio, hotwords or dialog.
        await self.start([], [])
        async with asyncio.timeout(10):
            await self.audio(b"", last=True)
            while True:
                result = self.transcript(await self.cloud.recv())
                if result and result[2]:
                    return

    async def audio(self, data: bytes, *, last: bool):
        # Browser packets are 200 ms; keep each upstream append at most 100 ms.
        for offset in range(0, len(data), 3200):
            await self._send("input_audio_buffer.append", audio=b64encode(data[offset:offset + 3200]).decode())
        if last:
            await self._send("session.close")

    def transcript(self, packet: str | bytes) -> tuple[str, list[dict], bool] | None:
        event = _event(packet)
        kind = event["type"]
        final = kind == "session.closed"
        if final:
            if any(not segment.completed for segment in self.segments.values()):
                raise RecognitionError("豆包未返回完整识别结果，请重试。")
        else:
            if kind not in ("input_audio_buffer.speech_started", "input_audio_buffer.committed",
                            _TRANSCRIPTION + "partial", _TRANSCRIPTION + "completed"):
                return None
            item = event.get("item_id")
            if not isinstance(item, str) or not item:
                raise RecognitionError(_INVALID)
            # VAD starts arrive in speech order, even when results finish out of order.
            segment = self.segments.setdefault(item, _Segment())
            if segment.completed or not kind.startswith(_TRANSCRIPTION):
                return None
            completed = kind == _TRANSCRIPTION + "completed"
            text = event.get("transcript" if completed else "partial_transcript")
            if not isinstance(text, str):
                raise RecognitionError(_INVALID)
            segment.text = text
            segment.words = _words(event.get("words", []))
            segment.completed = completed
        text = "".join(segment.text for segment in self.segments.values())
        words = [word for segment in self.segments.values() for word in segment.words]
        return text, words, final

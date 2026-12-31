"""豆包 Realtime 听写。按语音段归并原稿与整理稿，session.closed 才结束整次听写。"""
import asyncio
from base64 import b64encode
from dataclasses import dataclass
import json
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


@dataclass
class _Segment:
    text: str = ""
    edited: bool = False
    completed: bool = False


class Realtime:
    def __init__(self, cloud, model: str, *, smart: bool):
        self.cloud = cloud
        self.model = model
        self.smart = smart
        self.segments: dict[str, _Segment] = {}

    async def _send(self, kind: str, **body):
        await self.cloud.send(json.dumps({"type": kind, "event_id": str(uuid4()), **body}, ensure_ascii=False))

    async def start(self, dialog: list[dict[str, str]], hotwords: list[str]):
        terms, recent = hints(dialog, hotwords)
        transcription = {"model": self.model, "delay": "high"}
        if terms:
            transcription["keywords"] = terms
        request = {"noise_suppression": 1}
        if self.smart:
            request["mode"] = "smart"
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
                if result and result[1]:
                    return

    async def audio(self, data: bytes, *, last: bool):
        # Browser packets are 200 ms; keep each upstream append at most 100 ms.
        for offset in range(0, len(data), 3200):
            await self._send("input_audio_buffer.append", audio=b64encode(data[offset:offset + 3200]).decode())
        if last:
            await self._send("session.close")

    def transcript(self, packet: str | bytes) -> tuple[str, bool] | None:
        event = _event(packet)
        kind = event["type"]
        final = kind == "session.closed"
        if final:
            if any(not seg.completed or (self.smart and not seg.edited) for seg in self.segments.values()):
                raise RecognitionError("豆包未返回完整识别结果，请重试。")
        elif self.smart and kind == "conversation.transcript_edit.completed":
            items = event.get("source_item_ids")
            text = event.get("text")
            if (not isinstance(text, str) or not isinstance(items, list) or not items
                    or not all(isinstance(i, str) and i in self.segments for i in items)):
                raise RecognitionError(_INVALID)
            # Each window replaces one or more originals at their position in speech order.
            for i in items:
                self.segments[i].text = ""
                self.segments[i].edited = True
            self.segments[items[0]].text = text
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
            if not segment.edited:
                segment.text = text
            segment.completed = completed
        text = "".join(segment.text for segment in self.segments.values())
        return text, final

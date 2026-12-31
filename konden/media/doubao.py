"""豆包语音连接、共用提示与 SAUC 二进制协议。"""
import gzip
import json
from pathlib import Path
import re
import struct
import uuid
import zlib

from websockets.asyncio.client import connect

from konden.llm.config import load_connections, valid_api_key

REALTIME_URL = "wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime"
URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel"
FRAME_BYTES = 6400  # 200 ms × 16 kHz × 2 bytes


class RecognitionError(Exception):
    pass


def saved_key(path: Path) -> str:
    return load_connections(path).get("doubao-asr", {}).get("api_key", "").strip()


def api_key(path: Path) -> str:
    try:
        key = saved_key(path)
    except (FileNotFoundError, ValueError) as error:
        raise RecognitionError("请检查 connections.json 中的豆包语音配置。") from error
    if not valid_api_key(key):
        raise RecognitionError("请在「设置 → 供应商连接 → 豆包语音识别」配置豆包 API Key。")
    return key


class _DirectConnection(connect):
    # Redirects can forward the custom X-Api-Key header to a different host.
    def process_redirect(self, exc: Exception) -> Exception:
        return exc


def connection(key: str, model: str):
    headers = {"X-Api-Key": key}
    if not model:
        headers.update({
            "X-Api-Resource-Id": "volc.seedasr.sauc.duration",
            "X-Api-Request-Id": str(uuid.uuid4()),
            "X-Api-Connect-Id": str(uuid.uuid4()),
        })
    return _DirectConnection(REALTIME_URL if model else URL, additional_headers=headers, open_timeout=8,
                             close_timeout=2, compression=None, proxy=None)


def _frame(kind: int, encoding: int, data: bytes) -> bytes:
    payload = gzip.compress(data, compresslevel=1)
    return bytes((0x11, kind, encoding, 0)) + struct.pack(">I", len(payload)) + payload


_TERM = re.compile(r"(?<![a-zA-Z0-9_-])[a-zA-Z][a-zA-Z0-9_-]{1,19}(?![a-zA-Z0-9_-])|《[一-龥]{2,8}》|「[一-龥]{2,8}」")


def hints(dialog: list[dict[str, str]], hotwords: list[str]) -> tuple[list[str], list[dict[str, str]]]:
    # Fixed words may exceed the usual 28-character term budget, but leave at least 20 for dialog.
    terms = {word.lower(): word for word in hotwords}
    term_size = sum(map(len, hotwords))
    for turn in reversed(dialog):
        for match in reversed(_TERM.findall(turn["text"])):
            word = match.strip("《》「」")
            if len(terms) - len(hotwords) < 5 and term_size + len(word) <= 28 and word.lower() not in terms:
                terms[word.lower()] = word
                term_size += len(word)
    recent = []
    remaining = 80 - term_size
    for turn in reversed(dialog):
        text = turn["text"][-remaining:]
        recent.append({**turn, "text": text})
        remaining -= len(text)
        if not remaining:
            break
    return list(terms.values()), recent[::-1]


def start_frame(dialog: list[dict[str, str]], hotwords: list[str]) -> bytes:
    request = {"model_name": "bigmodel", "result_type": "full", "show_utterances": True}
    terms, recent = hints(dialog, hotwords)
    context: dict = {}
    if terms:
        context["hotwords"] = [{"word": word} for word in terms]
    if recent:
        context.update(context_type="dialog_ctx", context_data=recent)
    if context:
        request["corpus"] = {"context": json.dumps(context, ensure_ascii=False)}
    body = {
        "user": {"uid": "konden"},
        "audio": {"format": "pcm", "codec": "raw", "rate": 16000, "bits": 16, "channel": 1},
        "request": request,
    }
    return _frame(0x10, 0x11, json.dumps(body, ensure_ascii=False).encode())


def audio_frame(data: bytes, *, last: bool) -> bytes:
    return _frame(0x22 if last else 0x20, 0x01, data)


def transcript(packet: bytes | str) -> tuple[str, list[dict], bool]:
    invalid = RecognitionError("豆包返回的识别数据格式异常。")
    if not isinstance(packet, bytes) or len(packet) < 8 or packet[0] != 0x11:
        raise invalid
    if packet[1] >> 4 == 0xF:
        raise RecognitionError("豆包拒绝了识别请求，请检查密钥、服务权限和音频输入。")
    if packet[1] not in range(0x90, 0x94) or packet[2] not in (0x10, 0x11):
        raise invalid
    offset = 8 if packet[1] & 1 else 4
    payload = packet[offset + 4:]
    if not payload or int.from_bytes(packet[offset:offset + 4]) != len(payload):
        raise invalid
    try:
        if packet[2] & 1:
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            payload = decoder.decompress(payload, 1024 * 1024)
            if not decoder.eof or decoder.unused_data:
                raise invalid
        body = json.loads(payload)
    except (zlib.error, ValueError) as error:
        raise invalid from error
    if not isinstance(body, dict):
        raise invalid
    result = body.get("result", {})
    if not isinstance(result, dict) or not isinstance(result.get("text", ""), str):
        raise invalid
    utterances = result.get("utterances", [])
    if not isinstance(utterances, list):
        raise invalid
    words = []
    for utterance in utterances:
        if not isinstance(utterance, dict) or not isinstance(utterance.get("words", []), list):
            raise invalid
        for word in utterance.get("words", []):
            match word:
                case {"text": str(text), "start_time": start, "end_time": end} if (
                    type(start) is int and type(end) is int and start <= end
                ):
                    words.append({"text": text, "start": start, "end": end})
                case _:
                    raise invalid
    return result.get("text", ""), words, bool(packet[1] & 2)


class Sauc:
    def __init__(self, cloud):
        self.cloud = cloud

    async def start(self, dialog: list[dict[str, str]], hotwords: list[str]):
        await self.cloud.send(start_frame(dialog, hotwords))

    async def audio(self, data: bytes, *, last: bool):
        await self.cloud.send(audio_frame(data, last=last))

    transcript = staticmethod(transcript)

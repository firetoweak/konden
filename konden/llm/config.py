"""模型标识与个人连接文件的外部边界。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
from urllib.parse import urlsplit

from konden.llm.api import LLMAuthenticationError
from konden.paths import KondenHome
from thinllm import PROVIDERS, Endpoint, MissingProviderSetting, resolve_endpoint


@dataclass(frozen=True, slots=True)
class ModelConfig:
    model: str
    compact_threshold_tokens: int
    reasoning_effort: str | None = None

    def __post_init__(self):
        if type(self.model) is not str:
            raise ValueError("model 必须是字符串")
        provider, _, name = self.model.partition("/")
        if self.model != self.model.strip() or provider not in PROVIDERS or not name.strip():
            raise ValueError("model 必须形如 <provider>/<model>，provider 为 " + "、".join(PROVIDERS))
        if type(self.compact_threshold_tokens) is not int or self.compact_threshold_tokens <= 0:
            raise ValueError("compact_threshold_tokens 必须是大于 0 的整数")
        if (self.reasoning_effort is not None
                and (type(self.reasoning_effort) is not str or not self.reasoning_effort
                     or self.reasoning_effort != self.reasoning_effort.strip())):
            raise ValueError("reasoning_effort 必须是供应商提供的非空档位")

    def to_dict(self) -> dict:
        data = asdict(self)
        if self.reasoning_effort is None:
            del data["reasoning_effort"]
        return data

    @classmethod
    def from_dict(cls, data: object) -> ModelConfig:
        required = {"model", "compact_threshold_tokens"}
        if type(data) is not dict or not required <= set(data) or set(data) - required - {"reasoning_effort"}:
            raise ValueError("候选模型字段必须是 model/compact_threshold_tokens，可选 reasoning_effort")
        return cls(**data)


def provider_states(connections: dict) -> list[dict]:
    result = []
    for name, provider in PROVIDERS.items():
        missing = None
        try:
            resolve_endpoint(name + "/probe", connections[name])
        except MissingProviderSetting as error:
            missing = error.setting
        result.append({"provider": name, "configured": missing is None,
                       "missing": missing, "local": provider.base_url is None})
    return result


def valid_api_key(key: str) -> bool:
    return bool(key) and key.isascii() and key.isprintable() and " " not in key


def initial_connections() -> dict:
    defaults = {"vllm": "http://127.0.0.1:8000/v1", "ollama": "http://127.0.0.1:11434/v1"}
    connections = {"doubao-asr": {"api_key": ""}}
    for name, provider in PROVIDERS.items():
        if provider.uses_chatgpt_auth:
            connections[name] = {"auth_file": ""}
        elif provider.base_url is None:
            connections[name] = {"api_key": "", "base_url": defaults[name]}
        else:
            connections[name] = {"api_key": ""}
    return connections


def parse_connections(data: object) -> dict[str, dict[str, str]]:
    if type(data) is not dict or set(data) - {"doubao-asr"} != set(PROVIDERS):
        raise ValueError("connections.json 必须包含全部内置供应商")
    if "doubao-asr" in data:
        speech = data["doubao-asr"]
        if type(speech) is not dict or set(speech) != {"api_key"} or type(speech["api_key"]) is not str:
            raise ValueError("doubao-asr 连接只接受字符串 api_key")
    for name, provider in PROVIDERS.items():
        connection = data[name]
        fields = ({"auth_file"} if provider.uses_chatgpt_auth else
                  {"api_key"} if provider.base_url is not None else {"api_key", "base_url"})
        if type(connection) is not dict or set(connection) != fields:
            raise ValueError(f"{name} 连接字段必须是 {'/'.join(sorted(fields))}")
        if any(type(value) is not str for value in connection.values()):
            raise ValueError(f"{name} 连接设置必须是字符串")
        if provider.base_url is None and connection["base_url"].strip():
            address = urlsplit(connection["base_url"].strip())
            if address.scheme not in ("http", "https") or not address.hostname or address.query or address.fragment:
                raise ValueError(f"{name} base_url 必须是 HTTP(S) 服务地址")
    return data


def load_connections(path: Path) -> dict[str, dict[str, str]]:
    return parse_connections(json.loads(path.read_text(encoding="utf-8")))


def load_endpoint(model: ModelConfig, path: Path | None = None) -> Endpoint:
    name = model.model.partition("/")[0]
    connections = load_connections(KondenHome.default().connections_path if path is None else path)
    try:
        return resolve_endpoint(model.model, connections[name])
    except MissingProviderSetting as error:
        raise LLMAuthenticationError(f"请在 connections.json 中设置 {name}.{error.setting}") from error

"""供应商连接的编辑和可公开状态。"""
from urllib.parse import urlsplit

from konden.config import write_json
from konden.llm.config import (
    load_connections,
    parse_connections,
    provider_states,
    valid_api_key,
)
from konden.paths import KondenHome
from thinllm import PROVIDERS


class ConnectionInputError(ValueError):
    pass


def _address(value: str) -> str:
    address = urlsplit(value)
    if (address.scheme not in ("http", "https") or not address.hostname
            or address.username is not None or address.query or address.fragment
            or address.port == 0 or any(c.isspace() for c in value) or "\\" in value):
        raise ValueError("无效的服务地址")
    return value


def _replacement(body: object, local: bool) -> dict:
    if isinstance(body, dict) and len(body) == 1 and body.get("remove") is True:
        return {"api_key": "", "base_url": ""} if local else {"api_key": ""}
    fields = {"api_key", "base_url"} if local else {"api_key"}
    if (not isinstance(body, dict) or set(body) != fields
            or not all(isinstance(v, str) for v in body.values())):
        raise ConnectionInputError("请检查连接配置格式。")
    key = body["api_key"].strip()
    if (key or not local) and not valid_api_key(key):
        raise ConnectionInputError("请输入有效的 API Key，不能包含空格或换行。")
    if not local:
        return {"api_key": key}
    try:
        return {"base_url": _address(body["base_url"].strip()), "api_key": key}
    except ValueError as error:
        raise ConnectionInputError("请填写有效的 HTTP(S) 服务地址，不含账号、密码或查询参数。") from error


def save_connection(home: KondenHome, managed: bool, name: str, body: object) -> dict:
    provider = PROVIDERS.get(name)
    if name != "doubao-asr" and (not managed or not provider or provider.uses_chatgpt_auth):
        raise ConnectionInputError("不支持此供应商的密钥配置。")
    data = load_connections(home.connections_path)
    data[name] = _replacement(body, provider is not None and provider.base_url is None)
    write_json(home.connections_path, parse_connections(data))
    return connection_settings(home, managed)


def connection_settings(home: KondenHome, managed: bool) -> dict:
    data = load_connections(home.connections_path)
    speech = data.get("doubao-asr", {}).get("api_key", "").strip()
    providers = {}
    if managed:
        for state in provider_states(data):
            name = state["provider"]
            providers[name] = {"configured": state["configured"], "chatgpt": PROVIDERS[name].uses_chatgpt_auth}
            if state["local"]:
                entry = data[name]
                url = entry["base_url"].strip()
                providers[name].update(base_url=url if urlsplit(url).username is None else "",
                                       has_key=bool(entry["api_key"].strip()))
    providers["doubao-asr"] = {"configured": valid_api_key(speech)}
    return {"providers": providers, "readonly": home.connection_file is not None}

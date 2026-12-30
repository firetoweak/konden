"""Resolve stable ACP categories against each session's actual option IDs."""
from __future__ import annotations

from konden.external_execution.connection import AcpConnection, parse
from konden.external_execution.protocol import (
    AcpProtocolError,
    AcpRequestError,
    ChoiceGroup,
    SelectOption,
    SessionOptions,
)


class UnsupportedOption(ValueError):
    pass


def choices(session: SessionOptions) -> dict:
    fields = {}
    for raw in session.configOptions or []:
        category = raw.get("category")
        if category not in ("model", "thought_level", "speed", "mode") or raw.get("type") != "select":
            continue
        option = parse(SelectOption, raw)
        values = [v.model_dump() for item in option.options
                  for v in (item.options if isinstance(item, ChoiceGroup) else [item])]
        if category in fields:
            raise AcpProtocolError(f"助手返回了重复选项：{category}")
        fields[category] = {"id": option.id, "current": option.currentValue, "values": values}
    if session.modes and "mode" not in fields:
        fields["mode"] = {"id": None, "current": session.modes.currentModeId,
                          "values": [{"value": m.id, "name": m.name} for m in session.modes.availableModes]}
    return fields


async def configure(client: AcpConnection, session_id: str, session: SessionOptions, preferences: dict[str, str]) -> dict:
    fields = choices(session)
    # Changing model can replace the entire option list, including dependent IDs.
    for category in ("model", "thought_level", "speed", "mode"):
        if category not in preferences:
            continue
        value = preferences[category]
        field = fields.get(category)
        if (field is None and category != "mode") or (field and not any(v["value"] == value for v in field["values"])):
            raise UnsupportedOption(f"助手当前不支持 {category} 选项「{value}」，请重新选择。")
        try:
            if category == "mode" and (not field or field["id"] is None):
                await client.call("session/set_mode", {"sessionId": session_id, "modeId": value})
                if field:
                    field["current"] = value
            elif field["current"] != value:
                result = await client.call("session/set_config_option", {
                    "sessionId": session_id, "configId": field["id"], "value": value})
                updated = parse(SessionOptions, result)
                if updated.modes is None:
                    updated.modes = session.modes
                fields = choices(updated)
        except AcpRequestError as error:
            if error.code not in (-32602, -32601):
                raise
            raise UnsupportedOption(f"助手拒绝了 {category} 选项「{value}」。") from error
    for category, value in preferences.items():
        if category == "mode" and category not in fields:
            continue
        if fields.get(category, {}).get("current") != value:
            raise UnsupportedOption(f"助手未应用 {category} 选项「{value}」。")
    return fields

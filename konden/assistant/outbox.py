"""PoC: a Bot's proactive message budget, derived only from its Journal."""
from __future__ import annotations

from datetime import datetime, timedelta
import os

from konden.assistant.agents import command_trigger
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.runtime import DomainFactCommitted, UserMessageReceived


def proactive(events, command_id: str) -> bool:
    return not isinstance(command_trigger(events, command_id).payload, UserMessageReceived)


def rejection(events, command_id: str, now: datetime) -> dict | None:
    if not proactive(events, command_id):
        return None
    daily = int(os.environ.get("KONDEN_PROACTIVE_DAILY", "2"))
    start, end = map(int, os.environ.get("KONDEN_QUIET_HOURS", "22-8").split("-"))
    if daily < 0 or not (0 <= start < 24 and 0 <= end < 24):
        raise ValueError("KONDEN_PROACTIVE_DAILY must be >= 0; KONDEN_QUIET_HOURS must use hours 0..23")
    sent = sum(
        proactive(events, event.delivery.delivery_id)
        for event in events
        if isinstance(event.payload, DomainFactCommitted)
        and event.payload.fact_type == USER_MESSAGE_SENT
        and event.delivery.source == "send_message"
        and event.occurred_at.astimezone(now.tzinfo).date() == now.date()
    )
    quiet = (start <= now.hour < end if start < end else now.hour >= start or now.hour < end) if start != end else False
    if sent < daily and not quiet:
        return None
    if daily == 0:
        return {"ok": False, "code": "PROACTIVE_LIMIT_REACHED",
                "error": "主动消息每日额度为 0，未发送。请并进用户下次来信时的汇报。"}
    available = now
    if sent >= daily:
        available = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if start != end:
        if start > end and available.hour >= start:
            available = (available + timedelta(days=1)).replace(hour=end, minute=0, second=0, microsecond=0)
        elif (start < end and start <= available.hour < end) or (start > end and available.hour < end):
            available = available.replace(hour=end, minute=0, second=0, microsecond=0)
    reason = f"今天的主动消息已达 {daily} 条" if sent >= daily else f"当前处于安静时段 {start}:00–{end}:00"
    return {"ok": False, "code": "PROACTIVE_LIMIT_REACHED" if sent >= daily else "QUIET_HOURS",
            "error": f"{reason}，未发送。可在本地时间 {available:%Y-%m-%d %H:%M} 后再发，或并进下一次汇报。"}

"""Project desktop collaboration from main-session observations."""

from konden.mcp.bundled import WORKSPACE_SERVER_ID
from konden.runtime import DomainFactCommitted

OBSERVATION = "workspace.observation"
TOOLSET = f"mcp:{WORKSPACE_SERVER_ID}"
_NOTICES = {
    "start": "实时协作已开启。操作和页面变化会主动通知你。要结束时用 workspace_realtime 设置 enabled=false。",
    "pause": "工作区感知已暂停，实时协作仍开启。停止依据此前的现场继续操作。",
    "stop": "实时协作已结束。停止依据此前的现场继续操作。",
    "voice": "这是用户说话时的现场，供理解接下来的语音使用。",
    "change": (
        "实时协作现场。可直接用 tab、elements 的 id 或 0..1000 归一化坐标操作，无需重复查看。"
        "需要短暂等待页面响应时在同一次 workspace_act 的 actions 中使用 wait，不要用 Shell 睡眠。"
        "操作后若只需等用户或页面后续更新，同批调用 workspace_act 和 rest（如需说明意图可同批 send_message）。"
        "纯回复用户且无需继续操作时，同批调用 send_message 和 rest。无需行动时直接 rest。"
    ),
}


def kind_of(payload):
    if isinstance(payload, DomainFactCommitted) and payload.fact_type == OBSERVATION:
        return payload.data.get("kind")
    return None


def latest(events):
    return next((kind for event in reversed(events) if (kind := kind_of(event.payload))), "stop")


async def publish(host, identity, delivery_id, kind, scene, artifact_refs=()):
    await host.fact(
        identity, OBSERVATION, {"kind": kind, "notice": _NOTICES[kind], "scene": scene},
        artifact_refs=artifact_refs, source=OBSERVATION, delivery_id=delivery_id,
        requests_decision=kind == "change",
    )

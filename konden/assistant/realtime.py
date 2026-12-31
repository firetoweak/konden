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
        "实时协作现场。按当前任务决定是否操作。可直接用 tab 和 elements 的 id 操作，无需再查看。"
        "若操作后只等用户，请同批调用 workspace_act 和 rest。如需表达意图，可同批 send_message。"
        "不要提前宣称操作成功。需确认结果时先不休息。无需行动时直接 rest。"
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

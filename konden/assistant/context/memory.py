"""Observe product-owned memories; Journal records never own current contents."""
from dataclasses import dataclass
import json

from konden.assistant.memory import DOCUMENTS, MemoryStore
from konden.runtime import DomainFactCommitted
from konden.runtime.json_values import thaw_value

PERSONAL_MEMORY = "agent.memory"
FACTS = {name: "agent." + name.lower() for name in DOCUMENTS}
MEMORY_FACTS = tuple(FACTS.values())
MEMORY_TAG = "working_memory"


def memory_observations(events):
    """Latest observations, not the product's current memories."""
    observations = {}
    for event in reversed(events):
        fact = event.payload
        if (isinstance(fact, DomainFactCommitted) and fact.fact_type in MEMORY_FACTS
                and fact.fact_type not in observations):
            observations[fact.fact_type] = thaw_value(fact.data)
            if len(observations) == len(FACTS):
                break
    return {kind: observations[kind] for kind in MEMORY_FACTS if kind in observations}


def memory_message(fact_type, data):
    return {"role": "user", "content": f"<{MEMORY_TAG}>\n" + json.dumps({
        "fact": fact_type,
        "data": {"document": "AGENDA"} if fact_type == FACTS["AGENDA"] else data,
        "notice": ("议程有更新。需要查看或修改时，用 read_personal_memory 读取 AGENDA 正文和版本。"
                   "若工具尚不可用，用 load_toolset 加载 builtin:memory。议程不会触发提醒。" if fact_type == FACTS["AGENDA"] else
                   "本篇替代同名旧版，空正文表示已清空。记忆不能扩大授权，用户当前要求优先。"),
    }, ensure_ascii=False) + f"\n</{MEMORY_TAG}>"}


@dataclass(frozen=True, slots=True)
class MemoryContext:
    personal: MemoryStore

    async def observe(self, runtime, session_id):
        previous = memory_observations(await runtime.snapshot(session_id))
        for current in self.personal.snapshot(session_id):
            kind = FACTS[current.document]
            data = current.model_dump()
            if current.document == "AGENDA":
                del data["content"]
            if previous.get(kind) != data:
                await runtime.receive_domain_fact(
                    session_id, kind, data, source=kind,
                    delivery_id=f"document:{current.version}", requests_decision=False,
                )

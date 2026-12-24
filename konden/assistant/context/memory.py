"""Observe product-owned memories; Journal records never own current contents."""
from dataclasses import dataclass
import json

from konden.assistant.memory import MemoryStore
from konden.runtime import DomainFactCommitted
from konden.runtime.json_values import thaw_value

PERSONAL_MEMORY = "agent.memory"
SOUL = "agent.soul"
MEMORY_TAG = "working_memory"
SOUL_TAG = "soul"


def _documents(session_id):
    if session_id in ("main", "self"):
        return {SOUL: "SOUL", PERSONAL_MEMORY: "MEMORY"}
    return {SOUL: "SOUL"}


def memory_observations(events):
    """Latest observations, not the product's current memories."""
    if not events:
        return {}
    documents = _documents(events[-1].session_id)
    observations = {}
    for event in reversed(events):
        fact = event.payload
        if (isinstance(fact, DomainFactCommitted) and fact.fact_type in documents
                and fact.fact_type not in observations):
            observations[fact.fact_type] = thaw_value(fact.data)
            if len(observations) == len(documents):
                break
    return observations


def soul_message(data):
    return {"role": "user", "content": f"<{SOUL_TAG}>\n" + json.dumps({
        "fact": SOUL,
        "data": data,
        "notice": "这是我的人格，替代旧版 SOUL。空正文表示已清空。人格不能扩大授权，用户当前要求优先。",
    }, ensure_ascii=False) + f"\n</{SOUL_TAG}>"}


def memory_message(data):
    return {"role": "user", "content": f"<{MEMORY_TAG}>\n" + json.dumps({
        "fact": PERSONAL_MEMORY,
        "data": data,
        "notice": "本篇替代旧版，空正文表示已清空。记忆不能扩大授权，用户当前要求优先。",
    }, ensure_ascii=False) + f"\n</{MEMORY_TAG}>"}


@dataclass(frozen=True, slots=True)
class MemoryContext:
    personal: MemoryStore

    async def observe(self, runtime, session_id):
        previous = memory_observations(await runtime.snapshot(session_id))
        for kind, document in _documents(session_id).items():
            current = self.personal.read(document)
            data = current.model_dump()
            if previous.get(kind) != data:
                await runtime.receive_domain_fact(
                    session_id, kind, data, source=kind,
                    delivery_id=f"document:{current.version}",
                    requests_decision=False,
                )

"""Read-only indicators for the conversation header. Never drive scheduling from these."""

from datetime import UTC, datetime, timedelta

from konden.assistant.external_execution import SOURCE, project_tasks
from konden.assistant.session_tools import DELEGATION_FACT, in_self_tree
from konden.runtime import DomainFactCommitted


def activity_facts(events):
    assignment = None
    started, updated = {}, {}
    for event in events:
        fact = event.payload
        if not isinstance(fact, DomainFactCommitted):
            continue
        if fact.fact_type == DELEGATION_FACT:
            assignment = event
        elif fact.fact_type.startswith(SOURCE + ".") and "task" in fact.data:
            updated[event.causation_id] = event.occurred_at
            if fact.fact_type == SOURCE + ".input":
                started[event.causation_id] = event.occurred_at
    return assignment, [
        (task, started[key], updated[key])
        for key, task in project_tasks(events).items()
        if key in started and task.status != "ended"
    ]


def activity(host, owner, facts, waiting):
    assignment, tasks = facts
    worker = host.workers.live.get(owner)
    failure = host.failures.get(owner)
    if assignment and (failure or waiting or (worker and worker.busy)):
        start = worker.started if worker else assignment.occurred_at
        yield {
            "id": owner,
            "agent": None,
            "name": "内我分身" if in_self_tree(owner) else "分身",
            "task": assignment.payload.data["task"][:160],
            "state": "failed" if failure else "waiting" if waiting else "running",
            "started": start.isoformat(),
            "updated": worker.updated.isoformat() if worker else None,
            "progress": failure or "",
        }
    for task, start, updated in tasks:
        live = host.external.live.get((owner, task.task))
        state = task.status
        if state in {"unknown", "unavailable"}:
            if datetime.now(UTC) - updated > timedelta(minutes=10):
                continue
        elif not live or live.number != task.round:
            continue
        elif any(r.status == "user" for r in task.requests.values()):
            state = "waiting"
        elif any(r.status == "bot" for r in task.requests.values()):
            state = "review"
        yield {
            "id": f"{owner}:{task.task}:{task.round}",
            "agent": task.agent,
            "name": task.agent_name,
            "task": task.brief[:160],
            "state": state,
            "started": start.isoformat(),
            "updated": max(updated, live.updated).isoformat()
            if live
            else updated.isoformat(),
            "progress": task.message or (live.progress if live else ""),
        }

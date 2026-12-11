from konden.assistant.agents import AgentCreated, fact_arguments
from konden.assistant.workspaces import directory_binding
from konden.runtime import AgentRuntime, ModelDecision
from tests.assistant.test_runner import ScriptedDecisionMaker


async def bot_journal(journal, session_id, directory):
    directory = directory.resolve()
    runtime = AgentRuntime(journal, None, {})
    binding = directory_binding(directory)
    await runtime.receive_domain_fact(session_id, binding.fact_type, dict(binding.data),
                                      source="workspace", delivery_id="directory")
    await runtime.receive_domain_fact(session_id, **fact_arguments(
        AgentCreated(name=session_id, directory=str(directory)), delivery_id="identity"))
    await AgentRuntime(journal, ScriptedDecisionMaker((
        lambda _: ModelDecision(content="已介绍"),
    )), {}).advance(session_id)
    return journal

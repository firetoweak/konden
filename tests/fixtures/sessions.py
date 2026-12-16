from konden.assistant.workspaces import directory_binding
from konden.runtime import AgentRuntime


async def session_journal(journal, session_id, directory):
    directory = directory.resolve()
    runtime = AgentRuntime(journal, None, {})
    binding = directory_binding(directory)
    await runtime.receive_domain_fact(session_id, binding.fact_type, dict(binding.data),
                                      source="workspace", delivery_id="directory")
    return journal

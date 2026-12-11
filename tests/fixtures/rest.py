import json

from konden.assistant.rest import REST
from konden.llm.api import LLMResponse, ToolCall


def offers_rest(tools) -> bool:
    return any(tool["function"]["name"] == REST for tool in tools or ())


def finish(tools, content: str = "done") -> LLMResponse:
    """End the turn explicitly for Bots and children."""
    if any(tool["function"]["name"] == "finish_subtask" for tool in tools or ()):
        return LLMResponse(calls=(
            ToolCall("report", "send_message", json.dumps({"recipient": "main", "text": content})),
            ToolCall("rest", REST, "{}"),
        ))
    if offers_rest(tools):
        return LLMResponse(calls=(
            ToolCall("reply", "send_message", json.dumps({"recipient": "user", "text": content})),
            ToolCall("rest", REST, "{}"),
        ))
    raise AssertionError("Expected a Bot or child tool surface with rest")

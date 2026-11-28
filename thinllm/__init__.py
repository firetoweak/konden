"""Thin streaming clients for built-in model providers.

Stays thin: no cross-provider fallback, load balancing, circuit breaking,
cost tracking, or user-defined providers.
"""

from thinllm.catalog import list_models
from thinllm.chat_completions import ChatCompletionsClient
from thinllm.chatgpt import ChatGPTResponsesClient
from thinllm.errors import (
    InvalidLLMResponse,
    LLMAuthenticationError,
    LLMContextLengthError,
    LLMProviderError,
    LLMTransientError,
    MissingProviderSetting,
)
from thinllm.http_errors import describe_transport_error
from thinllm.providers import (
    PROVIDERS,
    Endpoint,
    resolve_endpoint,
    supports_required_tool_choice,
)
from thinllm.responses import ResponsesClient
from thinllm.types import (
    ContentDeltaSink,
    LLMCallResult,
    LLMResponse,
    LLMUsage,
    ToolCall,
)

__all__ = [
    "PROVIDERS",
    "ChatCompletionsClient",
    "ContentDeltaSink",
    "Endpoint",
    "InvalidLLMResponse",
    "LLMAuthenticationError",
    "LLMCallResult",
    "LLMContextLengthError",
    "LLMProviderError",
    "LLMResponse",
    "LLMTransientError",
    "LLMUsage",
    "MissingProviderSetting",
    "ResponsesClient",
    "ToolCall",
    "create_client",
    "describe_transport_error",
    "list_models",
    "resolve_endpoint",
    "supports_required_tool_choice",
]


def create_client(endpoint, **kwargs):
    """Select the built-in wire protocol without involving product code."""
    clients = {"openai": ResponsesClient, "openai-chatgpt": ChatGPTResponsesClient}
    return clients.get(endpoint.provider, ChatCompletionsClient)(endpoint, **kwargs)

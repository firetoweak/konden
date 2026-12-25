from __future__ import annotations

from konden.llm.api import (
    InvalidLLMResponse,
    LLMAuthenticationError,
    LLMContextLengthError,
    LLMProviderError,
    LLMTransientError,
)
from konden.model_settings import ModelConfigurationError


def assistant_failure_message(error: BaseException) -> str | None:
    if isinstance(error, ModelConfigurationError):
        return str(error)
    if isinstance(error, LLMAuthenticationError):
        return (
            "模型认证失败：登录凭据无效，或当前账号无权访问配置的模型。"
            "请在「设置 → 供应商连接」检查密钥或重新授权，也可以换用其他模型，然后重试。"
        )
    if isinstance(error, LLMTransientError):
        return f"模型服务暂时不可用：{error}"
    if isinstance(error, LLMContextLengthError):
        return f"模型输入超出上下文限制：{error}"
    if isinstance(error, LLMProviderError):
        return f"模型请求失败：{error}"
    if isinstance(error, InvalidLLMResponse):
        if error.code == "empty_model_response":
            return (
                "模型这一拍没有给出可用回复或工具调用。"
                "下一条消息会从同一触发重试。"
            )
        if error.code == "missing_tool_call":
            return (
                "模型这一拍只回了正文，没有调用任何工具；回复和休息都必须通过工具表达。"
                "下一条消息会从同一触发重试。"
            )
        if error.code == "undelivered_text_with_rest":
            return (
                "模型这一拍把正文写在了普通回复里并直接休息，没有调用消息发送工具。"
                "下一条消息会从同一触发重试。"
            )
        return f"模型响应不符合约定：{error}"
    return None

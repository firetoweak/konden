from __future__ import annotations

import traceback
import unittest

from konden.llm.api import (
    InvalidLLMResponse,
    LLMCallResult,
    LLMRemoteError,
    LLMResponse,
    LLMUsage,
    ToolCall,
    decode_llm_error,
    decode_llm_result,
    encode_llm_error,
    encode_llm_result,
)
from thinllm import errors


class LlmCodecTest(unittest.TestCase):
    def test_roundtrip_result_preserves_calls_and_usage(self):
        response = LLMResponse(
            content="done",
            calls=(ToolCall("c1", "read_file", "{}"),),
            message_extensions={"reasoning_content": ""},
        )
        for usage in (LLMUsage(3, 2), LLMUsage(3, 2, 0), LLMUsage(3, 2, 1, 2)):
            with self.subTest(usage=usage):
                result = LLMCallResult(response, usage)
                self.assertEqual(decode_llm_result(encode_llm_result(result)), result)

    def test_known_errors_reconstitute_their_types(self):
        # A provider error missing here would crash the Worker instead of pausing for a retry.
        provider_errors = [
            cls("unavailable") for cls in vars(errors).values()
            if isinstance(cls, type) and issubclass(cls, RuntimeError)
        ]
        self.assertIn(errors.ChatGPTReauthorizationRequired, map(type, provider_errors))
        cases = (
            *provider_errors,
            InvalidLLMResponse("empty_model_response", "blank"),
            RuntimeError("intentional worker crash"),
        )
        for error in cases:
            with self.subTest(type=type(error).__name__):
                restored = decode_llm_error(encode_llm_error(error))
                self.assertIs(type(restored), type(error))
                self.assertEqual(str(restored), str(error))
                if isinstance(error, InvalidLLMResponse):
                    self.assertEqual(restored.code, error.code)

    def test_foreign_errors_preserve_type_name_and_traceback(self):
        class ProviderBoom(RuntimeError):
            pass

        ProviderBoom.__module__ = "foreign_gateway.exceptions"
        ProviderBoom.__qualname__ = "APIError"
        try:
            raise ProviderBoom("upstream")
        except ProviderBoom as error:
            original_traceback = "".join(traceback.format_exception(error))
            restored = decode_llm_error(encode_llm_error(error))
        self.assertIsInstance(restored, LLMRemoteError)
        self.assertEqual(
            restored.exception_type,
            "foreign_gateway.exceptions.APIError",
        )
        self.assertEqual(restored.original_message, "upstream")
        self.assertEqual(restored.remote_traceback, original_traceback)

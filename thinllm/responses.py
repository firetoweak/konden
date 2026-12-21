"""Responses wire adapter shared by OpenAI API and ChatGPT plan usage."""
from __future__ import annotations

import json

from thinllm.chat_completions import ChatCompletionsClient, _ToolCallParts
from thinllm.errors import InvalidLLMResponse
from thinllm.types import LLMUsage


class ResponsesClient(ChatCompletionsClient):
    """Reuse the streaming transport, retries and result contract for Responses."""

    _request_path = "responses"
    _done_marker = None
    _completion_label = "the response.completed event"

    async def web_search(self, query: str, model: str) -> dict:
        """One Responses turn with optional hosted search, preserving citations."""
        result = await self._request({
            "model": model.partition("/")[2], "input": [{"role": "user", "content": query}],
            "store": False, "stream": True,
            "tools": [{"type": "web_search"}], "tool_choice": "auto",
            "include": ["web_search_call.action.sources"],
        }, model, None, None)
        sources = {}
        searched = False
        try:
            for item in result.response.message_extensions["responses_output"]:
                if item["type"] == "web_search_call":
                    searched = True
                    for source in item["action"].get("sources", []):
                        if source["type"] == "url":
                            url = self._text(source["url"])
                            sources[url] = {"url": url, "title": url, "snippet": ""}
                elif item["type"] == "message":
                    for part in item["content"]:
                        for annotation in part.get("annotations", []):
                            if annotation["type"] == "url_citation":
                                url = self._text(annotation["url"])
                                sources[url] = {"url": url, "title": self._text(annotation["title"]), "snippet": ""}
        except (KeyError, TypeError, AttributeError) as error:
            raise InvalidLLMResponse("invalid_web_search_response", "Malformed web search sources") from error
        return {"summary": result.response.content, "searched": searched, "sources": list(sources.values())}

    def _payload(self, messages, model, tools, reasoning_effort, tool_choice="auto") -> dict[str, object]:
        instructions = ""
        items = []
        for index, message in enumerate(messages):
            role = message["role"]
            content = message.get("content")
            if role in ("system", "developer"):
                if index == 0 and isinstance(content, str):
                    instructions = content
                    continue
                # Keep turn-specific annotations adjacent to the input they identify.
                role = "developer"
            if role == "tool":
                items.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                              "output": content})
                continue
            if role == "assistant" and "responses_output" in message:
                output = message["responses_output"]
                calls = iter(message.get("tool_calls", []))
                for item in output:
                    if item["type"] == "function_call":
                        # The caller owns visible tool calls and their result IDs.
                        if "tool_calls" not in message:
                            continue
                        item = self._function_call(next(calls))
                    items.append(item)
                if not content or any(item["type"] == "message" for item in output):
                    continue
            if content:
                if isinstance(content, str):
                    content = [{"type": "output_text" if role == "assistant" else "input_text",
                                "text": content}]
                else:
                    content = [self._content_part(part, role) for part in content]
                items.append({"role": role, "content": content})
            items.extend(self._function_call(call) for call in message.get("tool_calls", []))
        payload = {
            **self._request_options,
            "model": model.partition("/")[2], "instructions": instructions,
            "input": items, "store": False, "stream": True,
            "include": ["reasoning.encrypted_content"],
        }
        if tools:
            payload["tools"] = [{"type": "function", "strict": False, **tool["function"]} for tool in tools]
            payload["tool_choice"] = tool_choice
            payload["parallel_tool_calls"] = True
        if reasoning_effort is not None:
            payload["reasoning"] = {"effort": reasoning_effort, "summary": "auto"}
        return payload

    @staticmethod
    def _function_call(call):
        return {"type": "function_call", "call_id": call["id"],
                "name": call["function"]["name"], "arguments": call["function"]["arguments"]}

    @staticmethod
    def _content_part(part, role):
        if part["type"] == "text":
            return {"type": "output_text" if role == "assistant" else "input_text", "text": part["text"]}
        if part["type"] == "image_url":
            return {
                "type": "input_image", "image_url": part["image_url"]["url"],
                **({"detail": part["image_url"]["detail"]} if "detail" in part["image_url"] else {}),
            }
        raise ValueError(f"Unsupported Responses content part: {part['type']}")

    async def _consume(self, data, stream, on_content_delta, on_reasoning_delta) -> None:
        content_delta = reasoning_delta = None
        try:
            event = json.loads(data)
            kind = event["type"]
            if kind == "response.output_text.delta":
                content_delta = self._text(event["delta"])
            elif kind == "response.reasoning_summary_text.delta":
                reasoning_delta = self._text(event["delta"])
                stream.extensions["reasoning_content"] = stream.extensions.get("reasoning_content", "") + reasoning_delta
            elif kind == "response.output_item.done":
                stream.extensions.setdefault("completed_output_items", {})[event["output_index"]] = event["item"]
            elif kind == "response.completed":
                response = event["response"]
                if response["status"] != "completed":
                    raise InvalidLLMResponse("invalid_llm_response", "Responses response did not complete")
                self._complete(response, stream)
            elif kind in ("response.failed", "response.incomplete"):
                error = event["response"].get("error")
                if error is not None:
                    self._raise_stream_error(error)
                raise InvalidLLMResponse("invalid_llm_response", f"Responses {kind}")
            elif kind == "error":
                self._raise_stream_error(event.get("error", event))
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as error:
            raise InvalidLLMResponse("invalid_llm_response", "Malformed Responses stream event") from error
        if content_delta is not None:
            await self._emit(on_content_delta, content_delta)
        if reasoning_delta is not None:
            await self._emit(on_reasoning_delta, reasoning_delta)

    @staticmethod
    def _text(value):
        if type(value) is not str:
            raise InvalidLLMResponse("invalid_llm_response", "Responses text must be a string")
        return value

    def _complete(self, response, stream):
        completed_items = stream.extensions.pop("completed_output_items", {})
        # Streamed subscription responses can deliver all items before an empty terminal output.
        output = response["output"]
        if output == []:
            output = [completed_items[index] for index in sorted(completed_items)]
        for index, item in enumerate(output):
            kind = item["type"]
            if kind == "message":
                stream.content_parts.extend(self._text(part["text"]) for part in item["content"]
                                            if part["type"] == "output_text")
            elif kind == "function_call":
                stream.tool_calls[index] = _ToolCallParts(item["call_id"], item["name"], item["arguments"])
        stream.extensions["responses_output"] = output
        usage = response["usage"]
        details = usage.get("input_tokens_details")
        if details is None:
            details = {}
        stream.usage = LLMUsage(
            usage["input_tokens"],
            usage["output_tokens"],
            cached_input_tokens=details.get("cached_tokens"),
            cache_write_input_tokens=details.get("cache_write_tokens"),
        )
        stream.received_done = True

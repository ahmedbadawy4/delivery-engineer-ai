"""A model served by the company itself, behind an OpenAI-compatible API.

vLLM and SGLang both serve this API (`/v1/chat/completions`) for open-weight
models, so one adapter covers a base model, a fine-tuned model, or any other
server that speaks it. Nothing leaves the network the server is in.

Start the server with automatic tool choice and the tool-call parser of the
model (see docs/private-model.md, section 8). This file only talks to it.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from .model import ModelError, ToolCall, ToolSpec, Turn


def build_chat_request(
    model: str,
    system: str,
    turns: list[Turn],
    tools: list[ToolSpec],
    *,
    tool_choice: str,
    max_tokens: int,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The JSON body for `POST /v1/chat/completions`.

    `tool_choice` is "auto" or "required". "required" makes the server constrain
    the reply to a valid tool call, which vLLM supports for any model it can
    parse tool calls for.
    """
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for turn in turns:
        if turn.role == "tool":
            for result in turn.results:
                text = result.content or "(empty)"
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": result.call_id,
                        "content": f"Error: {text}" if result.is_error else text,
                    }
                )
            continue
        role = "assistant" if turn.role == "assistant" else "user"
        message: dict[str, Any] = {"role": role, "content": turn.text}
        if turn.tool_calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        # The API carries the arguments as a JSON string.
                        "arguments": json.dumps(call.input),
                    },
                }
                for call in turn.tool_calls
            ]
        elif not turn.text.strip():
            continue
        previous = messages[-1]
        # Some chat templates insist that user and assistant messages alternate.
        if (
            previous["role"] == role
            and "tool_calls" not in previous
            and "tool_calls" not in message
        ):
            previous["content"] = f"{previous['content']}\n\n{turn.text}"
        else:
            messages.append(message)

    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.schema,
                },
            }
            for tool in tools
        ]
        body["tool_choice"] = "required" if tool_choice == "required" else "auto"
    body.update(extra or {})
    return body


def parse_chat_response(response: dict[str, Any]) -> Turn:
    """Turn a chat completion into an assistant `Turn`.

    Reasoning text (`reasoning_content` or `reasoning`) is dropped on purpose: it
    is not part of the answer and must not be sent back.
    """
    try:
        choice = response["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelError(
            "the model server sent a reply in an unexpected shape"
        ) from exc
    finish = choice.get("finish_reason")
    if finish == "length":
        raise ModelError("the reply was cut off at the token limit")
    if finish not in (None, "stop", "tool_calls"):
        raise ModelError(f"the model stopped with {finish}")

    calls: list[ToolCall] = []
    for index, raw in enumerate(message.get("tool_calls") or []):
        function = raw.get("function") or {}
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments) if arguments.strip() else {}
            except ValueError as exc:
                raise ModelError("a tool call had arguments that are not JSON") from exc
        if not isinstance(arguments, dict):
            raise ModelError("a tool call had arguments that are not an object")
        name = function.get("name")
        if not name:
            raise ModelError("a tool call had no name")
        calls.append(ToolCall(raw.get("id") or f"call-{index}", str(name), arguments))
    content = message.get("content")
    text = content if isinstance(content, str) else ""
    return Turn("assistant", text=text, tool_calls=tuple(calls))


class OpenAICompatibleModel:
    """Calls a self-hosted model server. Implements `delivery_agent.model.Model`."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        model: str,
        *,
        api_key: str = "",
        max_tokens: int = 16000,
        force_tool: bool = True,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self._client = client
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._max_tokens = max_tokens
        self._force_tool = force_tool
        self._extra = extra or {}

    async def respond(
        self,
        system: str,
        turns: list[Turn],
        tools: list[ToolSpec],
        *,
        require_tool: bool = False,
    ) -> Turn:
        body = build_chat_request(
            self._model,
            system,
            turns,
            tools,
            tool_choice="required" if (require_tool and self._force_tool) else "auto",
            max_tokens=self._max_tokens,
            extra=self._extra,
        )
        try:
            response = await self._client.post(
                self._url, json=body, headers=self._headers
            )
        except httpx.HTTPError as exc:
            # Say what kind of failure it was, not the address or the contents.
            raise ModelError(f"model server call failed: {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise ModelError(f"model server returned {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ModelError("the model server did not send JSON") from exc
        return parse_chat_response(data)

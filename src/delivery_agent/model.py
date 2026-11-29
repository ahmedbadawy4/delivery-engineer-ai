"""The language model, behind one small interface.

The workflow never calls a provider directly. It builds a list of turns and
asks a `Model` for the next assistant turn. Two implementations exist: one for
Amazon Bedrock (Converse API) and a scripted one that replays recorded replies,
which is what the tests and the demo use.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


class ModelError(Exception):
    """The model could not produce a usable reply."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class Turn:
    """One step of a conversation: "user", "assistant" or "tool" (tool results)."""

    role: str
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    results: tuple[ToolResult, ...] = ()
    # The provider's own content blocks for an assistant turn. Some models need
    # their earlier replies sent back unchanged (for example thinking blocks).
    raw: Any = None


class Model(Protocol):
    async def respond(
        self,
        system: str,
        turns: list[Turn],
        tools: list[ToolSpec],
        *,
        require_tool: bool = False,
    ) -> Turn: ...


# --- Amazon Bedrock -------------------------------------------------------


def build_converse_request(
    model_id: str,
    system: str,
    turns: list[Turn],
    tools: list[ToolSpec],
    *,
    tool_choice: str,
    max_tokens: int,
    temperature: float | None,
) -> dict[str, Any]:
    """The keyword arguments for `bedrock-runtime.converse`.

    `tool_choice` is "auto" or "any". Newer Claude models reject "any".
    """
    messages: list[dict[str, Any]] = []
    for turn in turns:
        blocks: list[dict[str, Any]] = []
        if turn.role == "tool":
            role = "user"
            for result in turn.results:
                blocks.append(
                    {
                        "toolResult": {
                            "toolUseId": result.call_id,
                            "content": [{"text": result.content or "(empty)"}],
                            "status": "error" if result.is_error else "success",
                        }
                    }
                )
        elif turn.role == "assistant" and turn.raw is not None:
            role = "assistant"
            blocks = list(turn.raw)
        else:
            role = "assistant" if turn.role == "assistant" else "user"
            if turn.text.strip():
                blocks.append({"text": turn.text})
            for call in turn.tool_calls:
                blocks.append(
                    {
                        "toolUse": {
                            "toolUseId": call.id,
                            "name": call.name,
                            "input": call.input,
                        }
                    }
                )
        if not blocks:
            continue
        # The API wants user and assistant messages to alternate.
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": blocks})

    request: dict[str, Any] = {
        "modelId": model_id,
        "system": [{"text": system}],
        "messages": messages,
        "inferenceConfig": {"maxTokens": max_tokens},
    }
    if temperature is not None:
        request["inferenceConfig"]["temperature"] = temperature
    if tools:
        request["toolConfig"] = {
            "tools": [
                {
                    "toolSpec": {
                        "name": tool.name,
                        "description": tool.description,
                        "inputSchema": {"json": tool.schema},
                    }
                }
                for tool in tools
            ],
            "toolChoice": {"any": {}} if tool_choice == "any" else {"auto": {}},
        }
    return request


def parse_converse_response(response: dict[str, Any]) -> Turn:
    """The assistant turn inside a Converse response."""
    stop = response.get("stopReason")
    if stop == "max_tokens":
        raise ModelError("the reply was cut off at the token limit")
    if stop and stop not in ("end_turn", "tool_use", "stop_sequence"):
        raise ModelError(f"the model stopped with {stop}")
    try:
        content = response["output"]["message"]["content"]
    except (KeyError, TypeError) as exc:
        raise ModelError("the Converse response has no message") from exc
    texts: list[str] = []
    calls: list[ToolCall] = []
    for block in content:
        if "text" in block:
            texts.append(block["text"])
        elif "toolUse" in block:
            use = block["toolUse"]
            calls.append(ToolCall(use["toolUseId"], use["name"], use.get("input", {})))
    return Turn(
        "assistant", text="\n".join(texts), tool_calls=tuple(calls), raw=list(content)
    )


class BedrockModel:
    """Amazon Bedrock through the Converse API. Credentials come from IAM."""

    def __init__(
        self,
        client: Any,
        model_id: str,
        *,
        max_tokens: int = 16000,
        temperature: float | None = None,
        force_tool: bool = False,
    ) -> None:
        self._client = client
        self._model_id = model_id
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._force_tool = force_tool

    @classmethod
    def from_env(
        cls, model_id: str, *, max_tokens: int = 16000, force_tool: bool = False
    ) -> BedrockModel:
        try:
            import boto3
        except ImportError as exc:  # pragma: no cover - depends on the install
            raise ModelError(
                "boto3 is not installed: pip install 'chatops-delivery-agent[bedrock]'"
            ) from exc
        return cls(
            boto3.client("bedrock-runtime"),
            model_id,
            max_tokens=max_tokens,
            force_tool=force_tool,
        )

    async def respond(
        self,
        system: str,
        turns: list[Turn],
        tools: list[ToolSpec],
        *,
        require_tool: bool = False,
    ) -> Turn:
        request = build_converse_request(
            self._model_id,
            system,
            turns,
            tools,
            tool_choice="any" if (require_tool and self._force_tool) else "auto",
            max_tokens=self._max_tokens,
            temperature=self._temperature,
        )
        try:
            response = await asyncio.to_thread(self._client.converse, **request)
        except Exception as exc:  # boto raises many types; report one
            raise ModelError(f"Bedrock call failed: {type(exc).__name__}") from exc
        return parse_converse_response(response)


# --- Scripted model for tests and the demo ---------------------------------


class ScriptedModel:
    """Replays recorded replies in order.

    Each reply is `{"text": "...", "tool_calls": [{"name": "...", "input": {}}]}`.
    A reply that calls a tool the workflow did not offer raises, so a script that
    drifts from the workflow fails loudly instead of passing by accident.
    """

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self._replies = list(replies)
        self._used = 0
        self.calls: list[tuple[str, list[Turn], list[ToolSpec]]] = []

    @classmethod
    def from_file(cls, path: str | Path) -> ScriptedModel:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data["replies"])

    @property
    def remaining(self) -> int:
        return len(self._replies)

    async def respond(
        self,
        system: str,
        turns: list[Turn],
        tools: list[ToolSpec],
        *,
        require_tool: bool = False,
    ) -> Turn:
        if not self._replies:
            raise ModelError("the script has no reply left")
        reply = self._replies.pop(0)
        self._used += 1
        offered = {tool.name for tool in tools}
        calls = []
        for index, raw in enumerate(reply.get("tool_calls", [])):
            if raw["name"] not in offered:
                raise ModelError(
                    f"scripted reply {self._used} calls {raw['name']}, "
                    f"which is not offered here: {sorted(offered)}"
                )
            calls.append(
                ToolCall(
                    f"call-{self._used}-{index}", raw["name"], raw.get("input", {})
                )
            )
        self.calls.append((system, list(turns), list(tools)))
        return Turn("assistant", text=reply.get("text", ""), tool_calls=tuple(calls))

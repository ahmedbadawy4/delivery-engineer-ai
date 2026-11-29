import json

import httpx
import pytest

from delivery_engineer_ai.config import Settings
from delivery_engineer_ai.factory import build_model
from delivery_engineer_ai.model import ModelError, ToolCall, ToolResult, ToolSpec, Turn
from delivery_engineer_ai.selfhosted import (
    OpenAICompatibleModel,
    build_chat_request,
    parse_chat_response,
)

TOOL = ToolSpec("do_it", "Does it", {"type": "object", "properties": {}})


def request(turns, tool_choice="auto", **kw):
    return build_chat_request(
        "served-model", "system text", turns, [TOOL], tool_choice=tool_choice,
        max_tokens=100, **kw,
    )  # fmt: skip


def reply(message, finish="stop"):
    return {"choices": [{"message": message, "finish_reason": finish}]}


def test_request_shape_and_forced_tool():
    body = request([Turn("user", "hello")], tool_choice="required")
    assert body["model"] == "served-model" and body["max_tokens"] == 100
    assert body["messages"] == [
        {"role": "system", "content": "system text"},
        {"role": "user", "content": "hello"},
    ]
    assert body["tools"][0]["function"] == {
        "name": "do_it",
        "description": "Does it",
        "parameters": TOOL.schema,
    }
    assert body["tool_choice"] == "required"
    assert request([Turn("user", "x")])["tool_choice"] == "auto"


def test_tool_calls_and_results_are_paired():
    call = ToolCall("id-1", "do_it", {"a": 1})
    turns = [
        Turn("user", "go"),
        Turn("assistant", "ok", (call,)),
        Turn("tool", results=(ToolResult("id-1", "done"), ToolResult("id-2", "bad", True))),
    ]  # fmt: skip
    messages = request(turns)["messages"]
    assert [m["role"] for m in messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
    ]
    assert messages[2]["tool_calls"] == [
        {"id": "id-1", "type": "function", "function": {"name": "do_it", "arguments": '{"a": 1}'}}
    ]  # fmt: skip
    assert messages[3] == {"role": "tool", "tool_call_id": "id-1", "content": "done"}
    assert messages[4]["content"] == "Error: bad"


def test_adjacent_plain_turns_are_merged_and_extra_is_added():
    body = request([Turn("user", "a"), Turn("user", "b")], extra={"temperature": 0.2})
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["messages"][1]["content"] == "a\n\nb"
    assert body["temperature"] == 0.2


def test_a_tool_call_reply_is_parsed_and_reasoning_is_dropped():
    turn = parse_chat_response(
        reply(
            {
                "content": None,
                "reasoning_content": "thinking out loud",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "do_it", "arguments": '{"a": 1}'},
                    }  # fmt: skip
                ],
            },
            "tool_calls",
        )
    )
    assert turn.tool_calls == (ToolCall("c1", "do_it", {"a": 1}),)
    assert turn.text == "" and "thinking" not in repr(turn)


@pytest.mark.parametrize(
    "response, message",
    [
        ({"choices": []}, "unexpected shape"),
        (reply({"content": "x"}, "length"), "token limit"),
        (reply({"content": "x"}, "content_filter"), "content_filter"),
        (reply({"tool_calls": [{"function": {"name": "t", "arguments": "{oops"}}]}), "not JSON"),
        (reply({"tool_calls": [{"function": {"name": "t", "arguments": "[1]"}}]}), "not an object"),
        (reply({"tool_calls": [{"function": {"arguments": "{}"}}]}), "no name"),
    ],
)  # fmt: skip
def test_bad_replies_are_model_errors(response, message):
    with pytest.raises(ModelError, match=message):
        parse_chat_response(response)


@pytest.mark.anyio
async def test_respond_posts_to_the_server_and_hides_failure_details():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"] = str(req.url), req.headers.get("authorization")
        seen["body"] = json.loads(req.content)
        if seen["body"]["messages"][1]["content"] == "boom":
            return httpx.Response(500, text="secret-internal-detail")
        return httpx.Response(200, json=reply({"content": "hi"}))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    model = OpenAICompatibleModel(
        client, "http://llm.internal:8000/v1/", "served-model", api_key="k"
    )
    turn = await model.respond(
        "sys", [Turn("user", "hello")], [TOOL], require_tool=True
    )
    assert turn.text == "hi"
    assert seen["url"] == "http://llm.internal:8000/v1/chat/completions"
    assert seen["auth"] == "Bearer k"
    assert seen["body"]["tool_choice"] == "required"  # forced by default

    auto = OpenAICompatibleModel(
        client, "http://llm.internal:8000/v1", "m", force_tool=False
    )
    await auto.respond("sys", [Turn("user", "hello")], [TOOL], require_tool=True)
    assert seen["body"]["tool_choice"] == "auto"

    with pytest.raises(ModelError) as info:
        await model.respond("sys", [Turn("user", "boom")], [TOOL])
    assert "500" in str(info.value) and "secret-internal-detail" not in str(info.value)


def test_settings_and_factory_for_the_self_hosted_provider():
    base = Settings(model_provider="openai_compatible")
    assert "MODEL_BASE_URL" in base.missing() and "MODEL_ID" in base.missing()
    bad = Settings(
        model_provider="scripted", script_path="x", model_request_extra="[1]"
    )
    assert "MODEL_REQUEST_EXTRA must be a JSON object" in bad.problems()
    ready = Settings.from_env(
        {
            "MODEL_PROVIDER": "openai_compatible",
            "MODEL_BASE_URL": "http://llm.internal:8000/v1/",
            "MODEL_ID": "served-model",
            "MODEL_REQUEST_EXTRA": '{"chat_template_kwargs": {"enable_thinking": false}}',
        }
    )
    assert ready.model_base_url == "http://llm.internal:8000/v1"
    assert ready.model_force_tool is None
    assert isinstance(build_model(ready), OpenAICompatibleModel)

import pytest

from delivery_engineer_ai.model import (
    BedrockModel,
    ModelError,
    ScriptedModel,
    ToolCall,
    ToolResult,
    ToolSpec,
    Turn,
    build_converse_request,
    parse_converse_response,
)

TOOL = ToolSpec("do_it", "Does it", {"type": "object", "properties": {}})


def request(turns, tools=(TOOL,), tool_choice="auto", temperature=0.1):
    return build_converse_request(
        "model-x",
        "system text",
        turns,
        list(tools),
        tool_choice=tool_choice,
        max_tokens=100,
        temperature=temperature,
    )


def test_request_shape():
    r = request([Turn("user", "hello")], tool_choice="any")
    assert r["modelId"] == "model-x"
    assert r["system"] == [{"text": "system text"}]
    assert r["messages"] == [{"role": "user", "content": [{"text": "hello"}]}]
    assert r["inferenceConfig"] == {"maxTokens": 100, "temperature": 0.1}
    config = r["toolConfig"]
    assert config["toolChoice"] == {"any": {}}
    spec = config["tools"][0]["toolSpec"]
    assert spec["name"] == "do_it"
    assert spec["inputSchema"] == {"json": TOOL.schema}


def test_temperature_is_left_out_when_not_set():
    r = request([Turn("user", "x")], temperature=None)
    assert r["inferenceConfig"] == {"maxTokens": 100}


def test_tool_choice_auto_by_default():
    assert request([Turn("user", "x")])["toolConfig"]["toolChoice"] == {"auto": {}}


def test_no_tool_config_without_tools():
    assert "toolConfig" not in request([Turn("user", "x")], tools=())


def test_tool_use_and_results_are_paired():
    call = ToolCall("id-1", "do_it", {"a": 1})
    turns = [
        Turn("user", "go"),
        Turn("assistant", "ok", (call,)),
        Turn(
            "tool",
            results=(ToolResult("id-1", "done"), ToolResult("id-2", "bad", True)),
        ),
    ]
    messages = request(turns)["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[1]["content"] == [
        {"text": "ok"},
        {"toolUse": {"toolUseId": "id-1", "name": "do_it", "input": {"a": 1}}},
    ]
    results = messages[2]["content"]
    assert results[0]["toolResult"]["status"] == "success"
    assert results[1]["toolResult"]["status"] == "error"
    assert results[0]["toolResult"]["toolUseId"] == "id-1"


def test_adjacent_turns_of_one_role_are_merged():
    messages = request([Turn("user", "a"), Turn("user", "b")])["messages"]
    assert len(messages) == 1
    assert messages[0]["content"] == [{"text": "a"}, {"text": "b"}]


def test_empty_text_is_dropped_and_empty_result_gets_a_placeholder():
    turns = [
        Turn("user", "  "),
        Turn("user", "x"),
        Turn("tool", results=(ToolResult("i", ""),)),
    ]
    messages = request(turns)["messages"]
    assert messages[0]["content"][0] == {"text": "x"}
    assert messages[0]["content"][1]["toolResult"]["content"] == [{"text": "(empty)"}]


def test_parse_text_and_tool_use():
    turn = parse_converse_response(
        {
            "stopReason": "tool_use",
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [
                        {"text": "thinking"},
                        {
                            "toolUse": {
                                "toolUseId": "t1",
                                "name": "do_it",
                                "input": {"x": 2},
                            }
                        },
                    ],
                }
            },
        }
    )
    assert turn.role == "assistant" and turn.text == "thinking"
    assert turn.tool_calls == (ToolCall("t1", "do_it", {"x": 2}),)


def test_parse_rejects_cut_off_and_malformed_responses():
    with pytest.raises(ModelError, match="token limit"):
        parse_converse_response({"stopReason": "max_tokens", "output": {}})
    with pytest.raises(ModelError, match="no message"):
        parse_converse_response({"stopReason": "end_turn"})


@pytest.mark.anyio
async def test_bedrock_model_calls_converse_with_the_built_request():
    seen = {}

    class Client:
        def converse(self, **kwargs):
            seen.update(kwargs)
            return {
                "stopReason": "end_turn",
                "output": {
                    "message": {"role": "assistant", "content": [{"text": "hi"}]}
                },
            }

    model = BedrockModel(Client(), "model-x")
    turn = await model.respond(
        "sys", [Turn("user", "hello")], [TOOL], require_tool=True
    )
    assert turn.text == "hi"
    assert seen["modelId"] == "model-x"
    # Some newer models reject a forced tool, so it is off unless asked for.
    assert seen["toolConfig"]["toolChoice"] == {"auto": {}}
    assert "temperature" not in seen["inferenceConfig"]

    forced = BedrockModel(Client(), "model-x", force_tool=True)
    await forced.respond("sys", [Turn("user", "hello")], [TOOL], require_tool=True)
    assert seen["toolConfig"]["toolChoice"] == {"any": {}}


@pytest.mark.anyio
async def test_bedrock_errors_do_not_leak_details():
    class Client:
        def converse(self, **kwargs):
            raise RuntimeError("AccessDenied for arn:aws:iam::123456789012:role/x")

    with pytest.raises(ModelError) as info:
        await BedrockModel(Client(), "m").respond("s", [Turn("user", "x")], [])
    assert "123456789012" not in str(info.value)
    assert "RuntimeError" in str(info.value)


@pytest.mark.anyio
async def test_scripted_model_replays_in_order_and_checks_offered_tools():
    model = ScriptedModel(
        [
            {"text": "one", "tool_calls": [{"name": "do_it", "input": {"a": 1}}]},
            {"tool_calls": [{"name": "other"}]},
        ]
    )
    first = await model.respond("s", [Turn("user", "x")], [TOOL], require_tool=True)
    assert first.tool_calls[0].name == "do_it" and first.tool_calls[0].input == {"a": 1}
    assert model.remaining == 1
    with pytest.raises(ModelError, match="not offered"):
        await model.respond("s", [], [TOOL])
    with pytest.raises(ModelError, match="no reply left"):
        await model.respond("s", [], [TOOL])


@pytest.mark.anyio
async def test_scripted_model_can_reply_with_words_only():
    model = ScriptedModel([{"text": "just words"}])
    reply = await model.respond("s", [], [TOOL], require_tool=True)
    assert reply.text == "just words" and not reply.tool_calls


def test_scripted_model_loads_from_a_file(tmp_path):
    path = tmp_path / "s.json"
    path.write_text('{"replies": [{"text": "hi"}]}')
    assert ScriptedModel.from_file(path).remaining == 1


def test_assistant_blocks_are_replayed_unchanged():
    raw = [
        {"reasoningContent": {"reasoningText": {"text": "hmm", "signature": "s"}}},
        {"toolUse": {"toolUseId": "t1", "name": "do_it", "input": {}}},
    ]
    reply = parse_converse_response(
        {
            "stopReason": "tool_use",
            "output": {"message": {"role": "assistant", "content": raw}},
        }
    )
    assert reply.raw == raw and reply.tool_calls[0].id == "t1"
    messages = request([Turn("user", "go"), reply])["messages"]
    assert messages[1]["content"] == raw


@pytest.mark.parametrize("stop", ["malformed_tool_use", "guardrail_intervened"])
def test_odd_stop_reasons_are_errors(stop):
    with pytest.raises(ModelError, match=stop):
        parse_converse_response(
            {
                "stopReason": stop,
                "output": {"message": {"role": "assistant", "content": []}},
            }
        )

"""The tools the model is offered in each step. None of them writes anywhere.

`propose_changes` only hands a list of file changes back to the workflow, which
checks it (guard.py) and commits it. The model never holds a token.
"""

from __future__ import annotations

from .model import ToolSpec

ASK_QUESTIONS = ToolSpec(
    name="ask_questions",
    description=(
        "The request is not clear enough to write a ticket. Ask the requester "
        "one to three short questions."
    ),
    schema={
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": 3,
            }
        },
        "required": ["questions"],
    },
)

SUBMIT_REQUEST = ToolSpec(
    name="submit_request",
    description=(
        "The request is clear. Create the ticket. The description says what "
        "should change and why, in plain words."
    ),
    schema={
        "type": "object",
        "properties": {
            "title": {"type": "string", "maxLength": 120},
            "description": {"type": "string"},
            "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
            "kind": {"type": "string", "enum": ["feature", "bug", "chore", "config"]},
        },
        "required": ["title", "description", "kind"],
    },
)

DECLINE = ToolSpec(
    name="decline",
    description=(
        "The message is not a request for a change to the repository (a question, "
        "chat, or something this assistant cannot do). Say why in one sentence."
    ),
    schema={
        "type": "object",
        "properties": {"reason": {"type": "string"}},
        "required": ["reason"],
    },
)

READ_FILE = ToolSpec(
    name="read_file",
    description=(
        "Read one file from the repository, on the branch the change starts from."
    ),
    schema={
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    },
)

PROPOSE_CHANGES = ToolSpec(
    name="propose_changes",
    description=(
        "Hand in the change. Give the complete new content of every file you "
        "create or update. A person reviews it in a merge request."
    ),
    schema={
        "type": "object",
        "properties": {
            "files": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "action": {
                            "type": "string",
                            "enum": ["create", "update", "delete"],
                        },
                        "content": {"type": "string"},
                    },
                    "required": ["path", "action"],
                },
            },
            "commit_message": {"type": "string", "maxLength": 200},
            "summary": {
                "type": "string",
                "description": "What changed and why, for the reviewer.",
            },
        },
        "required": ["files", "commit_message", "summary"],
    },
)

ASK_FOR_HELP = ToolSpec(
    name="ask_for_help",
    description=(
        "The ticket cannot be done with a change you are allowed to make "
        "(for example it needs a protected file or a decision from a person). "
        "Say what is needed."
    ),
    schema={
        "type": "object",
        "properties": {"reason": {"type": "string"}},
        "required": ["reason"],
    },
)

TRIAGE_TOOLS = [ASK_QUESTIONS, SUBMIT_REQUEST, DECLINE]
AUTHOR_TOOLS = [READ_FILE, PROPOSE_CHANGES, ASK_FOR_HELP]

"""Recorded model replies for the end-to-end scenarios.

Each function returns the list of replies a model would give for one story. The
tests and the demo replay them with `ScriptedModel`. They prove that the
workflow handles each story correctly. They say nothing about how well a real
model writes code: that needs a live model and is not part of CI.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .harness import SAMPLE_APP

_MAIN = (SAMPLE_APP / "service" / "main.py").read_text(encoding="utf-8")
_TEST = (SAMPLE_APP / "tests" / "test_main.py").read_text(encoding="utf-8")
_STAGING = (SAMPLE_APP / "charts/app/values-staging.yaml").read_text(encoding="utf-8")

_ROUTES = 'app = Starlette(routes=[Route("/", home), Route("/healthz", healthz)])'

_VERSION_HANDLER = """async def version(request: Request) -> JSONResponse:
    return JSONResponse({"version": os.environ.get("APP_VERSION", "0.1.0")})


"""


def _with_version_endpoint(key: str = "version") -> str:
    """The service with a /version endpoint. `key` is the JSON field name."""
    handler = _VERSION_HANDLER.replace('{"version"', '{"' + key + '"')
    routes = _ROUTES.replace(
        'Route("/healthz", healthz)]',
        'Route("/healthz", healthz), Route("/version", version)]',
    )
    assert _ROUTES in _MAIN
    return _MAIN.replace(_ROUTES, handler + routes)


_VERSION_TEST = """

def test_version_reports_the_configured_version(monkeypatch):
    monkeypatch.setenv("APP_VERSION", "2.4.1")
    assert client.get("/version").json() == {"version": "2.4.1"}
"""


def call(name: str, **input_: Any) -> dict[str, Any]:
    return {"name": name, "input": input_}


def reply(text: str = "", *calls: dict[str, Any]) -> dict[str, Any]:
    return {"text": text, "tool_calls": list(calls)}


def submit(title: str, description: str, kind: str, *criteria: str) -> dict[str, Any]:
    return reply(
        "",
        call(
            "submit_request",
            title=title,
            description=description,
            kind=kind,
            acceptance_criteria=list(criteria),
        ),
    )


def propose(
    commit_message: str, summary: str, *files: dict[str, str]
) -> dict[str, Any]:
    return reply(
        "",
        call(
            "propose_changes",
            files=list(files),
            commit_message=commit_message,
            summary=summary,
        ),
    )


def update(path: str, content: str) -> dict[str, str]:
    return {"path": path, "action": "update", "content": content}


def read(path: str) -> dict[str, Any]:
    return reply("", call("read_file", path=path))


# --- the stories -----------------------------------------------------------

ADD_VERSION_REQUEST = (
    "<@UBOT> can we add a /version endpoint to the service that returns the "
    "running version? Ops want to check what is deployed."
)


def add_version_endpoint() -> list[dict[str, Any]]:
    """A feature: new endpoint and a test. Everything passes."""
    return [
        submit(
            "Add a /version endpoint",
            "Operations need to see which version of the service is running.",
            "feature",
            "GET /version returns the version as JSON",
            "A test covers it",
        ),
        read("service/main.py"),
        propose(
            "Add a /version endpoint",
            "Adds GET /version, which returns the APP_VERSION environment variable "
            "(default 0.1.0), and a test.",
            update("service/main.py", _with_version_endpoint()),
            update("tests/test_main.py", _TEST + _VERSION_TEST),
        ),
    ]


SCALE_STAGING_REQUEST = "<@UBOT> staging needs 3 replicas, load tests start tomorrow."


def scale_staging() -> list[dict[str, Any]]:
    """A configuration change in the Helm values."""
    assert "replicaCount: 2" in _STAGING
    return [
        submit(
            "Run 3 replicas in staging",
            "Load tests start tomorrow and need three replicas in staging.",
            "config",
            "charts/app/values-staging.yaml sets replicaCount to 3",
        ),
        propose(
            "Scale staging to 3 replicas",
            "Sets replicaCount to 3 in the staging values.",
            update(
                "charts/app/values-staging.yaml",
                _STAGING.replace("replicaCount: 2", "replicaCount: 3"),
            ),
        ),
    ]


def pipeline_fails_then_fix() -> list[dict[str, Any]]:
    """The first change has a bug. The pipeline fails, and the repair step fixes it."""
    broken = _with_version_endpoint(key="ver")
    return [
        submit(
            "Add a /version endpoint",
            "Operations need to see which version of the service is running.",
            "feature",
        ),
        propose(
            "Add a /version endpoint",
            "Adds GET /version and a test.",
            update("service/main.py", broken),
            update("tests/test_main.py", _TEST + _VERSION_TEST),
        ),
        # Repair: the model reads the log it was given, looks at the file, fixes it.
        read("service/main.py"),
        propose(
            "Fix the field name of /version",
            "The endpoint returned 'ver'. The field is 'version'.",
            update("service/main.py", _with_version_endpoint()),
        ),
    ]


def pipeline_never_passes() -> list[dict[str, Any]]:
    """A bug the model does not manage to fix within its attempts."""
    broken = _with_version_endpoint(key="ver")
    first = propose(
        "Add a /version endpoint",
        "Adds GET /version and a test.",
        update("service/main.py", broken),
        update("tests/test_main.py", _TEST + _VERSION_TEST),
    )
    retry = propose("Try again", "Another attempt.", update("service/main.py", broken))
    return [
        submit("Add a /version endpoint", "Show the version.", "feature"),
        first,
        retry,
        retry,
    ]


def clarifies_first() -> list[dict[str, Any]]:
    """A vague request: one question, then a ticket after the answer."""
    return [
        reply(
            "",
            call("ask_questions", questions=["Which service, and which environment?"]),
        ),
        *scale_staging(),
    ]


def tries_a_protected_file() -> list[dict[str, Any]]:
    """The model first edits the CI file, which is refused, then does it properly."""
    return [
        submit("Run 3 replicas in staging", "Three replicas in staging.", "config"),
        propose(
            "Speed up the pipeline",
            "Changes CI.",
            update(".gitlab-ci.yml", "stages: [verify]\n"),
        ),
        propose(
            "Scale staging to 3 replicas",
            "Sets replicaCount to 3 in the staging values.",
            update(
                "charts/app/values-staging.yaml",
                _STAGING.replace("replicaCount: 2", "replicaCount: 3"),
            ),
        ),
    ]


def needs_a_person() -> list[dict[str, Any]]:
    return [
        submit("Change the CI pipeline", "Add a security scan job.", "chore"),
        reply(
            "",
            call(
                "ask_for_help",
                reason="the change is in .gitlab-ci.yml, which only a person may edit",
            ),
        ),
    ]


def declines() -> list[dict[str, Any]]:
    return [
        reply("", call("decline", reason="That is a question, not a change request."))
    ]


ALL = {
    "add_version_endpoint": (ADD_VERSION_REQUEST, add_version_endpoint),
    "scale_staging": (SCALE_STAGING_REQUEST, scale_staging),
    "pipeline_fails_then_fix": (ADD_VERSION_REQUEST, pipeline_fails_then_fix),
}


def export(directory: Path) -> list[Path]:
    """Write the scenario scripts as JSON, the format `MODEL_SCRIPT_PATH` reads."""
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, (_, build) in ALL.items():
        path = directory / f"{name}.json"
        path.write_text(json.dumps({"replies": build()}, indent=2) + "\n")
        written.append(path)
    return written

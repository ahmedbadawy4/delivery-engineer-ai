"""Wires the settings, the clients and the model into a running app."""

from __future__ import annotations

import httpx
from starlette.applications import Starlette

from .clients.gitlab import GitLabClient
from .clients.jira import JiraClient
from .clients.slack import SlackClient
from .config import Settings
from .model import BedrockModel, Model, ModelError, ScriptedModel
from .server import build_app
from .store import Store
from .workflow import Workflow


def build_model(settings: Settings) -> Model:
    if settings.model_provider == "bedrock":
        return BedrockModel.from_env(
            settings.model_id,
            max_tokens=settings.model_max_tokens,
            force_tool=settings.model_force_tool,
        )
    if settings.model_provider == "scripted":
        return ScriptedModel.from_file(settings.script_path)
    raise ModelError(f"unknown MODEL_PROVIDER {settings.model_provider!r}")


def build_workflow(
    settings: Settings,
    http: httpx.AsyncClient,
    store: Store,
    model: Model,
) -> Workflow:
    return Workflow(
        settings,
        store,
        SlackClient(http, settings.slack_token, settings.slack_api_url),
        JiraClient(http, settings.jira_url, settings.jira_email, settings.jira_token),
        GitLabClient(
            http, settings.gitlab_url, settings.gitlab_token, settings.gitlab_project
        ),
        model,
    )


def build(
    settings: Settings,
    http: httpx.AsyncClient,
    *,
    store: Store | None = None,
    model: Model | None = None,
) -> Starlette:
    problems = settings.problems()
    if problems:
        raise ValueError("; ".join(problems))
    store = store or Store(settings.db_path)
    workflow = build_workflow(settings, http, store, model or build_model(settings))
    app = build_app(settings, workflow, store)
    app.state.workflow = workflow
    app.state.store = store
    return app

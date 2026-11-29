"""The three fakes together, as one ASGI app, plus a way to wait for them."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any

import httpx
from starlette.applications import Starlette

from delivery_engineer_ai.config import Settings

from .gitlab import GitLabFake
from .jira import JiraFake
from .slack import SlackFake

# Made-up values for the fakes. They are not real credentials.
SLACK_TOKEN = "fake-slack-bot-token"
SLACK_SIGNING_SECRET = "fake-slack-signing-secret"
JIRA_EMAIL = "bot@example.com"
JIRA_TOKEN = "fake-jira-api-token"
JIRA_PROJECT = "PROJ"
GITLAB_TOKEN = "fake-gitlab-token"
GITLAB_WEBHOOK_SECRET = "fake-gitlab-webhook-secret"
APPROVER = "UAPPROVER"


def fake_settings(**overrides: Any) -> Settings:
    """Settings that point the agent at the fakes (served at http://fakes)."""
    values: dict[str, Any] = {
        "slack_token": SLACK_TOKEN,
        "slack_signing_secret": SLACK_SIGNING_SECRET,
        "slack_api_url": "http://fakes/slack/api",
        "slack_approvers": (APPROVER,),
        "jira_url": "http://fakes/jira",
        "jira_email": JIRA_EMAIL,
        "jira_token": JIRA_TOKEN,
        "jira_project": JIRA_PROJECT,
        "gitlab_url": "http://fakes/gitlab",
        "gitlab_token": GITLAB_TOKEN,
        "gitlab_project": "1",
        "gitlab_webhook_secret": GITLAB_WEBHOOK_SECRET,
        "db_path": ":memory:",
        "model_provider": "scripted",
        "script_path": "unused",
    }
    values.update(overrides)
    return Settings(**values)


@dataclass
class World:
    app: Starlette
    slack: SlackFake
    jira: JiraFake
    gitlab: GitLabFake
    _tasks: set[asyncio.Task[None]]
    errors: list[BaseException]
    agent_background: Any = None

    def _busy(self) -> bool:
        return bool(self._tasks) or bool(
            self.agent_background and self.agent_background._tasks
        )

    async def settle(self, timeout: float = 120.0) -> None:
        """Wait until the fakes and the agent have nothing left to do.

        Work cascades (a commit starts a pipeline, which sends a webhook, which
        makes the agent act), so this repeats until two passes find it all quiet.
        A failure inside a fake is raised here instead of being lost.
        """

        async def quiet() -> None:
            quiet_passes = 0
            while quiet_passes < 2:
                if self._busy():
                    quiet_passes = 0
                    if self._tasks:
                        await asyncio.gather(*list(self._tasks), return_exceptions=True)
                    if self.agent_background:
                        await self.agent_background.drain()
                else:
                    quiet_passes += 1
                await asyncio.sleep(0)

        await asyncio.wait_for(quiet(), timeout)
        if self.errors:
            raise self.errors[0]


def build_world(agent: httpx.AsyncClient, seed: dict[str, str]) -> World:
    tasks: set[asyncio.Task[None]] = set()
    errors: list[BaseException] = []

    async def run(work: Awaitable[None]) -> None:
        try:
            await work
        except Exception as exc:  # reported by World.settle
            errors.append(exc)
        finally:
            current = asyncio.current_task()
            if current is not None:
                tasks.discard(current)

    def spawn(work: Awaitable[None]) -> None:
        tasks.add(asyncio.ensure_future(run(work)))

    slack = SlackFake(
        agent, spawn, token=SLACK_TOKEN, signing_secret=SLACK_SIGNING_SECRET
    )
    jira = JiraFake(email=JIRA_EMAIL, token=JIRA_TOKEN, project=JIRA_PROJECT)
    gitlab = GitLabFake(
        agent,
        spawn,
        token=GITLAB_TOKEN,
        webhook_secret=GITLAB_WEBHOOK_SECRET,
        seed=seed,
    )
    app = Starlette(routes=[*slack.routes(), *jira.routes(), *gitlab.routes()])
    return World(app, slack, jira, gitlab, tasks, errors)

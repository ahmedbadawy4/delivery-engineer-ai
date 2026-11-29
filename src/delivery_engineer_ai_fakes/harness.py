"""Runs the agent and the fakes in one process, wired to each other.

Both sides talk through in-memory HTTP, so a whole scenario (a Slack message, a
Jira ticket, a commit, a pipeline that runs real tests, a merge, a deploy) runs
in a second or two with no ports and no network.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.types import Receive, Scope, Send

from delivery_engineer_ai.config import Settings
from delivery_engineer_ai.factory import build
from delivery_engineer_ai.model import ScriptedModel
from delivery_engineer_ai.store import Store

from .gitlab import load_seed
from .world import World, build_world, fake_settings

SAMPLE_APP = Path(__file__).resolve().parents[2] / "sample-app"


class _Late:
    """An ASGI app that is filled in after the other side has been built."""

    app: Any = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)


@dataclass
class Environment:
    world: World
    agent: Starlette
    model: ScriptedModel
    store: Store
    settings: Settings
    http: httpx.AsyncClient  # a client for calling the agent directly

    @property
    def slack(self):
        return self.world.slack

    @property
    def jira(self):
        return self.world.jira

    @property
    def gitlab(self):
        return self.world.gitlab

    async def settle(self) -> None:
        await self.world.settle()


@asynccontextmanager
async def environment(
    replies: list[dict[str, Any]],
    *,
    seed: dict[str, str] | None = None,
    **setting_overrides: Any,
) -> AsyncIterator[Environment]:
    settings = fake_settings(**setting_overrides)
    late_agent = _Late()
    to_agent = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=late_agent), base_url="http://agent"
    )
    world = build_world(to_agent, seed if seed is not None else load_seed(SAMPLE_APP))
    to_world = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=world.app), base_url="http://fakes"
    )
    model = ScriptedModel(replies)
    store = Store(":memory:")
    agent = build(settings, to_world, store=store, model=model)
    late_agent.app = agent
    world.agent_background = agent.state.background
    try:
        yield Environment(world, agent, model, store, settings, to_agent)
    finally:
        await world.settle()
        await to_agent.aclose()
        await to_world.aclose()

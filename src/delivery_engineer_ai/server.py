"""The HTTP side: Slack events and buttons, GitLab webhooks, a health check.

Slack wants an answer within three seconds, and a model call takes longer, so
every endpoint checks the request, answers 200 at once and does the work in a
background task.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Coroutine
from typing import Any
from urllib.parse import parse_qs

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from .config import Settings
from .security import verify_gitlab_token, verify_slack
from .store import Store
from .workflow import Workflow

log = logging.getLogger("delivery_engineer_ai")

MAX_BODY_BYTES = 1_000_000

GITLAB_EVENTS = {
    "Pipeline Hook": "pipeline",
    "Merge Request Hook": "merge_request",
    "Deployment Hook": "deployment",
}


class Background:
    """Keeps references to running tasks so they are not collected, and lets
    tests wait for all of them."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()

    def spawn(self, work: Coroutine[Any, Any, None], name: str) -> None:
        task = asyncio.create_task(self._guarded(work, name), name=name)
        self._tasks.add(task)

    async def _guarded(self, work: Coroutine[Any, Any, None], name: str) -> None:
        try:
            await work
        except Exception:  # a background task must never take the server down
            log.exception("background task %s failed", name)
        finally:
            current = asyncio.current_task()
            if current is not None:
                self._tasks.discard(current)

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            await asyncio.sleep(0)


def build_app(settings: Settings, workflow: Workflow, store: Store) -> Starlette:
    background = Background()

    async def read_body(request: Request) -> bytes | None:
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            return None
        body = await request.body()
        return None if len(body) > MAX_BODY_BYTES else body

    def slack_ok(request: Request, body: bytes) -> bool:
        return verify_slack(
            settings.slack_signing_secret,
            request.headers.get("x-slack-request-timestamp"),
            request.headers.get("x-slack-signature"),
            body,
        )

    async def healthz(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def slack_events(request: Request) -> Response:
        body = await read_body(request)
        if body is None:
            return PlainTextResponse("too large", status_code=413)
        if not slack_ok(request, body):
            return PlainTextResponse("bad signature", status_code=401)
        try:
            data = json.loads(body)
        except ValueError:
            return PlainTextResponse("bad json", status_code=400)
        if data.get("type") == "url_verification":
            return JSONResponse({"challenge": data.get("challenge", "")})
        event = data.get("event") or {}
        if data.get("type") == "event_callback" and event.get("type") in (
            "app_mention",
            "message",
        ):
            if store.already_seen(f"slack-event:{data.get('event_id')}"):
                return Response(status_code=200)
            background.spawn(workflow.on_slack_message(event), "slack-message")
        return Response(status_code=200)

    async def slack_interactive(request: Request) -> Response:
        body = await read_body(request)
        if body is None:
            return PlainTextResponse("too large", status_code=413)
        if not slack_ok(request, body):
            return PlainTextResponse("bad signature", status_code=401)
        try:
            raw = parse_qs(body.decode("utf-8"))["payload"][0]
            payload = json.loads(raw)
        except (KeyError, IndexError, ValueError):
            return PlainTextResponse("bad payload", status_code=400)
        if payload.get("type") == "block_actions":
            background.spawn(workflow.on_slack_action(payload), "slack-action")
        return Response(status_code=200)

    async def gitlab_webhook(request: Request) -> Response:
        body = await read_body(request)
        if body is None:
            return PlainTextResponse("too large", status_code=413)
        if not verify_gitlab_token(
            settings.gitlab_webhook_secret, request.headers.get("x-gitlab-token")
        ):
            return PlainTextResponse("bad token", status_code=401)
        kind = GITLAB_EVENTS.get(request.headers.get("x-gitlab-event", ""))
        if kind is None:
            return Response(status_code=200)  # an event we do not use
        try:
            payload = json.loads(body)
        except ValueError:
            return PlainTextResponse("bad json", status_code=400)
        # GitLab keeps the Idempotency-Key the same when it retries a delivery.
        key = request.headers.get("idempotency-key")
        if key and store.already_seen(f"gitlab-delivery:{key}"):
            return Response(status_code=200)
        background.spawn(workflow.on_gitlab_event(kind, payload), f"gitlab-{kind}")
        return Response(status_code=200)

    app = Starlette(
        routes=[
            Route("/healthz", healthz),
            Route("/slack/events", slack_events, methods=["POST"]),
            Route("/slack/interactive", slack_interactive, methods=["POST"]),
            Route("/webhooks/gitlab", gitlab_webhook, methods=["POST"]),
        ]
    )
    app.state.background = background
    return app

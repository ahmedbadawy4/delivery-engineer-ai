"""A fake of the parts of Slack the agent uses."""

from __future__ import annotations

import itertools
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlencode

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from delivery_engineer_ai.security import slack_signature

BOT_USER = "UBOT"
Spawn = Callable[[Awaitable[None]], None]


class SlackFake:
    def __init__(
        self,
        agent: httpx.AsyncClient,
        spawn: Spawn,
        *,
        token: str,
        signing_secret: str,
    ) -> None:
        self._agent = agent
        self._spawn = spawn
        self._token = token
        self._secret = signing_secret
        self.messages: list[dict[str, Any]] = []
        self.last_event_body = b""
        self._ts = itertools.count(1)
        self._event = itertools.count(1)

    # --- what the agent sees ---------------------------------------------

    def _next_ts(self) -> str:
        return f"1800000000.{next(self._ts):06d}"

    def _authorised(self, request: Request) -> bool:
        return request.headers.get("authorization") == f"Bearer {self._token}"

    def routes(self) -> list[Route]:
        async def auth_test(request: Request) -> Response:
            if not self._authorised(request):
                return JSONResponse({"ok": False, "error": "invalid_auth"})
            return JSONResponse({"ok": True, "user_id": BOT_USER, "user": "assistant"})

        async def post_message(request: Request) -> Response:
            if not self._authorised(request):
                return JSONResponse({"ok": False, "error": "invalid_auth"})
            body = await request.json()
            channel, text = body.get("channel"), body.get("text")
            if not channel:
                return JSONResponse({"ok": False, "error": "channel_not_found"})
            if not text:
                return JSONResponse({"ok": False, "error": "no_text"})
            message = {
                "type": "message",
                "user": BOT_USER,
                "bot_id": "B1",
                "text": text,
                "ts": self._next_ts(),
                "channel": channel,
            }
            if body.get("thread_ts"):
                message["thread_ts"] = body["thread_ts"]
            if body.get("blocks"):
                message["blocks"] = body["blocks"]
            self.messages.append(message)
            # Slack also reports the app's own messages. The agent must ignore them.
            self._spawn(self._deliver_event("message", message))
            return JSONResponse({"ok": True, "channel": channel, "ts": message["ts"]})

        async def update(request: Request) -> Response:
            if not self._authorised(request):
                return JSONResponse({"ok": False, "error": "invalid_auth"})
            body = await request.json()
            for message in self.messages:
                if message["ts"] == body.get("ts") and message["channel"] == body.get(
                    "channel"
                ):
                    message["text"] = body.get("text", "")
                    message["blocks"] = body.get("blocks", [])
                    return JSONResponse({"ok": True, "ts": message["ts"]})
            return JSONResponse({"ok": False, "error": "message_not_found"})

        async def replies(request: Request) -> Response:
            if not self._authorised(request):
                return JSONResponse({"ok": False, "error": "invalid_auth"})
            channel = request.query_params.get("channel", "")
            ts = request.query_params.get("ts", "")
            thread = [
                m
                for m in self.messages
                if m["channel"] == channel
                and (m["ts"] == ts or m.get("thread_ts") == ts)
            ]
            if not thread:
                return JSONResponse({"ok": False, "error": "thread_not_found"})
            return JSONResponse({"ok": True, "messages": thread, "has_more": False})

        return [
            Route("/slack/api/auth.test", auth_test, methods=["POST"]),
            Route("/slack/api/chat.postMessage", post_message, methods=["POST"]),
            Route("/slack/api/chat.update", update, methods=["POST"]),
            Route("/slack/api/conversations.replies", replies, methods=["GET"]),
        ]

    # --- what the people in the channel do --------------------------------

    async def send(
        self,
        path: str,
        body: bytes,
        content_type: str,
        *,
        timestamp: str | None = None,
        signature: str | None = None,
    ) -> int:
        """Post a signed request to the agent. The overrides let a test send a
        bad signature or an old timestamp."""
        stamp = timestamp or str(int(time.time()))
        response = await self._agent.post(
            path,
            content=body,
            headers={
                "content-type": content_type,
                "x-slack-request-timestamp": stamp,
                "x-slack-signature": signature
                or slack_signature(self._secret, stamp, body),
            },
        )
        return response.status_code

    async def _deliver_event(self, event_type: str, message: dict[str, Any]) -> None:
        payload = {
            "type": "event_callback",
            "event_id": f"Ev{next(self._event):06d}",
            "event": {**message, "type": event_type},
        }
        body = json.dumps(payload).encode()
        self.last_event_body = body
        await self.send("/slack/events", body, "application/json")

    async def say(
        self,
        user: str,
        text: str,
        *,
        channel: str = "C1",
        thread_ts: str | None = None,
        mention: bool = True,
        message_first: bool = False,
    ) -> str:
        """A person writes a message. Returns its timestamp."""
        message: dict[str, Any] = {
            "type": "message",
            "user": user,
            "text": text,
            "ts": self._next_ts(),
            "channel": channel,
        }
        if thread_ts:
            message["thread_ts"] = thread_ts
        self.messages.append(message)
        # Slack sends both events for a message that mentions the app, and does
        # not promise an order.
        events = ["app_mention", "message"] if mention else ["message"]
        if message_first:
            events.reverse()
        for event_type in events:
            await self._deliver_event(event_type, message)
        return message["ts"]

    async def click(self, user: str, message: dict[str, Any], action_id: str) -> int:
        """A person presses a button of one of the bot's messages."""
        button = next(
            element
            for block in message.get("blocks", [])
            for element in block.get("elements", [])
            if element.get("action_id") == action_id
        )
        payload = {
            "type": "block_actions",
            "user": {"id": user},
            "channel": {"id": message["channel"]},
            "message": {"ts": message["ts"]},
            "actions": [
                {
                    "action_id": action_id,
                    "value": button["value"],
                    "type": "button",
                }
            ],
        }
        body = urlencode({"payload": json.dumps(payload)}).encode()
        return await self.send(
            "/slack/interactive", body, "application/x-www-form-urlencoded"
        )

    # --- helpers for assertions ------------------------------------------

    def bot_messages(self, thread_ts: str | None = None) -> list[dict[str, Any]]:
        return [
            m
            for m in self.messages
            if m.get("bot_id")
            and (thread_ts is None or m.get("thread_ts") == thread_ts)
        ]

    def bot_text(self, thread_ts: str | None = None) -> str:
        return "\n".join(m["text"] for m in self.bot_messages(thread_ts))

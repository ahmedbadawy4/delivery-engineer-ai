"""Slack Web API: post replies, read a thread, update a message."""

from __future__ import annotations

from typing import Any

import httpx

from .http import ApiError, Sleep, send


class SlackClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        token: str,
        api_url: str = "https://slack.com/api",
        *,
        sleep: Sleep | None = None,
    ) -> None:
        self._client = client
        self._token = token
        self._api = api_url.rstrip("/")
        self._sleep = sleep

    async def _call(
        self, method: str, *, read: bool = False, **params: Any
    ) -> dict[str, Any]:
        """Call a Web API method. Read methods take query parameters, writes JSON."""
        kwargs: dict[str, Any] = {}
        if self._sleep:
            kwargs["sleep"] = self._sleep
        if read:
            kwargs["params"] = params
        else:
            kwargs["json"] = params
        response = await send(
            self._client,
            "slack",
            "GET" if read else "POST",
            f"{self._api}/{method}",
            headers={"Authorization": f"Bearer {self._token}"},
            **kwargs,
        )
        if response.status_code != 200:
            raise ApiError("slack", response.status_code, method)
        data = response.json()
        if not data.get("ok"):
            raise ApiError("slack", 200, f"{method}: {data.get('error', 'unknown')}")
        return data

    async def bot_user_id(self) -> str:
        return str((await self._call("auth.test")).get("user_id", ""))

    async def post(
        self,
        channel: str,
        text: str,
        thread_ts: str | None = None,
        blocks: list[dict[str, Any]] | None = None,
    ) -> str:
        """Post a message and return its timestamp. `text` is also the fallback."""
        params: dict[str, Any] = {"channel": channel, "text": text}
        if thread_ts:
            params["thread_ts"] = thread_ts
        if blocks:
            params["blocks"] = blocks
        return str((await self._call("chat.postMessage", **params)).get("ts", ""))

    async def update(
        self,
        channel: str,
        ts: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
    ) -> None:
        await self._call(
            "chat.update", channel=channel, ts=ts, text=text, blocks=blocks or []
        )

    async def thread(self, channel: str, thread_ts: str) -> list[dict[str, Any]]:
        """All messages of a thread, oldest first. The first is the parent."""
        messages: list[dict[str, Any]] = []
        cursor = ""
        for _ in range(5):
            params: dict[str, Any] = {"channel": channel, "ts": thread_ts, "limit": 200}
            if cursor:
                params["cursor"] = cursor
            data = await self._call("conversations.replies", read=True, **params)
            messages.extend(data.get("messages", []))
            cursor = (data.get("response_metadata") or {}).get("next_cursor", "")
            if not cursor:
                break
        return messages

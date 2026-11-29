"""Shared request helper: errors and a small, careful retry."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

Sleep = Callable[[float], Awaitable[None]]


class ApiError(Exception):
    """A service answered with an error, or could not be reached."""

    def __init__(self, service: str, status: int, message: str) -> None:
        super().__init__(f"{service}: {status} {message}".strip())
        self.service = service
        self.status = status
        self.message = message


def _retry_after(response: httpx.Response) -> float:
    try:
        return min(float(response.headers.get("retry-after", "1")), 10.0)
    except ValueError:
        return 1.0


async def send(
    client: httpx.AsyncClient,
    service: str,
    method: str,
    url: str,
    *,
    retries: int = 2,
    sleep: Sleep = asyncio.sleep,
    **kwargs: Any,
) -> httpx.Response:
    """Send a request. Retry rate limits for any method and server errors for GET.

    A POST that got a 5xx may have been applied, so it is not repeated: repeating
    it could create a second ticket or a second commit.
    """
    attempt = 0
    while True:
        try:
            response = await client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            if method == "GET" and attempt < retries:
                attempt += 1
                await sleep(float(attempt))
                continue
            raise ApiError(service, 0, f"cannot reach the service: {exc!r}") from exc
        retryable = response.status_code == 429 or (
            method == "GET" and response.status_code >= 500
        )
        if retryable and attempt < retries:
            attempt += 1
            await sleep(
                _retry_after(response)
                if response.status_code == 429
                else float(attempt)
            )
            continue
        return response

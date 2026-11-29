"""Jira Cloud REST API v3: create a ticket, comment, move it, link a merge request."""

from __future__ import annotations

from typing import Any

import httpx

from .http import ApiError, Sleep, send


def adf(
    paragraphs: list[str], bullets: list[str] | None = None, bullets_title: str = ""
) -> dict[str, Any]:
    """Atlassian Document Format for plain paragraphs and an optional bullet list."""

    def text_node(text: str) -> list[dict[str, Any]]:
        return [{"type": "text", "text": text}] if text else []

    content: list[dict[str, Any]] = [
        {"type": "paragraph", "content": text_node(p)} for p in paragraphs if p.strip()
    ]
    if bullets:
        if bullets_title:
            content.append(
                {
                    "type": "paragraph",
                    "content": [
                        {
                            "type": "text",
                            "text": bullets_title,
                            "marks": [{"type": "strong"}],
                        }
                    ],
                }
            )
        content.append(
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [{"type": "paragraph", "content": text_node(b)}],
                    }
                    for b in bullets
                    if b.strip()
                ],
            }
        )
    if not content:
        content.append({"type": "paragraph", "content": []})
    return {"type": "doc", "version": 1, "content": content}


class JiraClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        email: str,
        token: str,
        *,
        sleep: Sleep | None = None,
    ) -> None:
        self._client = client
        self._base = base_url.rstrip("/")
        self._auth = (email, token)
        self._sleep = sleep

    def issue_url(self, key: str) -> str:
        return f"{self._base}/browse/{key}"

    async def _call(
        self,
        method: str,
        path: str,
        expect: tuple[int, ...] = (200, 201, 204),
        **kw: Any,
    ) -> httpx.Response:
        if self._sleep:
            kw["sleep"] = self._sleep
        response = await send(
            self._client,
            "jira",
            method,
            f"{self._base}/rest/api/3/{path}",
            auth=self._auth,
            headers={"Accept": "application/json"},
            **kw,
        )
        if response.status_code not in expect:
            raise ApiError("jira", response.status_code, _error_text(response))
        return response

    async def create_issue(
        self,
        project: str,
        issue_type: str,
        summary: str,
        description: dict[str, Any],
        labels: list[str],
    ) -> str:
        """Create a ticket and return its key."""
        response = await self._call(
            "POST",
            "issue",
            json={
                "fields": {
                    "project": {"key": project},
                    "issuetype": {"name": issue_type},
                    "summary": summary[:255],
                    "description": description,
                    "labels": labels,
                }
            },
        )
        return str(response.json()["key"])

    async def comment(self, key: str, body: dict[str, Any]) -> None:
        await self._call("POST", f"issue/{key}/comment", json={"body": body})

    async def transition(self, key: str, name: str) -> bool:
        """Move a ticket by transition name. False if the workflow has no such step."""
        if not name:
            return False
        response = await self._call("GET", f"issue/{key}/transitions")
        wanted = name.strip().lower()
        for item in response.json().get("transitions", []):
            if str(item.get("name", "")).strip().lower() == wanted:
                await self._call(
                    "POST",
                    f"issue/{key}/transitions",
                    json={"transition": {"id": item["id"]}},
                )
                return True
        return False

    async def link(self, key: str, url: str, title: str) -> None:
        await self._call(
            "POST",
            f"issue/{key}/remotelink",
            json={"object": {"url": url, "title": title}},
        )


def _error_text(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:200]
    messages = list(data.get("errorMessages", []))
    messages += [f"{k}: {v}" for k, v in (data.get("errors") or {}).items()]
    return "; ".join(messages)[:300] or response.text[:200]

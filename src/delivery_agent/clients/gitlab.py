"""GitLab REST API v4: read the repository, commit, open a merge request, run jobs."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from ..guard import FileChange
from .http import ApiError, Sleep, send


class GitLabClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        token: str,
        project: str,
        *,
        sleep: Sleep | None = None,
    ) -> None:
        self._client = client
        self._base = base_url.rstrip("/")
        self._token = token
        self._project = quote(project, safe="")
        self._sleep = sleep

    def _url(self, path: str) -> str:
        return f"{self._base}/api/v4/projects/{self._project}/{path}"

    async def _call(
        self,
        method: str,
        path: str,
        expect: tuple[int, ...] = (200, 201),
        **kw: Any,
    ) -> httpx.Response:
        if self._sleep:
            kw["sleep"] = self._sleep
        response = await send(
            self._client,
            "gitlab",
            method,
            self._url(path),
            headers={"PRIVATE-TOKEN": self._token},
            **kw,
        )
        if response.status_code not in expect:
            raise ApiError("gitlab", response.status_code, _error_text(response))
        return response

    # --- reading ---------------------------------------------------------

    async def tree(self, ref: str, limit: int = 300) -> tuple[list[str], bool]:
        """File paths on a branch. The flag says the list was cut at `limit`.

        GitLab pages this listing by keyset (offset paging is not documented for
        it), so each page names the next one in a Link header.
        """
        paths: list[str] = []
        response = await self._call(
            "GET",
            "repository/tree",
            params={
                "ref": ref,
                "recursive": "true",
                "pagination": "keyset",
                "per_page": 100,
            },
        )
        while True:
            for item in response.json():
                if item.get("type") == "blob":
                    paths.append(item["path"])
            if len(paths) >= limit:
                return paths[:limit], True
            next_url = response.links.get("next", {}).get("url")
            if not next_url:
                return paths, False
            response = await self._follow(next_url)

    async def _follow(self, url: str) -> httpx.Response:
        """Fetch a page named by a Link header. The token is only sent to GitLab."""
        if not url.startswith(self._base + "/"):
            raise ApiError("gitlab", 502, "a Link header pointed to another host")
        response = await send(
            self._client,
            "gitlab",
            "GET",
            url,
            headers={"PRIVATE-TOKEN": self._token},
            **({"sleep": self._sleep} if self._sleep else {}),
        )
        if response.status_code != 200:
            raise ApiError("gitlab", response.status_code, _error_text(response))
        return response

    async def file(self, path: str, ref: str) -> str | None:
        """File content, or None when the file does not exist on that ref."""
        response = await self._call(
            "GET",
            f"repository/files/{quote(path, safe='')}/raw",
            expect=(200, 404),
            params={"ref": ref},
        )
        if response.status_code == 404:
            return None
        return response.content.decode("utf-8", errors="replace")

    async def merge_request(self, iid: int) -> dict[str, Any]:
        return (await self._call("GET", f"merge_requests/{iid}")).json()

    async def pipelines(self, *, sha: str = "", ref: str = "") -> list[dict[str, Any]]:
        params = {k: v for k, v in {"sha": sha, "ref": ref}.items() if v}
        return (await self._call("GET", "pipelines", params=params)).json()

    async def jobs(
        self, pipeline_id: int, *, manual_only: bool = False
    ) -> list[dict[str, Any]]:
        params = {"scope[]": "manual"} if manual_only else {}
        response = await self._call(
            "GET", f"pipelines/{pipeline_id}/jobs", params=params
        )
        return response.json()

    async def trace(self, job_id: int) -> str:
        response = await self._call("GET", f"jobs/{job_id}/trace")
        return response.content.decode("utf-8", errors="replace")

    # --- writing ---------------------------------------------------------

    async def commit(
        self,
        branch: str,
        message: str,
        changes: list[FileChange],
        *,
        start_branch: str = "",
    ) -> dict[str, Any]:
        """Commit file changes. With `start_branch`, `branch` is created from it."""
        actions = []
        for change in changes:
            action: dict[str, Any] = {"action": change.action, "file_path": change.path}
            if change.action != "delete":
                action["content"] = change.content
            actions.append(action)
        body: dict[str, Any] = {
            "branch": branch,
            "commit_message": message,
            "actions": actions,
        }
        if start_branch:
            body["start_branch"] = start_branch
        return (await self._call("POST", "repository/commits", json=body)).json()

    async def open_merge_request(
        self,
        source: str,
        target: str,
        title: str,
        description: str,
        labels: list[str],
    ) -> dict[str, Any]:
        body = {
            "source_branch": source,
            "target_branch": target,
            "title": title,
            "description": description,
            "labels": ",".join(labels),
            "remove_source_branch": True,
        }
        return (await self._call("POST", "merge_requests", json=body)).json()

    async def play(self, job_id: int) -> dict[str, Any]:
        """Start a manual job. GitLab checks that this token may run it."""
        return (await self._call("POST", f"jobs/{job_id}/play")).json()


def _error_text(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(data, dict):
        message = data.get("message") or data.get("error") or data
        return str(message)[:300]
    return str(data)[:300]

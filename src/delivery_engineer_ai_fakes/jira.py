"""A fake of the parts of Jira Cloud REST API v3 the agent uses."""

from __future__ import annotations

import base64
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

ADF_NODES = {"doc", "paragraph", "text", "bulletList", "listItem", "heading"}


def _adf_problem(node: Any, top: bool = True) -> str | None:
    """Why `node` is not valid Atlassian Document Format, or None."""
    if not isinstance(node, dict) or node.get("type") not in ADF_NODES:
        return f"unknown node {node!r}"[:80]
    if top and (node.get("type") != "doc" or node.get("version") != 1):
        return "the top node must be a doc with version 1"
    if node["type"] == "text" and not node.get("text"):
        return "text nodes need non-empty text"
    for child in node.get("content", []):
        problem = _adf_problem(child, top=False)
        if problem:
            return problem
    return None


class JiraFake:
    def __init__(self, *, email: str, token: str, project: str) -> None:
        self._auth = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        self.project = project
        self.issues: dict[str, dict[str, Any]] = {}
        self.workflow = {"In Progress": "11", "Done": "31"}
        # A status code to answer every call with, to play an outage.
        self.down = 0
        self._next = 1

    def _error(self, status: int, message: str, **fields: str) -> Response:
        return JSONResponse(
            {"errorMessages": [message] if message else [], "errors": fields},
            status_code=status,
        )

    def _unauthorised(self, request: Request) -> bool:
        return request.headers.get("authorization") != self._auth

    def _outage(self) -> Response | None:
        if self.down:
            return self._error(self.down, "Service unavailable")
        return None

    def routes(self) -> list[Route]:
        base = "/jira/rest/api/3"

        async def create(request: Request) -> Response:
            if outage := self._outage():
                return outage
            if self._unauthorised(request):
                return self._error(401, "Client must be authenticated.")
            fields = (await request.json()).get("fields", {})
            if (fields.get("project") or {}).get("key") != self.project:
                return self._error(400, "", project="valid project is required")
            if not (fields.get("issuetype") or {}).get("name"):
                return self._error(400, "", issuetype="issue type is required")
            if not str(fields.get("summary", "")).strip():
                return self._error(400, "", summary="You must specify a summary")
            if len(fields["summary"]) > 255:
                return self._error(
                    400, "", summary="Summary must be under 255 characters"
                )
            problem = _adf_problem(fields.get("description"))
            if problem:
                return self._error(
                    400,
                    "",
                    description=(
                        f"Operation value must be an Atlassian Document ({problem})"
                    ),
                )
            if not isinstance(fields.get("labels", []), list):
                return self._error(400, "", labels="labels must be an array")
            key = f"{self.project}-{self._next}"
            self._next += 1
            self.issues[key] = {
                "id": str(10000 + self._next),
                "fields": fields,
                "comments": [],
                "links": [],
                "status": "To Do",
            }
            return JSONResponse(
                {
                    "id": self.issues[key]["id"],
                    "key": key,
                    "self": f"{base}/issue/{key}",
                },
                status_code=201,
            )

        def find(request: Request) -> dict[str, Any] | None:
            return self.issues.get(request.path_params["key"])

        missing = "Issue does not exist or you do not have permission to see it."

        async def comment(request: Request) -> Response:
            if outage := self._outage():
                return outage
            if self._unauthorised(request):
                return self._error(401, "Client must be authenticated.")
            issue = find(request)
            if issue is None:
                return self._error(404, missing)
            body = (await request.json()).get("body")
            problem = _adf_problem(body)
            if problem:
                return self._error(400, f"Comment body is not valid ({problem})")
            issue["comments"].append(body)
            return JSONResponse({"id": str(len(issue["comments"]))}, status_code=201)

        async def transitions(request: Request) -> Response:
            if outage := self._outage():
                return outage
            if self._unauthorised(request):
                return self._error(401, "Client must be authenticated.")
            issue = find(request)
            if issue is None:
                return self._error(404, missing)
            if request.method == "GET":
                return JSONResponse(
                    {
                        "transitions": [
                            {"id": tid, "name": name, "to": {"name": name}}
                            for name, tid in self.workflow.items()
                        ]
                    }
                )
            chosen = ((await request.json()).get("transition") or {}).get("id")
            for name, tid in self.workflow.items():
                if tid == chosen:
                    issue["status"] = name
                    return Response(status_code=204)
            return self._error(400, "Invalid transition")

        async def remotelink(request: Request) -> Response:
            if outage := self._outage():
                return outage
            if self._unauthorised(request):
                return self._error(401, "Client must be authenticated.")
            issue = find(request)
            if issue is None:
                return self._error(404, missing)
            obj = (await request.json()).get("object") or {}
            if not obj.get("url") or not obj.get("title"):
                return self._error(400, "object.url and object.title are required")
            issue["links"].append(obj)
            return JSONResponse({"id": len(issue["links"])}, status_code=201)

        return [
            Route(f"{base}/issue", create, methods=["POST"]),
            Route(f"{base}/issue/{{key}}/comment", comment, methods=["POST"]),
            Route(
                f"{base}/issue/{{key}}/transitions",
                transitions,
                methods=["GET", "POST"],
            ),
            Route(f"{base}/issue/{{key}}/remotelink", remotelink, methods=["POST"]),
        ]

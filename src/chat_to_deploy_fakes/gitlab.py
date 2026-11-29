"""A fake of the parts of GitLab the agent uses.

Files are kept per branch. A merge request pipeline runs the project's real
tests (pytest) on the branch contents, so a change that breaks them fails the
pipeline with a real log. The pipeline stages after the tests, and the deploys,
are simulated: this fake does not read `.gitlab-ci.yml`.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import os
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

Spawn = Callable[[Awaitable[None]], None]
WEB = "https://gitlab.example.com/acme/app"
TIERS = {"dev": "development", "staging": "staging", "production": "production"}


@dataclass
class Job:
    id: int
    name: str
    stage: str
    status: str
    allow_failure: bool = False
    trace: str = ""


@dataclass
class Pipeline:
    id: int
    ref: str
    sha: str
    source: str
    status: str
    jobs: list[Job]
    files: dict[str, str]
    mr_iid: int = 0


@dataclass
class MergeRequest:
    iid: int
    source: str
    target: str
    title: str
    description: str
    labels: list[str]
    state: str = "opened"
    merge_sha: str = ""
    head_sha: str = ""  # the last commit of the source branch, kept after a merge
    web_url: str = ""


@dataclass
class Counters:
    pipeline: itertools.count = field(default_factory=lambda: itertools.count(100))
    job: itertools.count = field(default_factory=lambda: itertools.count(5000))
    mr: itertools.count = field(default_factory=lambda: itertools.count(1))
    deployment: itertools.count = field(default_factory=lambda: itertools.count(1))
    commit: itertools.count = field(default_factory=lambda: itertools.count(1))


def load_seed(directory: Path) -> dict[str, str]:
    """Read a project folder into a path -> text mapping (text files only)."""
    files: dict[str, str] = {}
    for path in sorted(directory.rglob("*")):
        parts = path.relative_to(directory).parts
        if not path.is_file() or any(
            p in ("__pycache__", ".pytest_cache", ".ruff_cache", ".venv") for p in parts
        ):
            continue
        try:
            files[PurePosixPath(*parts).as_posix()] = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
    return files


async def run_tests(files: dict[str, str]) -> tuple[bool, str]:
    """Write the files to a folder and run the project's tests there."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, content in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            cwd=tmp,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(process.communicate(), timeout=120)
        except TimeoutError:
            process.kill()
            return False, "the tests did not finish in 120 seconds"
        text = out.decode("utf-8", errors="replace")
        return process.returncode == 0, "$ pytest -q\n" + text


class GitLabFake:
    def __init__(
        self,
        agent: httpx.AsyncClient,
        spawn: Spawn,
        *,
        token: str,
        webhook_secret: str,
        seed: dict[str, str],
        target: str = "main",
        production_allowed: bool = False,
        fail_deploys: tuple[str, ...] = (),
        fail_main_tests: bool = False,
    ) -> None:
        self._agent = agent
        self._spawn = spawn
        self._token = token
        self._secret = webhook_secret
        self.target = target
        self.production_allowed = production_allowed
        # Environments whose deploy job fails, and a failing test job on the
        # target branch, for the stories where things go wrong after the merge.
        self.fail_deploys = set(fail_deploys)
        self.fail_main_tests = fail_main_tests
        self._n = Counters()
        self.files: dict[str, dict[str, str]] = {target: dict(seed)}
        self._base: dict[str, dict[str, str]] = {}
        self.heads: dict[str, str] = {target: self._sha("init")}
        self.mrs: dict[int, MergeRequest] = {}
        self.pipelines: dict[int, Pipeline] = {}
        self.commits: list[tuple[str, str, str]] = []
        self.deploys: list[tuple[str, str]] = []  # (environment, status)
        # Every webhook sent: (event, Idempotency-Key, payload)
        self.deliveries: list[tuple[str, str, dict[str, Any]]] = []

    # --- helpers ---------------------------------------------------------

    def _sha(self, label: str) -> str:
        return hashlib.sha1(f"{label}:{next(self._n.commit)}".encode()).hexdigest()

    def _unauthorised(self, request: Request) -> bool:
        return request.headers.get("private-token") != self._token

    @staticmethod
    def _error(status: int, message: Any) -> Response:
        return JSONResponse({"message": message}, status_code=status)

    def _job(self, name: str, stage: str, status: str = "created") -> Job:
        return Job(next(self._n.job), name, stage, status)

    @staticmethod
    def _job_json(job: Job) -> dict[str, Any]:
        return {
            "id": job.id,
            "name": job.name,
            "stage": job.stage,
            "status": job.status,
            "allow_failure": job.allow_failure,
            "web_url": f"{WEB}/-/jobs/{job.id}",
        }

    # --- webhooks --------------------------------------------------------

    async def _hook(
        self, event: str, payload: dict[str, Any], *, key: str = ""
    ) -> None:
        """Deliver a webhook. The same `key` is a retry of one delivery, as with
        GitLab's Idempotency-Key header, which stays the same across retries."""
        key = key or str(uuid.uuid4())
        self.deliveries.append((event, key, payload))
        await self._agent.post(
            "/webhooks/gitlab",
            content=json.dumps(payload).encode(),
            headers={
                "content-type": "application/json",
                "x-gitlab-event": event,
                "x-gitlab-token": self._secret,
                "x-gitlab-event-uuid": str(uuid.uuid4()),
                "idempotency-key": key,
            },
        )

    async def redeliver(self, index: int = -1) -> None:
        """Send a delivery again, the way GitLab retries one that timed out."""
        event, key, payload = self.deliveries[index]
        await self._hook(event, payload, key=key)

    def _project(self) -> dict[str, Any]:
        return {"id": 1, "path_with_namespace": "acme/app", "web_url": WEB}

    async def _pipeline_hook(self, p: Pipeline) -> None:
        payload: dict[str, Any] = {
            "object_kind": "pipeline",
            "object_attributes": {
                "id": p.id,
                "ref": p.ref,
                "sha": p.sha,
                "source": p.source,
                "status": p.status,
                "detailed_status": {"success": "passed"}.get(p.status, p.status),
                "url": f"{WEB}/-/pipelines/{p.id}",
            },
            "project": self._project(),
            "user": {"name": "Pipeline User"},
            "builds": [
                {
                    "id": j.id,
                    "stage": j.stage,
                    "name": j.name,
                    "status": j.status,
                    "allow_failure": j.allow_failure,
                }
                for j in p.jobs
            ],
        }
        if p.mr_iid:
            mr = self.mrs[p.mr_iid]
            payload["merge_request"] = {
                "iid": mr.iid,
                "title": mr.title,
                "source_branch": mr.source,
                "target_branch": mr.target,
                "url": mr.web_url,
                "state": mr.state,
            }
        await self._hook("Pipeline Hook", payload)

    async def _mr_hook(self, mr: MergeRequest, by: str = "") -> None:
        attributes: dict[str, Any] = {
            "id": 9000 + mr.iid,
            "iid": mr.iid,
            "state": mr.state,
            "action": "merge" if mr.state == "merged" else "open",
            "source_branch": mr.source,
            "target_branch": mr.target,
            "title": mr.title,
            "url": mr.web_url,
        }
        # GitLab's merge request hook has no merge commit sha, only the last commit.
        attributes["last_commit"] = {"id": mr.head_sha or self.heads.get(mr.source, "")}
        await self._hook(
            "Merge Request Hook",
            {
                "object_kind": "merge_request",
                "event_type": "merge_request",
                "user": {"name": by or "Someone"},
                "project": self._project(),
                "object_attributes": attributes,
            },
        )

    async def _deployment_hook(self, p: Pipeline, job: Job, status: str) -> None:
        environment = job.name.removeprefix("deploy-")
        self.deploys.append((environment, status))
        await self._hook(
            "Deployment Hook",
            {
                "object_kind": "deployment",
                "status": status,
                "deployment_id": next(self._n.deployment),
                "deployable_id": job.id,
                "deployable_url": f"{WEB}/-/jobs/{job.id}",
                "environment": environment,
                "environment_tier": TIERS.get(environment, "other"),
                "short_sha": p.sha[:8],
                "project": self._project(),
                "user": {"name": "Pipeline User"},
            },
        )

    # --- pipelines -------------------------------------------------------

    def _start_mr_pipeline(self, mr: MergeRequest) -> None:
        pipeline = Pipeline(
            next(self._n.pipeline),
            mr.source,
            self.heads[mr.source],
            "merge_request_event",
            "pending",
            [self._job("test", "verify")],
            dict(self.files[mr.source]),
            mr.iid,
        )
        self.pipelines[pipeline.id] = pipeline
        self._spawn(self._run_mr_pipeline(pipeline))

    async def _run_mr_pipeline(self, p: Pipeline) -> None:
        job = p.jobs[0]
        p.status = job.status = "running"
        ok, job.trace = await run_tests(p.files)
        job.status = "success" if ok else "failed"
        p.status = "success" if ok else "failed"
        await self._pipeline_hook(p)

    def _start_main_pipeline(self, sha: str) -> None:
        jobs = [
            self._job("test", "verify"),
            self._job("build", "build"),
            self._job("deploy-dev", "deploy"),
            self._job("deploy-staging", "deploy"),
            self._job("deploy-production", "deploy"),
        ]
        pipeline = Pipeline(
            next(self._n.pipeline),
            self.target,
            sha,
            "push",
            "running",
            jobs,
            dict(self.files[self.target]),
        )
        self.pipelines[pipeline.id] = pipeline
        self._spawn(self._run_main_pipeline(pipeline))

    async def _run_main_pipeline(self, p: Pipeline) -> None:
        test, build, dev, staging, production = p.jobs
        test.status = "running"
        ok, test.trace = await run_tests(p.files)
        if self.fail_main_tests:
            ok, test.trace = False, "$ pytest -q\nFAILED tests/test_main.py::test_x"
        test.status = "success" if ok else "failed"
        if not ok:
            p.status = "failed"
            await self._pipeline_hook(p)
            return
        build.status = "success"
        await self._deploy(p, dev)
        staging.status = production.status = "manual"

    async def _deploy(self, p: Pipeline, job: Job) -> None:
        job.status = "running"
        await self._deployment_hook(p, job, "running")
        await asyncio.sleep(0)
        failed = job.name.removeprefix("deploy-") in self.fail_deploys
        job.status = "failed" if failed else "success"
        await self._deployment_hook(p, job, job.status)

    async def announce_deployment(self, job_name: str, status: str) -> None:
        """Send a deployment event without running anything, for statuses that
        need no job, such as `blocked` (waiting for an approval) or `canceled`."""
        pipeline = max(
            (p for p in self.pipelines.values() if p.ref == self.target),
            key=lambda p: p.id,
        )
        job = next(j for j in pipeline.jobs if j.name == job_name)
        await self._deployment_hook(pipeline, job, status)

    # --- people merge ----------------------------------------------------

    async def merge(self, iid: int, by: str = "Maya Reviewer") -> None:
        """A reviewer merges a merge request in the GitLab interface."""
        mr = self.mrs[iid]
        latest = max(
            (p for p in self.pipelines.values() if p.mr_iid == iid), key=lambda p: p.id
        )
        if latest.status != "success":
            raise ValueError(
                f"the pipeline is {latest.status}, so GitLab will not merge"
            )
        base, head = self._base[mr.source], self.files[mr.source]
        main = dict(self.files[mr.target])
        for path in sorted({*base, *head}):
            if base.get(path) == head.get(path):
                continue
            if main.get(path) not in (base.get(path), head.get(path)):
                raise ValueError(f"conflict in {path}")
            if path in head:
                main[path] = head[path]
            else:
                main.pop(path, None)
        self.files[mr.target] = main
        mr.state = "merged"
        mr.head_sha = self.heads[mr.source]
        mr.merge_sha = self.heads[mr.target] = self._sha(f"merge-{iid}")
        del self.files[mr.source], self._base[mr.source], self.heads[mr.source]
        await self._mr_hook(mr, by)
        self._start_main_pipeline(mr.merge_sha)

    async def run_manual(self, job_name: str) -> None:
        """A person with the right to do it starts a manual job of the latest
        pipeline on the target branch (for example the production deploy)."""
        pipeline = max(
            (p for p in self.pipelines.values() if p.ref == self.target),
            key=lambda p: p.id,
        )
        job = next(j for j in pipeline.jobs if j.name == job_name)
        if job.status != "manual":
            raise ValueError(f"{job_name} is {job.status}, not manual")
        job.status = "pending"
        await self._deploy(pipeline, job)

    # --- the API the agent calls -----------------------------------------

    def routes(self) -> list[Route]:
        base = "/gitlab/api/v4/projects/{project}"

        async def tree(request: Request) -> Response:
            if self._unauthorised(request):
                return self._error(401, "401 Unauthorized")
            ref = request.query_params.get("ref", self.target)
            if ref not in self.files:
                return self._error(404, "404 Tree Not Found")
            paths = sorted(self.files[ref])
            directories = {
                PurePosixPath(*PurePosixPath(p).parts[:i]).as_posix()
                for p in paths
                for i in range(1, len(PurePosixPath(p).parts))
            }
            entries = [
                {"name": PurePosixPath(p).name, "type": "tree", "path": p}
                for p in sorted(directories)
            ] + [
                {"name": PurePosixPath(p).name, "type": "blob", "path": p}
                for p in paths
            ]
            size = int(request.query_params.get("per_page", "20"))
            if request.query_params.get("pagination") != "keyset":
                # Without keyset paging GitLab does not document the listing.
                return JSONResponse(entries[:size])
            token = request.query_params.get("page_token", "")
            start = 0
            if token:
                keys = [f"{e['type']}:{e['path']}" for e in entries]
                if token not in keys:
                    return self._error(400, "400 Bad request - invalid page_token")
                start = keys.index(token) + 1
            window = entries[start : start + size]
            headers = {}
            if start + size < len(entries):
                last = window[-1]
                query = httpx.QueryParams(
                    {
                        "ref": ref,
                        "recursive": "true",
                        "pagination": "keyset",
                        "per_page": str(size),
                        "page_token": f"{last['type']}:{last['path']}",
                    }
                )
                url = f"{request.url.scheme}://{request.url.netloc}{request.url.path}"
                headers["link"] = f'<{url}?{query}>; rel="next"'
            return JSONResponse(window, headers=headers)

        async def raw_file(request: Request) -> Response:
            if self._unauthorised(request):
                return self._error(401, "401 Unauthorized")
            ref = request.query_params.get("ref", "")
            path = request.path_params["file_path"]
            if ref not in self.files or path not in self.files[ref]:
                return self._error(404, "404 File Not Found")
            return PlainTextResponse(self.files[ref][path])

        async def commit(request: Request) -> Response:
            if self._unauthorised(request):
                return self._error(401, "401 Unauthorized")
            body = await request.json()
            branch = body.get("branch", "")
            message = str(body.get("commit_message", "")).strip()
            actions = body.get("actions")
            if not branch or not message:
                return self._error(400, "branch and commit_message are required")
            if not isinstance(actions, list) or not actions:
                return self._error(400, "actions is missing")
            start = body.get("start_branch")
            if start:
                if branch in self.files:
                    return self._error(
                        400,
                        f"A branch called '{branch}' already exists. "
                        "Switch to that branch in order to make changes",
                    )
                if start not in self.files:
                    return self._error(400, f"A branch called '{start}' does not exist")
                working = dict(self.files[start])
            elif branch in self.files:
                working = dict(self.files[branch])
            else:
                return self._error(
                    400, "You can only create or edit files when you are on a branch"
                )
            for action in actions:
                kind, path = action.get("action"), action.get("file_path")
                if kind not in ("create", "update", "delete") or not path:
                    return self._error(
                        400, f"actions has an invalid entry: {action!r}"[:120]
                    )
                if kind == "create" and path in working:
                    return self._error(400, "A file with this name already exists")
                if kind in ("update", "delete") and path not in working:
                    return self._error(400, "A file with this name doesn't exist")
                if kind != "delete":
                    if not isinstance(action.get("content"), str):
                        return self._error(
                            400, f"actions[content] is missing for {path}"
                        )
                    working[path] = action["content"]
                else:
                    del working[path]
            if start:
                self._base[branch] = dict(self.files[start])
            self.files[branch] = working
            sha = self.heads[branch] = self._sha(branch)
            self.commits.append((branch, sha, message))
            for mr in self.mrs.values():
                if mr.source == branch and mr.state == "opened":
                    self._start_mr_pipeline(mr)
            return JSONResponse(
                {"id": sha, "short_id": sha[:8], "title": message.splitlines()[0]},
                status_code=201,
            )

        async def open_mr(request: Request) -> Response:
            if self._unauthorised(request):
                return self._error(401, "401 Unauthorized")
            body = await request.json()
            source, target = body.get("source_branch"), body.get("target_branch")
            if source not in self.files or target not in self.files:
                return self._error(400, "source_branch or target_branch does not exist")
            if not str(body.get("title", "")).strip():
                return self._error(400, "title is missing")
            for existing in self.mrs.values():
                if existing.source == source and existing.state == "opened":
                    return self._error(
                        409,
                        [
                            "Another open merge request already exists for this "
                            f"source branch: !{existing.iid}"
                        ],
                    )
            iid = next(self._n.mr)
            mr = MergeRequest(
                iid,
                source,
                target,
                body["title"],
                str(body.get("description", "")),
                [x for x in str(body.get("labels", "")).split(",") if x],
                web_url=f"{WEB}/-/merge_requests/{iid}",
            )
            self.mrs[iid] = mr
            await self._mr_hook(mr)
            self._start_mr_pipeline(mr)
            return JSONResponse(
                {
                    "iid": iid,
                    "id": 9000 + iid,
                    "state": mr.state,
                    "title": mr.title,
                    "web_url": mr.web_url,
                    "source_branch": source,
                    "target_branch": target,
                },
                status_code=201,
            )

        async def get_mr(request: Request) -> Response:
            if self._unauthorised(request):
                return self._error(401, "401 Unauthorized")
            mr = self.mrs.get(int(request.path_params["iid"]))
            if mr is None:
                return self._error(404, "404 Not found")
            return JSONResponse(
                {
                    "iid": mr.iid,
                    "state": mr.state,
                    "web_url": mr.web_url,
                    "merge_commit_sha": mr.merge_sha or None,
                    "squash_commit_sha": None,
                    "sha": mr.head_sha or self.heads.get(mr.source, ""),
                }
            )

        async def list_pipelines(request: Request) -> Response:
            if self._unauthorised(request):
                return self._error(401, "401 Unauthorized")
            sha, ref = request.query_params.get("sha"), request.query_params.get("ref")
            found = [
                {
                    "id": p.id,
                    "sha": p.sha,
                    "ref": p.ref,
                    "status": p.status,
                    "source": p.source,
                    "web_url": f"{WEB}/-/pipelines/{p.id}",
                }
                for p in sorted(self.pipelines.values(), key=lambda p: -p.id)
                if (not sha or p.sha == sha) and (not ref or p.ref == ref)
            ]
            return JSONResponse(found)

        async def pipeline_jobs(request: Request) -> Response:
            if self._unauthorised(request):
                return self._error(401, "401 Unauthorized")
            pipeline = self.pipelines.get(int(request.path_params["pid"]))
            if pipeline is None:
                return self._error(404, "404 Not found")
            scopes = request.query_params.getlist("scope[]")
            return JSONResponse(
                [
                    self._job_json(j)
                    for j in pipeline.jobs
                    if not scopes or j.status in scopes
                ]
            )

        def find_job(job_id: int) -> tuple[Pipeline, Job] | None:
            for p in self.pipelines.values():
                for j in p.jobs:
                    if j.id == job_id:
                        return p, j
            return None

        async def trace(request: Request) -> Response:
            if self._unauthorised(request):
                return self._error(401, "401 Unauthorized")
            found = find_job(int(request.path_params["jid"]))
            if found is None:
                return self._error(404, "404 Not found")
            return PlainTextResponse(found[1].trace)

        async def play(request: Request) -> Response:
            if self._unauthorised(request):
                return self._error(401, "401 Unauthorized")
            found = find_job(int(request.path_params["jid"]))
            if found is None:
                return self._error(404, "404 Not found")
            pipeline, job = found
            if job.status != "manual":
                return self._error(400, "400 Bad request - Unplayable Job")
            if job.name == "deploy-production" and not self.production_allowed:
                return self._error(403, "403 Forbidden")
            job.status = "pending"
            self._spawn(self._deploy(pipeline, job))
            return JSONResponse(self._job_json(job))

        return [
            Route(f"{base}/repository/tree", tree, methods=["GET"]),
            Route(
                f"{base}/repository/files/{{file_path:path}}/raw",
                raw_file,
                methods=["GET"],
            ),
            Route(f"{base}/repository/commits", commit, methods=["POST"]),
            Route(f"{base}/merge_requests", open_mr, methods=["POST"]),
            Route(f"{base}/merge_requests/{{iid:int}}", get_mr, methods=["GET"]),
            Route(f"{base}/pipelines", list_pipelines, methods=["GET"]),
            Route(f"{base}/pipelines/{{pid:int}}/jobs", pipeline_jobs, methods=["GET"]),
            Route(f"{base}/jobs/{{jid:int}}/trace", trace, methods=["GET"]),
            Route(f"{base}/jobs/{{jid:int}}/play", play, methods=["POST"]),
        ]

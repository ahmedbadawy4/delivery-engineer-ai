"""The workflow: chat request -> ticket -> merge request -> pipeline -> deploys.

The code decides every step. The model is used for three jobs only: reading the
request (intake), writing the change, and fixing a change whose pipeline failed.
It has no write access: the workflow checks what it proposes (guard.py), commits
it, and a person reviews and merges the merge request in GitLab.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any

from . import prompts
from .clients.gitlab import GitLabClient
from .clients.http import ApiError
from .clients.jira import JiraClient, adf
from .clients.slack import SlackClient
from .config import Settings
from .guard import ChangeRejected, FileChange, check_changes
from .model import Model, ModelError, ToolCall, ToolResult, ToolSpec, Turn
from .store import Request, State, Store
from .tools import AUTHOR_TOOLS, TRIAGE_TOOLS

log = logging.getLogger("delivery_engineer_ai")

LOG_TAIL_CHARS = 6000
NUDGE = "Reply by calling one of the tools. Plain text is not read."


@dataclass(frozen=True)
class Ticket:
    title: str
    description: str
    criteria: list[str]


def slugify(text: str, limit: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:limit].strip("-") or "change"


def link(url: str, text: str) -> str:
    return f"<{url}|{text}>"


def mr_link(record: Request) -> str:
    return link(record.mr_url, f"!{record.mr_iid}")


class Workflow:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        slack: SlackClient,
        jira: JiraClient,
        gitlab: GitLabClient,
        model: Model,
    ) -> None:
        self.s = settings
        self.store = store
        self.slack = slack
        self.jira = jira
        self.gitlab = gitlab
        self.model = model
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._bot_user = ""

    # --- plumbing --------------------------------------------------------

    def _lock(self, channel: str, thread_ts: str) -> asyncio.Lock:
        return self._locks.setdefault((channel, thread_ts), asyncio.Lock())

    async def _say(self, record: Request, text: str, blocks: Any = None) -> None:
        try:
            await self.slack.post(record.channel, text, record.thread_ts, blocks)
        except ApiError as exc:
            log.warning("could not post to slack: %s", exc)

    async def _best_effort(self, what: str, work: Awaitable[Any]) -> Any:
        """Run a side effect that must not stop the workflow if it fails."""
        try:
            return await work
        except ApiError as exc:
            log.warning("%s failed: %s", what, exc)
            return None

    async def _bot_user_id(self) -> str:
        if not self._bot_user:
            self._bot_user = await self.slack.bot_user_id()
        return self._bot_user

    # --- Slack -----------------------------------------------------------

    async def on_slack_message(self, event: dict[str, Any]) -> None:
        """A mention, or a reply in a thread. Starts or continues intake."""
        channel = event.get("channel", "")
        user = event.get("user", "")
        ts = event.get("ts", "")
        # Ignore bots (including this one), edits and deletions.
        if not (channel and user and ts) or event.get("bot_id") or event.get("subtype"):
            return
        thread_ts = event.get("thread_ts") or ts
        mentioned = event.get("type") == "app_mention"
        async with self._lock(channel, thread_ts):
            record = self.store.by_thread(channel, thread_ts)
            if record is None and not mentioned:
                return  # chatter in a thread the bot is not part of
            # Slack sends a "message" and an "app_mention" event for one message,
            # in either order. Only the first that gets this far is handled, and
            # one that is ignored above must not use up the key.
            if record is not None and record.state is not State.INTAKE:
                if mentioned and not self.store.already_seen(f"status:{channel}:{ts}"):
                    await self._say(record, self._status_text(record))
                return
            if self.store.already_seen(f"message:{channel}:{ts}"):
                return
            if record is None:
                record = self.store.create(channel, thread_ts, user)
            try:
                await self._triage(record)
            except ModelError as exc:
                log.warning("model failed in intake: %s", exc)
                await self._say(
                    record, "I could not read that request just now. Please try again."
                )
            except ApiError as exc:
                log.warning("intake failed: %s", exc)
                await self._say(
                    record,
                    f"I could not finish that: {exc.service} returned {exc.status}.",
                )

    def _status_text(self, record: Request) -> str:
        where = {
            State.WORKING: "I am writing the change",
            State.MR_OPEN: f"the merge request is open: {record.mr_url}",
            State.MERGED: "the change is merged and the pipeline is deploying it",
            State.DONE: "it has been deployed everywhere",
            State.NEEDS_HUMAN: "it needs a person, see my earlier message",
            State.CANCELLED: "I stopped working on it",
        }[record.state]
        ticket = f"{record.jira_key}: " if record.jira_key else ""
        return f"{ticket}{where}."

    async def _tool_reply(
        self, system: str, turns: list[Turn], tools: list[ToolSpec]
    ) -> Turn:
        """Ask the model and insist on a tool call.

        Forcing a tool is not possible on every model, so when the first reply is
        plain text the model is told once to use a tool. The nudge is added to
        `turns`, so the caller sends it on with the rest of the conversation.
        """
        reply = await self.model.respond(system, turns, tools, require_tool=True)
        if reply.tool_calls:
            return reply
        turns.append(reply)
        turns.append(Turn("user", NUDGE))
        reply = await self.model.respond(system, turns, tools, require_tool=True)
        if not reply.tool_calls:
            raise ModelError("the model called no tool")
        return reply

    async def _triage(self, record: Request) -> None:
        messages = await self.slack.thread(record.channel, record.thread_ts)
        thread = prompts.format_thread(messages, await self._bot_user_id())
        reply = await self._tool_reply(
            prompts.TRIAGE_SYSTEM,
            [Turn("user", prompts.triage_message(thread))],
            TRIAGE_TOOLS,
        )
        call = reply.tool_calls[0]
        if call.name == "ask_questions":
            await self._ask(record, call)
        elif call.name == "decline":
            self.store.update(record.id, state=State.CANCELLED)
            await self._say(
                record, str(call.input.get("reason", "I cannot help here."))
            )
        elif call.name == "submit_request":
            await self._open_ticket(record, call)

    async def _ask(self, record: Request, call: ToolCall) -> None:
        rounds = record.clarify_rounds + 1
        if rounds > self.s.max_clarify_rounds:
            self.store.update(record.id, state=State.NEEDS_HUMAN)
            await self._say(
                record,
                "I still do not have enough to write a ticket. "
                "Please open one in Jira, or start a new thread with more detail.",
            )
            return
        questions = [str(q) for q in call.input.get("questions", [])][:3]
        self.store.update(record.id, clarify_rounds=rounds)
        await self._say(
            record,
            "Before I start, I need to know:\n"
            + "\n".join(f"- {q}" for q in questions),
        )

    async def _open_ticket(self, record: Request, call: ToolCall) -> None:
        data = call.input
        title = str(data.get("title", "")).strip()
        description = str(data.get("description", "")).strip()
        if not title or not description:
            raise ModelError("the ticket had no title or description")
        criteria = [str(c) for c in data.get("acceptance_criteria", [])]
        kind = str(data.get("kind", "chore"))
        body = adf(
            [description, f"Requested in Slack by user {record.requester}."],
            criteria,
            "Acceptance criteria",
        )
        key = await self.jira.create_issue(
            self.s.jira_project,
            self.s.jira_issue_type,
            title,
            body,
            ["chat-request", kind],
        )
        record = self.store.update(
            record.id, jira_key=key, title=title, state=State.WORKING
        )
        await self._say(
            record,
            f"Created {link(self.jira.issue_url(key), key)}: {title}. "
            "I am writing the change now.",
        )
        await self._author(record, Ticket(title, description, criteria))

    # --- writing the change ---------------------------------------------

    async def _author(self, record: Request, ticket: Ticket) -> None:
        tree, truncated = await self.gitlab.tree(self.s.target_branch)
        first = prompts.author_message(
            record.jira_key,
            ticket.title,
            ticket.description,
            ticket.criteria,
            tree,
            self.s.target_branch,
            tree_truncated=truncated,
        )
        try:
            outcome = await self._model_changes(
                prompts.AUTHOR_SYSTEM, first, ref=self.s.target_branch
            )
        except ModelError as exc:
            log.warning("model failed while writing the change: %s", exc)
            await self._hand_over(record, "the model could not produce a change")
            return
        if isinstance(outcome, str):
            await self._hand_over(record, outcome)
            return
        changes, message, summary = outcome
        branch = f"chat/{record.jira_key}-{slugify(ticket.title)}"
        # Remember the branch first: GitLab can send the pipeline event before
        # the merge request call has returned.
        record = self.store.update(record.id, branch=branch)
        try:
            await self.gitlab.commit(
                branch, message, changes, start_branch=self.s.target_branch
            )
            mr = await self.gitlab.open_merge_request(
                branch,
                self.s.target_branch,
                f"{record.jira_key}: {ticket.title}",
                self._mr_description(record, summary),
                ["chat-request"],
            )
        except ApiError as exc:
            log.warning("could not open the merge request: %s", exc)
            await self._hand_over(
                record, f"GitLab refused the change ({exc.status}); nothing was merged"
            )
            return
        record = self.store.update(
            record.id,
            state=State.MR_OPEN,
            branch=branch,
            mr_iid=mr["iid"],
            mr_url=mr["web_url"],
            changed_paths="\n".join(c.path for c in changes),
        )
        await self._say(
            record,
            f"Opened merge request {link(mr['web_url'], '!' + str(mr['iid']))} "
            f"for {record.jira_key}.\n{summary}\n"
            "The pipeline is running. A person reviews and merges it. I never merge.",
        )
        key = record.jira_key
        await self._best_effort(
            "jira comment",
            self.jira.comment(key, adf([f"Merge request opened: {mr['web_url']}"])),
        )
        await self._best_effort(
            "jira link", self.jira.link(key, mr["web_url"], "Merge request")
        )
        await self._best_effort(
            "jira transition",
            self.jira.transition(key, self.s.jira_transition_started),
        )

    def _mr_description(self, record: Request, summary: str) -> str:
        return (
            f"{summary}\n\nJira: {self.jira.issue_url(record.jira_key)}\n\n"
            "---\nOpened by delivery-engineer-ai from a Slack request. "
            "The bot does not merge or deploy this on its own: review the diff and "
            "the pipeline before you merge."
        )

    async def _model_changes(
        self, system: str, first_message: str, *, ref: str
    ) -> tuple[list[FileChange], str, str] | str:
        """Run the tool loop. Returns the accepted change, or a reason to stop."""
        turns = [Turn("user", first_message)]
        for _ in range(self.s.max_tool_turns):
            reply = await self._tool_reply(system, turns, AUTHOR_TOOLS)
            turns.append(reply)
            results: list[ToolResult] = []
            for call in reply.tool_calls:
                if call.name == "ask_for_help":
                    return str(call.input.get("reason", "it needs a person"))
                if call.name == "read_file":
                    results.append(await self._read_file(call, ref))
                elif call.name == "propose_changes":
                    try:
                        changes = check_changes(call.input.get("files"), self.s)
                        await self._check_against_repo(changes, ref)
                    except ChangeRejected as exc:
                        results.append(ToolResult(call.id, f"Rejected: {exc}", True))
                        continue
                    message = str(call.input.get("commit_message") or "Update").strip()
                    summary = str(call.input.get("summary") or "").strip()
                    return changes, message[:200], summary or message[:200]
                else:
                    results.append(
                        ToolResult(call.id, f"Unknown tool {call.name}", True)
                    )
            turns.append(Turn("tool", results=tuple(results)))
        return f"I could not finish in {self.s.max_tool_turns} steps"

    async def _read_file(self, call: ToolCall, ref: str) -> ToolResult:
        path = str(call.input.get("path", ""))
        content = await self.gitlab.file(path, ref)
        if content is None:
            return ToolResult(call.id, f"{path} does not exist on {ref}", True)
        if len(content.encode("utf-8")) > self.s.max_file_bytes:
            return ToolResult(call.id, f"{path} is too large to read", True)
        return ToolResult(call.id, content)

    async def _check_against_repo(self, changes: list[FileChange], ref: str) -> None:
        for change in changes:
            exists = await self.gitlab.file(change.path, ref) is not None
            if change.action == "create" and exists:
                raise ChangeRejected(f"{change.path} already exists; use update")
            if change.action in ("update", "delete") and not exists:
                raise ChangeRejected(f"{change.path} does not exist; use create")

    async def _hand_over(self, record: Request, reason: str) -> None:
        self.store.update(record.id, state=State.NEEDS_HUMAN)
        ticket = f" {self.jira.issue_url(record.jira_key)}" if record.jira_key else ""
        await self._say(
            record,
            f"I stopped: {reason}. A person needs to take this one.{ticket}",
        )
        if record.jira_key:
            await self._best_effort(
                "jira comment",
                self.jira.comment(
                    record.jira_key, adf([f"The assistant stopped: {reason}."])
                ),
            )

    # --- GitLab events ---------------------------------------------------

    async def on_gitlab_event(self, kind: str, payload: dict[str, Any]) -> None:
        handler = {
            "pipeline": self._on_pipeline,
            "merge_request": self._on_merge_request,
            "deployment": self._on_deployment,
        }.get(kind)
        if handler is None:
            return
        try:
            await handler(payload)
        except (ApiError, ModelError) as exc:
            log.warning("gitlab %s event failed: %s", kind, exc)

    async def _on_pipeline(self, payload: dict[str, Any]) -> None:
        attrs = payload.get("object_attributes", {})
        status = attrs.get("status", "")
        if status not in ("success", "failed"):
            return
        mr = payload.get("merge_request") or {}
        record = self.store.by_mr(int(mr.get("iid") or 0)) or self.store.by_branch(
            str(attrs.get("ref", ""))
        )
        if record is None:
            if status == "failed" and attrs.get("ref") == self.s.target_branch:
                await self._on_main_failure(payload)
            return
        if self.store.already_seen(f"pipeline:{attrs.get('id')}:{status}"):
            return
        async with self._lock(record.channel, record.thread_ts):
            record = self.store.get(record.id)
            if record is None or record.state is not State.MR_OPEN:
                return
            if status == "success":
                await self._say(
                    record,
                    f"The pipeline passed for {mr_link(record)}. "
                    "It is ready for review.",
                )
                return
            failed = [
                b
                for b in payload.get("builds", [])
                if b.get("status") == "failed" and not b.get("allow_failure")
            ]
            await self._repair(record, failed)

    async def _on_main_failure(self, payload: dict[str, Any]) -> None:
        """The pipeline of a merged change failed on the target branch."""
        attrs = payload.get("object_attributes", {})
        record = self._find_by_sha(str(attrs.get("sha", ""))[:8])
        if record is None or self.store.already_seen(f"main-failed:{attrs.get('id')}"):
            return
        web = (payload.get("project") or {}).get("web_url", "")
        url = attrs.get("url") or f"{web}/-/pipelines/{attrs.get('id')}"
        async with self._lock(record.channel, record.thread_ts):
            await self._say(
                record,
                f"The pipeline on {self.s.target_branch} failed after the merge: "
                f"{url}. Nothing was deployed. A person needs to look.",
            )
        await self._best_effort(
            "jira comment",
            self.jira.comment(
                record.jira_key, adf([f"The pipeline after the merge failed: {url}"])
            ),
        )

    async def _repair(self, record: Request, failed: list[dict[str, Any]]) -> None:
        job = failed[0] if failed else {}
        name = str(job.get("name", "a job"))
        if record.repair_attempts >= self.s.max_repair_attempts or not job:
            self.store.update(record.id, state=State.NEEDS_HUMAN)
            await self._say(
                record,
                f"The pipeline failed in {name} and I could not fix it "
                f"({record.repair_attempts} attempts). "
                f"A person needs to look at {record.mr_url}.",
            )
            return
        attempt = record.repair_attempts + 1
        record = self.store.update(record.id, repair_attempts=attempt)
        log_text = (await self.gitlab.trace(int(job["id"])))[-LOG_TAIL_CHARS:]
        first = prompts.repair_message(
            record.jira_key,
            record.title,
            name,
            log_text,
            record.changed_paths.splitlines(),
            attempt,
            self.s.max_repair_attempts,
        )
        try:
            outcome = await self._model_changes(
                prompts.REPAIR_SYSTEM, first, ref=record.branch
            )
        except ModelError as exc:
            log.warning("model failed while repairing: %s", exc)
            outcome = "the model could not produce a fix"
        if isinstance(outcome, str):
            await self._hand_over(record, outcome)
            return
        changes, message, summary = outcome
        await self.gitlab.commit(record.branch, message, changes)
        paths = sorted(
            set(record.changed_paths.splitlines()) | {c.path for c in changes}
        )
        self.store.update(record.id, changed_paths="\n".join(paths))
        await self._say(
            record,
            f"The pipeline failed in {name}. Fix attempt {attempt} of "
            f"{self.s.max_repair_attempts} is pushed: {summary}",
        )

    async def _on_merge_request(self, payload: dict[str, Any]) -> None:
        attrs = payload.get("object_attributes", {})
        if attrs.get("state") != "merged":
            return
        record = self.store.by_mr(int(attrs.get("iid") or 0))
        if record is None or self.store.already_seen(
            f"merged:{attrs.get('id')}:{record.id}"
        ):
            return
        # The hook does not carry the merge commit, so ask GitLab for it.
        mr = await self.gitlab.merge_request(record.mr_iid)
        shas = {
            str(mr.get(k) or "")
            for k in ("merge_commit_sha", "squash_commit_sha", "sha")
        } - {""}
        async with self._lock(record.channel, record.thread_ts):
            record = self.store.update(
                record.id, state=State.MERGED, merge_sha=" ".join(sorted(shas))
            )
            who = (payload.get("user") or {}).get("name", "a reviewer")
            await self._say(
                record,
                f"{who} merged {mr_link(record)}. "
                f"The pipeline deploys to {self.s.environments[0]} next.",
            )
        await self._best_effort(
            "jira comment",
            self.jira.comment(record.jira_key, adf([f"Merged: {record.mr_url}"])),
        )

    def _find_by_sha(self, short_sha: str) -> Request | None:
        if len(short_sha) < 7:
            return None
        return next(
            (
                r
                for r in self.store.merged()
                if any(sha.startswith(short_sha) for sha in r.merge_sha.split())
            ),
            None,
        )

    async def _on_deployment(self, payload: dict[str, Any]) -> None:
        status = payload.get("status", "")
        env = str(payload.get("environment", ""))
        if (
            status not in ("success", "failed", "canceled", "blocked")
            or env not in self.s.environments
        ):
            return
        record = self._find_by_sha(str(payload.get("short_sha", "")))
        if record is None:
            return
        if self.store.already_seen(
            f"deployment:{payload.get('deployment_id')}:{status}"
        ):
            return
        job_url = str(payload.get("deployable_url") or "")
        where = f": {job_url}" if job_url else ""
        async with self._lock(record.channel, record.thread_ts):
            record = self.store.get(record.id)
            if record is None:
                return
            if status != "success":
                text = {
                    "failed": f"The deploy to {env} failed{where}. "
                    "A person needs to look.",
                    "canceled": f"The deploy to {env} was canceled{where}.",
                    "blocked": f"The deploy to {env} is waiting for an approval "
                    f"in GitLab{where}.",
                }[status]
                await self._say(record, text)
                await self._best_effort(
                    "jira comment", self.jira.comment(record.jira_key, adf([text]))
                )
                return
            done = [e for e in record.deployed_to.split(",") if e]
            if env not in done:
                done.append(env)
            record = self.store.update(record.id, deployed_to=",".join(done))
            await self._after_deploy(record, env)

    async def _after_deploy(self, record: Request, env: str) -> None:
        envs = list(self.s.environments)
        position = envs.index(env)
        await self._best_effort(
            "jira comment",
            self.jira.comment(record.jira_key, adf([f"Deployed to {env}."])),
        )
        if position == len(envs) - 1:
            self.store.update(record.id, state=State.DONE)
            await self._best_effort(
                "jira transition",
                self.jira.transition(record.jira_key, self.s.jira_transition_done),
            )
            await self._say(record, f"Deployed to {env}. {record.jira_key} is done.")
            return
        following = envs[position + 1]
        if following in self.s.bot_may_deploy and self.s.slack_approvers:
            value = json.dumps({"request": record.id, "env": following})
            text = f"Deployed to {env}. Deploy to {following} next?"
            blocks = [
                {"type": "section", "text": {"type": "mrkdwn", "text": text}},
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {
                                "type": "plain_text",
                                "text": f"Deploy to {following}",
                            },
                            "style": "primary",
                            "action_id": f"deploy:{following}",
                            "value": value,
                        }
                    ],
                },
            ]
            await self._say(record, text, blocks)
        else:
            await self._say(
                record,
                f"Deployed to {env}. {following} is started by a person in GitLab: "
                f"{record.mr_url}",
            )

    # --- Slack button ----------------------------------------------------

    async def on_slack_action(self, payload: dict[str, Any]) -> None:
        """A click on a deploy button."""
        user = (payload.get("user") or {}).get("id", "")
        actions = payload.get("actions") or []
        channel = (payload.get("channel") or {}).get("id", "")
        message_ts = (payload.get("message") or {}).get("ts", "")
        if not actions or not str(actions[0].get("action_id", "")).startswith(
            "deploy:"
        ):
            return
        try:
            value = json.loads(actions[0].get("value", ""))
            record = self.store.get(int(value["request"]))
            env = str(value["env"])
        except (ValueError, KeyError, TypeError):
            return
        if record is None:
            return
        if user not in self.s.slack_approvers:
            await self._say(
                record, f"<@{user}> is not on the list of people who can deploy."
            )
            return
        if env not in self.s.bot_may_deploy or env not in self.s.environments:
            await self._say(
                record, f"I do not deploy to {env}. A person does that in GitLab."
            )
            return
        if self.store.already_seen(f"deploy-click:{record.id}:{env}"):
            return
        async with self._lock(record.channel, record.thread_ts):
            try:
                await self._play(record, env)
            except ApiError as exc:
                self.store.forget(f"deploy-click:{record.id}:{env}")
                log.warning("could not start the %s deploy: %s", env, exc)
                await self._say(
                    record,
                    f"GitLab did not start the deploy to {env} ({exc.status}). "
                    "Run it in GitLab.",
                )
                return
            if channel and message_ts:
                await self._best_effort(
                    "slack update",
                    self.slack.update(
                        channel, message_ts, f"Deploy to {env} started by <@{user}>."
                    ),
                )
            await self._say(record, f"<@{user}> started the deploy to {env}.")

    async def _play(self, record: Request, env: str) -> None:
        shas = record.merge_sha.split()
        pipelines: list[dict[str, Any]] = []
        for sha in shas:
            pipelines = await self.gitlab.pipelines(sha=sha, ref=self.s.target_branch)
            if pipelines:
                break
        if not pipelines:
            raise ApiError("gitlab", 404, "no pipeline for the merged commit")
        jobs = await self.gitlab.jobs(int(pipelines[0]["id"]), manual_only=True)
        job = next(
            (
                j
                for j in jobs
                if j.get("name") == f"deploy-{env}" and j.get("status") == "manual"
            ),
            None,
        )
        if job is None:
            raise ApiError("gitlab", 404, f"no manual job deploy-{env}")
        await self.gitlab.play(int(job["id"]))

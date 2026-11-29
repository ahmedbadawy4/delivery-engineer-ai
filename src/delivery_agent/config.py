"""Settings, read from environment variables."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass


def _csv(value: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    if value is None:
        return default
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _flag(value: str | None) -> bool | None:
    """True or False when the variable is set, None when it is not."""
    if value is None or not value.strip():
        return None
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    # Slack
    slack_token: str = ""
    slack_signing_secret: str = ""
    slack_api_url: str = "https://slack.com/api"
    # Slack user ids that may start a deploy from a button. Empty: nobody.
    slack_approvers: tuple[str, ...] = ()

    # Jira Cloud
    jira_url: str = ""
    jira_email: str = ""
    jira_token: str = ""
    jira_project: str = ""
    jira_issue_type: str = "Task"
    # Transition names. An empty name means "do not move the ticket".
    jira_transition_started: str = "In Progress"
    jira_transition_done: str = "Done"

    # GitLab
    gitlab_url: str = "https://gitlab.com"
    gitlab_token: str = ""
    gitlab_project: str = ""
    gitlab_webhook_secret: str = ""
    target_branch: str = "main"

    # What the model may change
    protected_paths: tuple[str, ...] = (".gitlab-ci.yml", ".gitlab/")
    allowed_prefixes: tuple[str, ...] = ()
    max_files: int = 10
    max_file_bytes: int = 100_000

    # Environments, in the order a change moves through them. The pipeline
    # deploys the first one by itself after a merge. The others are manual jobs.
    environments: tuple[str, ...] = ("dev", "staging", "production")
    # Environments the bot may start from a Slack button. Production is never
    # in this list by default: a person runs it in GitLab.
    bot_may_deploy: tuple[str, ...] = ("staging",)

    # Limits on the loops
    max_clarify_rounds: int = 3
    max_repair_attempts: int = 2
    max_tool_turns: int = 8

    # Storage and model
    db_path: str = "data/state.db"
    # "bedrock", "openai_compatible" (a self-hosted server such as vLLM) or
    # "scripted" (replays recorded replies, for tests and demos)
    model_provider: str = "bedrock"
    model_id: str = ""  # Bedrock model id, or the model name the server serves
    model_max_tokens: int = 16000
    # Force a tool call. Unset means the provider's default: off for Bedrock
    # (newer Claude models reject it) and on for a self-hosted server (vLLM
    # supports it). When off, the workflow asks again if no tool is called.
    model_force_tool: bool | None = None
    # Self-hosted server: base URL including /v1, an optional key, a timeout in
    # seconds, and JSON merged into every request (for example
    # {"chat_template_kwargs": {"enable_thinking": false}, "temperature": 0.2}).
    model_base_url: str = ""
    model_api_key: str = ""
    model_timeout_seconds: float = 120.0
    model_request_extra: str = ""
    script_path: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        e = os.environ if env is None else env
        d = cls()
        return cls(
            slack_token=e.get("SLACK_BOT_TOKEN", d.slack_token),
            slack_signing_secret=e.get("SLACK_SIGNING_SECRET", d.slack_signing_secret),
            slack_api_url=e.get("SLACK_API_URL", d.slack_api_url).rstrip("/"),
            slack_approvers=_csv(e.get("SLACK_APPROVER_IDS"), d.slack_approvers),
            jira_url=e.get("JIRA_URL", d.jira_url).rstrip("/"),
            jira_email=e.get("JIRA_EMAIL", d.jira_email),
            jira_token=e.get("JIRA_API_TOKEN", d.jira_token),
            jira_project=e.get("JIRA_PROJECT_KEY", d.jira_project),
            jira_issue_type=e.get("JIRA_ISSUE_TYPE", d.jira_issue_type),
            jira_transition_started=e.get(
                "JIRA_TRANSITION_STARTED", d.jira_transition_started
            ),
            jira_transition_done=e.get("JIRA_TRANSITION_DONE", d.jira_transition_done),
            gitlab_url=e.get("GITLAB_URL", d.gitlab_url).rstrip("/"),
            gitlab_token=e.get("GITLAB_TOKEN", d.gitlab_token),
            gitlab_project=e.get("GITLAB_PROJECT", d.gitlab_project),
            gitlab_webhook_secret=e.get(
                "GITLAB_WEBHOOK_SECRET", d.gitlab_webhook_secret
            ),
            target_branch=e.get("GITLAB_TARGET_BRANCH", d.target_branch),
            protected_paths=_csv(e.get("PROTECTED_PATHS"), d.protected_paths),
            allowed_prefixes=_csv(e.get("ALLOWED_PATH_PREFIXES"), d.allowed_prefixes),
            max_files=int(e.get("MAX_FILES", d.max_files)),
            max_file_bytes=int(e.get("MAX_FILE_BYTES", d.max_file_bytes)),
            environments=_csv(e.get("ENVIRONMENTS"), d.environments),
            bot_may_deploy=_csv(e.get("BOT_MAY_DEPLOY"), d.bot_may_deploy),
            max_clarify_rounds=int(e.get("MAX_CLARIFY_ROUNDS", d.max_clarify_rounds)),
            max_repair_attempts=int(
                e.get("MAX_REPAIR_ATTEMPTS", d.max_repair_attempts)
            ),
            max_tool_turns=int(e.get("MAX_TOOL_TURNS", d.max_tool_turns)),
            db_path=e.get("DB_PATH", d.db_path),
            model_provider=e.get("MODEL_PROVIDER", d.model_provider),
            model_id=e.get("MODEL_ID", d.model_id),
            model_max_tokens=int(e.get("MODEL_MAX_TOKENS", d.model_max_tokens)),
            model_force_tool=_flag(e.get("MODEL_FORCE_TOOL")),
            model_base_url=e.get("MODEL_BASE_URL", d.model_base_url).rstrip("/"),
            model_api_key=e.get("MODEL_API_KEY", d.model_api_key),
            model_timeout_seconds=float(
                e.get("MODEL_TIMEOUT_SECONDS", d.model_timeout_seconds)
            ),
            model_request_extra=e.get("MODEL_REQUEST_EXTRA", d.model_request_extra),
            script_path=e.get("MODEL_SCRIPT_PATH", d.script_path),
        )

    def problems(self) -> list[str]:
        """Everything wrong with the settings, as sentences. Empty when fine."""
        found = [f"{name} is not set" for name in self.missing()]
        if not self.environments:
            found.append("ENVIRONMENTS is empty")
        elif self.environments[-1] in self.bot_may_deploy:
            found.append(
                f"BOT_MAY_DEPLOY must not include {self.environments[-1]!r}, the last "
                "environment: that deploy is always done by a person in GitLab"
            )
        if self.model_request_extra:
            try:
                extra = json.loads(self.model_request_extra)
            except ValueError:
                extra = None
            if not isinstance(extra, dict):
                found.append("MODEL_REQUEST_EXTRA must be a JSON object")
        unknown = [e for e in self.bot_may_deploy if e not in self.environments]
        if unknown:
            found.append(f"BOT_MAY_DEPLOY names unknown environments: {unknown}")
        if self.environments and self.environments[0] in self.bot_may_deploy:
            found.append(
                f"BOT_MAY_DEPLOY must not include {self.environments[0]!r}: "
                "the pipeline deploys the first environment by itself"
            )
        return found

    def missing(self) -> list[str]:
        """Names of required settings that are empty."""
        required = {
            "SLACK_BOT_TOKEN": self.slack_token,
            "SLACK_SIGNING_SECRET": self.slack_signing_secret,
            "JIRA_URL": self.jira_url,
            "JIRA_EMAIL": self.jira_email,
            "JIRA_API_TOKEN": self.jira_token,
            "JIRA_PROJECT_KEY": self.jira_project,
            "GITLAB_TOKEN": self.gitlab_token,
            "GITLAB_PROJECT": self.gitlab_project,
            "GITLAB_WEBHOOK_SECRET": self.gitlab_webhook_secret,
        }
        if self.model_provider == "bedrock":
            required["MODEL_ID"] = self.model_id
        if self.model_provider == "openai_compatible":
            required["MODEL_ID"] = self.model_id
            required["MODEL_BASE_URL"] = self.model_base_url
        if self.model_provider == "scripted":
            required["MODEL_SCRIPT_PATH"] = self.script_path
        return [name for name, value in required.items() if not value]

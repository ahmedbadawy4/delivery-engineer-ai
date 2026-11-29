"""Checks on requests that arrive from Slack and GitLab."""

from __future__ import annotations

import hashlib
import hmac
import time

SLACK_TOLERANCE_SECONDS = 300


def slack_signature(secret: str, timestamp: str, body: bytes) -> str:
    """The `X-Slack-Signature` value Slack would send for this request."""
    base = b"v0:" + timestamp.encode() + b":" + body
    return "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


def verify_slack(
    secret: str,
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    *,
    now: float | None = None,
) -> bool:
    """True when the request is signed with `secret` and is recent."""
    if not secret or not timestamp or not signature:
        return False
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    current = time.time() if now is None else now
    if abs(current - sent_at) > SLACK_TOLERANCE_SECONDS:
        return False
    return hmac.compare_digest(slack_signature(secret, timestamp, body), signature)


def verify_gitlab_token(secret: str, header_value: str | None) -> bool:
    """GitLab sends the secret token it was given in `X-Gitlab-Token`."""
    if not secret or not header_value:
        return False
    return hmac.compare_digest(secret.encode(), header_value.encode())

"""Checks on a change the model proposes, before anything is committed.

The model has no write access. It can only hand back a list of file changes,
and this module decides whether the list is acceptable. A rejected change goes
back to the model with the reason, so it can correct itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .config import Settings

ACTIONS = ("create", "update", "delete")


class ChangeRejected(Exception):
    """The proposed change is not acceptable. The message is safe to show the model."""


@dataclass(frozen=True)
class FileChange:
    path: str
    action: str  # create, update or delete
    content: str | None = None


def normalise_path(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ChangeRejected("every change needs a non-empty path")
    path = raw.strip()
    if len(path) > 255 or any(ord(ch) < 32 for ch in path) or "\\" in path:
        raise ChangeRejected(f"{path[:80]!r} is not a valid repository path")
    if path.startswith("/"):
        raise ChangeRejected(f"{path} must be relative to the repository root")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ChangeRejected(f"{path} must not contain empty, '.' or '..' segments")
    if parts[0] == ".git":
        raise ChangeRejected(f"{path} is inside .git")
    return path


def is_protected(path: str, protected: tuple[str, ...]) -> bool:
    for entry in protected:
        if entry.endswith("/"):
            if path.startswith(entry):
                return True
        elif path == entry:
            return True
    return False


def check_changes(raw: Any, settings: Settings) -> list[FileChange]:
    if not isinstance(raw, list) or not raw:
        raise ChangeRejected("propose at least one file change")
    if len(raw) > settings.max_files:
        raise ChangeRejected(
            f"too many files: {len(raw)}; at most {settings.max_files} per change"
        )
    changes: list[FileChange] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ChangeRejected("each change must be an object")
        path = normalise_path(item.get("path"))
        action = item.get("action")
        if action not in ACTIONS:
            raise ChangeRejected(f"{path}: action must be one of {', '.join(ACTIONS)}")
        if path in seen:
            raise ChangeRejected(f"{path} appears twice")
        seen.add(path)
        if is_protected(path, settings.protected_paths):
            raise ChangeRejected(
                f"{path} is protected. Only a person may change it. "
                "Leave it out and say in the summary that it needs a person."
            )
        if settings.allowed_prefixes and not path.startswith(settings.allowed_prefixes):
            raise ChangeRejected(
                f"{path} is outside the allowed paths: "
                f"{', '.join(settings.allowed_prefixes)}"
            )
        content = item.get("content")
        if action == "delete":
            changes.append(FileChange(path, action))
            continue
        if not isinstance(content, str):
            raise ChangeRejected(f"{path}: {action} needs the full new file content")
        if "\x00" in content:
            raise ChangeRejected(f"{path}: binary content is not allowed")
        if len(content.encode("utf-8")) > settings.max_file_bytes:
            raise ChangeRejected(f"{path}: larger than {settings.max_file_bytes} bytes")
        changes.append(FileChange(path, action, content))
    return changes

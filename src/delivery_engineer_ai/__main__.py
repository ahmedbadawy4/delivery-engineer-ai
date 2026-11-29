"""Command line: `serve` runs the agent, `check-config` checks the setup."""

from __future__ import annotations

import logging
import os
import sys

import httpx
import uvicorn

from .config import Settings
from .factory import build


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else "serve"
    settings = Settings.from_env()
    problems = settings.problems()
    if command == "check-config":
        if problems:
            print("\n".join(problems))
            return 1
        print("settings complete")
        return 0
    if command != "serve":
        print("usage: delivery-engineer-ai [serve|check-config]", file=sys.stderr)
        return 2
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    http = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
    app = build(settings, http)
    uvicorn.run(
        app,
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8080")),
        log_level=os.environ.get("LOG_LEVEL", "info").lower(),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

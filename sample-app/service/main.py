"""A small HTTP service. In the demo the chat agent changes this repository."""

import os

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route


async def home(request: Request) -> JSONResponse:
    return JSONResponse(
        {"service": "hello", "environment": os.environ.get("APP_ENV", "local")}
    )


async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


app = Starlette(routes=[Route("/", home), Route("/healthz", healthz)])

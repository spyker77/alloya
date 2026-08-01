from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx


def ok(payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"success": True, **payload})


def form_fields(request: httpx.Request) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}


def router(routes: dict[str, Callable[[httpx.Request], httpx.Response]]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        for suffix, respond in routes.items():
            if request.url.path.endswith(suffix):
                return respond(request)
        raise AssertionError(f"unexpected retailCRM call: {request.method} {request.url.path}")

    return handler

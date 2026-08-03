from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx2


def ok(payload: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(200, json={"success": True, **payload})


def form_fields(request: httpx2.Request) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}


def router(
    routes: dict[str, Callable[[httpx2.Request], httpx2.Response]],
) -> Callable[[httpx2.Request], httpx2.Response]:
    def handler(request: httpx2.Request) -> httpx2.Response:
        for suffix, respond in routes.items():
            if request.url.path.endswith(suffix):
                return respond(request)
        raise AssertionError(f"unexpected retailCRM call: {request.method} {request.url.path}")

    return handler

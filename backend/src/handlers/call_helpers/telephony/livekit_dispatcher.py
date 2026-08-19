import asyncio
import logging
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from livekit import api

from src.config import CONFIG
from src.handlers.call_helpers.telephony.livekit_bridge import report_disposition, run_bridge
from src.logging_config import route_uvicorn_to_root, setup_logging

logger = logging.getLogger(__name__)

SpawnBridge = Callable[[str, str, str, str], Awaitable[None]]


def _to_ws(url: str) -> str:
    # run_bridge connects over ws(s); the configured API URL is http(s) — same host, swap the scheme.
    if url.startswith("https://"):
        return "wss://" + url[len("https://") :]
    if url.startswith("http://"):
        return "ws://" + url[len("http://") :]
    return url


class BridgeDispatcher:
    def __init__(
        self,
        spawn: SpawnBridge,
        url: str | None = None,
        key: str | None = None,
        secret: str | None = None,
    ) -> None:
        self._ws_url = _to_ws(url if url is not None else CONFIG.LIVEKIT_API_URL)
        self._key = key if key is not None else CONFIG.LIVEKIT_API_KEY
        self._secret = secret if secret is not None else CONFIG.LIVEKIT_API_SECRET
        self._spawn = spawn
        self._bridges: dict[str, asyncio.Task] = {}

    def _verifier(self) -> api.WebhookReceiver:
        return api.WebhookReceiver(api.TokenVerifier(self._key, self._secret))

    async def handle_webhook(self, body: bytes, auth_token: str) -> str:
        event = self._verifier().receive(body.decode(), auth_token)  # raises on a bad signature
        await self._route(event)
        return event.event

    async def _route(self, event) -> None:
        room = event.room.name
        if not room:
            return
        if event.event == "room_started":
            self.start_bridge(room)
        elif event.event == "room_finished":
            self.stop_bridge(room)
        elif event.event == "participant_connection_aborted":  # never-connected callee, NOT participant_left
            await self._maybe_report_disposition(event)

    async def _maybe_report_disposition(self, event) -> None:
        p = getattr(event, "participant", None)
        if p is None or not getattr(p, "identity", "").startswith("caller-"):
            return
        await report_disposition(event.room.name, getattr(p, "disconnect_reason", 0))

    def start_bridge(self, room_name: str) -> bool:
        if room_name in self._bridges:
            return False  # already bridging (webhook redelivery, or our own join echoed back)
        self._bridges[room_name] = asyncio.create_task(self._supervise(room_name))
        logger.info(f"dispatched bridge for room '{room_name}' ({len(self._bridges)} active)")
        return True

    async def _supervise(self, room_name: str) -> None:
        try:
            await self._spawn(room_name, self._ws_url, self._key, self._secret)
        except Exception:
            logger.exception(f"bridge for room '{room_name}' crashed")
        finally:
            self._bridges.pop(room_name, None)

    def stop_bridge(self, room_name: str) -> None:
        task = self._bridges.pop(room_name, None)
        if task and not task.done():
            task.cancel()

    @property
    def active(self) -> int:
        return len(self._bridges)


def build_app(dispatcher: BridgeDispatcher) -> FastAPI:
    app = FastAPI()

    @app.post("/livekit/webhook")
    async def webhook(request: Request) -> Response:
        try:
            await dispatcher.handle_webhook(await request.body(), request.headers.get("Authorization", ""))
        except Exception:
            logger.exception("rejected LiveKit webhook")
            return Response(status_code=401)
        return Response(status_code=200)

    return app


def create_app() -> FastAPI:
    setup_logging()
    route_uvicorn_to_root()
    return build_app(BridgeDispatcher(spawn=run_bridge))

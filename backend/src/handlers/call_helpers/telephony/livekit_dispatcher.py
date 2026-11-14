import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable

import httpx2
from fastapi import FastAPI, Request, Response, status
from livekit import api

from src.config import CONFIG
from src.handlers.call_helpers.constants import LIMITS
from src.handlers.call_helpers.telephony.livekit_bridge import report_disposition, run_bridge
from src.handlers.call_helpers.telephony.livekit_sip_trunks import (
    PLATFORM_INBOUND_TRUNK_NAME,
    LiveKitSipTrunkManager,
    is_call_room,
    outbound_call_id,
)
from src.handlers.call_helpers.telephony.livekit_webhook import disconnect_reason_to_end_reason
from src.handlers.drain_token import issue_drain_token, presents_drain_token
from src.logging_config import route_uvicorn_to_root, setup_logging

logger = logging.getLogger(__name__)

SpawnBridge = Callable[[str, str, str, str], Awaitable[None]]


def _to_ws(url: str) -> str:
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
        self._accepting = True

    def _verifier(self) -> api.WebhookReceiver:
        return api.WebhookReceiver(api.TokenVerifier(self._key, self._secret))

    async def handle_webhook(self, body: bytes, auth_token: str) -> str:
        event = self._verifier().receive(body.decode(), auth_token)
        await self._route(event)
        return event.event

    async def _route(self, event) -> None:
        room = event.room.name
        if not room:
            return
        if event.event == "room_started":
            if not is_call_room(room):
                logger.info(f"ignoring room_started for non-call room '{room}'")
                return
            self.start_bridge(room)
        elif event.event == "room_finished":
            self.stop_bridge(room)
        elif event.event in ("participant_connection_aborted", "participant_left") and is_call_room(room):
            await self._maybe_report_disposition(event)

    async def _maybe_report_disposition(self, event) -> None:
        p = getattr(event, "participant", None)
        if p is None or p.kind != api.ParticipantInfo.SIP or not p.identity.startswith("caller-"):
            return
        call_id = outbound_call_id(event.room.name)
        if call_id is None:
            logger.info(f"No outbound call id in room {event.room.name!r} — nothing to report")
            return
        if disconnect_reason_to_end_reason(p.disconnect_reason) is not None:
            await report_disposition(str(call_id), p.disconnect_reason)

    @property
    def accepting(self) -> bool:
        return self._accepting

    def stop_accepting(self) -> None:
        self._accepting = False

    def start_bridge(self, room_name: str) -> bool:
        if not self._accepting:
            logger.info(f"draining, refused a new bridge for room '{room_name}'")
            return False
        if room_name in self._bridges:
            return False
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

    async def stop_all_bridges(self) -> int:
        tasks = [task for task in (self._bridges.pop(room) for room in list(self._bridges)) if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=FORCE_STOP_GRACE_SECONDS)
        return len(tasks)

    def stop_bridge(self, room_name: str) -> None:
        task = self._bridges.pop(room_name, None)
        if task and not task.done():
            task.cancel()

    @property
    def active(self) -> int:
        return len(self._bridges)


DRAIN_POLL_SECONDS = 1.0
DRAIN_DEADLINE_SECONDS = LIMITS.MAX_CALL_LENGTH + 30
FORCE_STOP_GRACE_SECONDS = 5.0
DISPATCH_RULE_RETRY_SECONDS = 30.0


async def reconcile_platform_dispatch_rule() -> bool:
    try:
        rule_id = await LiveKitSipTrunkManager().reconcile_platform_dispatch_rule()
    except Exception:
        logger.exception("platform dispatch rule reconciliation failed; inbound calls land in rooms this pod ignores")
        return False
    if rule_id:
        logger.info(f"platform dispatch rule {rule_id} reconciled to trunk {PLATFORM_INBOUND_TRUNK_NAME!r}")
    return True


async def keep_dispatch_rule_reconciled() -> None:
    while not await reconcile_platform_dispatch_rule():
        await asyncio.sleep(DISPATCH_RULE_RETRY_SECONDS)


@contextlib.asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    reconciler: asyncio.Task | None = None
    if CONFIG.LIVEKIT_API_URL:
        reconciler = asyncio.create_task(keep_dispatch_rule_reconciled())
    try:
        yield
    finally:
        if reconciler is not None:
            reconciler.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reconciler


def build_app(dispatcher: BridgeDispatcher) -> FastAPI:
    app = FastAPI(lifespan=_lifespan)
    app.state.drain_token = issue_drain_token()

    @app.post("/livekit/webhook")
    async def webhook(request: Request) -> Response:
        if not dispatcher.accepting:
            logger.warning("draining, refusing a webhook so LiveKit redelivers it")
            return Response(status_code=503)
        try:
            await dispatcher.handle_webhook(await request.body(), request.headers.get("Authorization", ""))
        except httpx2.HTTPError:
            logger.exception("outbound disposition delivery failed")
            return Response(status_code=503)
        except Exception:
            logger.exception("rejected LiveKit webhook")
            return Response(status_code=401)
        return Response(status_code=200)

    @app.get("/health", include_in_schema=False)
    async def health(response: Response) -> dict[str, int | str]:
        if not dispatcher.accepting:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "draining", "active_bridges": dispatcher.active}
        return {"status": "ok", "active_bridges": dispatcher.active}

    @app.get("/health/drain", include_in_schema=False)
    async def drain(request: Request, response: Response) -> dict[str, int | str]:
        if not presents_drain_token(request):
            response.status_code = status.HTTP_404_NOT_FOUND
            return {"status": "not_found"}
        dispatcher.stop_accepting()
        deadline = asyncio.get_running_loop().time() + DRAIN_DEADLINE_SECONDS
        remaining = -1
        while dispatcher.active and asyncio.get_running_loop().time() < deadline:
            if dispatcher.active != remaining:
                remaining = dispatcher.active
                logger.info(f"draining: {remaining} bridge(s) still live")
            await asyncio.sleep(DRAIN_POLL_SECONDS)
        if dispatcher.active:
            logger.warning(f"drain deadline: force-stopping {dispatcher.active} bridge(s)")
            forced = await dispatcher.stop_all_bridges()
            return {"status": "forced", "forced_bridges": forced}
        return {"status": "drained", "active_bridges": 0}

    return app


def create_app() -> FastAPI:
    setup_logging()
    route_uvicorn_to_root()
    return build_app(BridgeDispatcher(spawn=run_bridge))

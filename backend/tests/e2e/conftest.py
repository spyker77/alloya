import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from datetime import datetime

import httpx2
import orjson
import pytest
import websockets
from livekit import api
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests._transcript import echo_pairs
from tests.e2e.fake_vendor import INTROSPECTION_PORT, RECEIVED_PATH
from tests.e2e.seed import (
    WEB_CALLER_PASSWORD,
    seed_dashboard_user,
    seed_escalating_assistant,
    seed_inbound_assistant,
    seed_inbound_team,
    seed_recording_assistant,
    seed_web_caller,
)

from src.enums.telephony import CallSessionStatusEnum, CallStatusEnum, SipTransportEnum, SpeakerEnum
from src.handlers.call_helpers.telephony.livekit_sip_trunks import SIP_ROOM_PREFIX, LiveKitSipTrunkManager
from src.infrastructure.db import engine
from src.infrastructure.livekit import livekit_api
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.message import Message

logger = logging.getLogger(__name__)

ESCALATE_OPERATOR = "+70000000001"
CALLED = "+70000000001"
CALLER = "+70000000002"
SIP_ADDRESS = "livekit-sip:5060"  # loopback trunk aims back at our own SIP edge → INVITE re-enters as inbound
CALLER_ROOM_PREFIX = f"{SIP_ROOM_PREFIX}_{CALLER}_"
APP_BASE_URL = "http://app:8000"
TOKEN_SUBPROTOCOL_PREFIX = "access_token."  # mirrors src/security/auth.py
APP_SUBPROTOCOL = "alloya.v1"


@pytest.fixture
def called():
    return CALLED


@pytest.fixture
async def seeded_workspace():
    return await seed_inbound_assistant(CALLED)


@pytest.fixture
async def seeded_team():
    return await seed_inbound_team(CALLED)


@pytest.fixture
async def seeded_recording_workspace():
    return await seed_recording_assistant(CALLED)


@pytest.fixture
def finalized_call():
    async def _await_final(workspace_id, is_settled, timeout: float = 90.0) -> Call:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            async with AsyncSession(engine, expire_on_commit=False) as db:
                rows = await db.execute(
                    select(Call)
                    .join(CallSession, CallSession.call_id == Call.id)
                    .where(
                        Call.workspace_id == workspace_id,
                        Call.status == CallStatusEnum.COMPLETED,
                        CallSession.status == CallSessionStatusEnum.ENDED,
                        Call.call_sid.startswith(CALLER_ROOM_PREFIX, autoescape=True),
                    )
                    .order_by(Call.started_at.desc())
                )
                calls = list(rows.scalars().all())
            settled = next((call for call in calls if is_settled(call)), None)
            if settled is not None:
                return settled
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(f"no matching finalized call for workspace {workspace_id} within {timeout}s")
            await asyncio.sleep(1)

    return _await_final


@pytest.fixture
def workspace_calls():
    async def _fetch(workspace_id) -> int:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            rows = await db.execute(
                select(CallSession.id).where(
                    CallSession.workspace_id == workspace_id,
                    CallSession.status == CallSessionStatusEnum.ACTIVE,
                )
            )
            return len(rows.all())

    return _fetch


@pytest.fixture
def calls_with_caller_speech():
    async def _fetch(workspace_id, stems: tuple[str, ...]) -> int:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            rows = await db.execute(
                select(Message.call_id)
                .join(Call, Message.call_id == Call.id)
                .where(Call.workspace_id == workspace_id, Message.speaker == SpeakerEnum.CALLER)
                .distinct()
            )
            call_ids = [c for (c,) in rows.all()]
            if not call_ids:
                return 0
            texts = await db.execute(select(Message.call_id, Message.content).where(Message.call_id.in_(call_ids)))
            matched = {cid for cid, content in texts.all() if any(s in content.lower() for s in stems)}
            return len(matched)

    return _fetch


FAKE_YANDEX_CONTROL = "http://fake-yandex:9102"
FAKE_CLASSIFIER_CONTROL = "http://fake-classifier:9102"
FAKE_SPEECHKIT_CONTROL = "http://fake-speechkit:9104"
FAKE_VENDOR_RECEIVED = f"http://fake-vendor:{INTROSPECTION_PORT}{RECEIVED_PATH}"


async def post_shape(base_url: str, shape: dict) -> dict:
    async with httpx2.AsyncClient(timeout=10.0) as client:
        resp = await client.post(f"{base_url}/shape", json=shape)
        resp.raise_for_status()
        return resp.json()


async def vendor_orders() -> list[dict]:
    async with httpx2.AsyncClient(timeout=10.0) as client:
        resp = await client.get(FAKE_VENDOR_RECEIVED)
        resp.raise_for_status()
        return resp.json()["orders"]


async def forget_vendor_orders() -> None:
    async with httpx2.AsyncClient(timeout=10.0) as client:
        (await client.delete(FAKE_VENDOR_RECEIVED)).raise_for_status()


@pytest.fixture
def provider_instructions():
    async def _fetch() -> list[str]:
        async with httpx2.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{FAKE_YANDEX_CONTROL}/instructions")
            resp.raise_for_status()
            return resp.json()["instructions"]

    return _fetch


LINGERING_CALL_SETTLE_S = 2.0


@pytest.fixture(autouse=True)
async def _no_call_outlives_its_test():
    yield
    with suppress(Exception):
        lingering = [name for name in await room_names() if name.startswith(("e2e-", CALLER_ROOM_PREFIX))]
        if not lingering:
            return
        lk = livekit_api()
        try:
            for name in lingering:
                with suppress(Exception):
                    await lk.room.delete_room(api.DeleteRoomRequest(room=name))
        finally:
            await lk.aclose()
        await asyncio.sleep(LINGERING_CALL_SETTLE_S)


@pytest.fixture
async def provider_shape():
    async def _apply(**shape) -> dict:
        return await post_shape(FAKE_YANDEX_CONTROL, shape)

    yield _apply
    await _apply()


@pytest.fixture
def provider_status():
    async def fetch() -> dict:
        async with httpx2.AsyncClient(timeout=10.0) as client:
            response = await client.get(f"{FAKE_YANDEX_CONTROL}/shape")
            response.raise_for_status()
            return response.json()

    return fetch


@pytest.fixture
async def classifier_shape():
    async def _apply(**shape) -> dict:
        return await post_shape(FAKE_CLASSIFIER_CONTROL, shape)

    yield _apply
    await _apply()


@pytest.fixture
async def speechkit_shape():
    async def _apply(**shape) -> dict:
        return await post_shape(FAKE_SPEECHKIT_CONTROL, shape)

    yield _apply
    await _apply()


@pytest.fixture
def workspace_messages():
    async def _fetch(workspace_id, call_sid: str | None = None) -> list[str]:
        # ALL messages (incl. the SYSTEM handoff line), read through the real engine.
        query = (
            select(Message.call_id, Message.speaker, Message.content)
            .join(Call, Message.call_id == Call.id)
            .where(Call.workspace_id == workspace_id)
            .order_by(Message.created_at, Message.id)
        )
        if call_sid is not None:
            query = query.where(Call.call_sid == call_sid)
        async with AsyncSession(engine, expire_on_commit=False) as db:
            rows = await db.execute(query)
            triples = [(str(call_id), speaker, content) for call_id, speaker, content in rows.all()]
            assert not echo_pairs(triples)
            return [content for _, _, content in triples]

    return _fetch


@pytest.fixture
def assistant_timeline():
    async def _fetch(workspace_id, call_sid: str | None = None) -> list[tuple[str, datetime]]:
        query = (
            select(Message.content, Message.created_at)
            .join(Call, Message.call_id == Call.id)
            .where(Call.workspace_id == workspace_id, Message.speaker == SpeakerEnum.ASSISTANT)
            .order_by(Message.created_at)
        )
        if call_sid is not None:
            query = query.where(Call.call_sid == call_sid)
        async with AsyncSession(engine, expire_on_commit=False) as db:
            rows = await db.execute(query)
            return list(rows.all())

    return _fetch


async def _assistant_transcripts(db: AsyncSession, workspace_id, call_sid: str | None) -> list[str]:
    query = (
        select(Message.call_id, Message.content)
        .join(Call, Message.call_id == Call.id)
        .where(Call.workspace_id == workspace_id, Message.speaker == SpeakerEnum.ASSISTANT)
        .order_by(Message.created_at, Message.id)
    )
    if call_sid is not None:
        query = query.where(Call.call_sid == call_sid)
    rows = await db.execute(query)
    triples = [(str(call_id), "assistant", content) for call_id, content in rows.all()]
    assert not echo_pairs(triples)
    return [content for _, _, content in triples]


@pytest.fixture
def assistant_transcripts(call_assistant_transcripts):
    async def _fetch(workspace_id) -> list[str]:
        return await call_assistant_transcripts(workspace_id, None)

    return _fetch


@pytest.fixture
def call_assistant_transcripts():
    async def _fetch(workspace_id, call_sid: str | None) -> list[str]:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            return await _assistant_transcripts(db, workspace_id, call_sid)

    return _fetch


@pytest.fixture
async def escalating_workspace():
    return await seed_escalating_assistant(CALLED, ESCALATE_OPERATOR)


@pytest.fixture(scope="session")
async def livekit_ready():
    for _ in range(30):
        lk = livekit_api()
        try:
            await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest())
            return
        except Exception:
            await asyncio.sleep(2)
        finally:
            await lk.aclose()
    raise RuntimeError("livekit SIP stack did not become ready")


@pytest.fixture(scope="session")
async def loopback_trunk(livekit_ready):
    mgr = LiveKitSipTrunkManager()
    inbound = await mgr.create_inbound_trunk("e2e-inbound", [CALLED], None, None)
    await mgr.create_dispatch_rule("e2e-dispatch", inbound)
    return await mgr.create_outbound_trunk("e2e-loopback", SIP_ADDRESS, SipTransportEnum.UDP, [CALLED], None, None)


@pytest.fixture(scope="session")
def dial_loopback(loopback_trunk):
    async def _dial(room: str = "e2e-caller", to: str = CALLED) -> None:
        lk = livekit_api()
        req = api.CreateSIPParticipantRequest(
            sip_trunk_id=loopback_trunk,
            sip_call_to=to,
            sip_number=CALLER,  # see CALLER: presenting CALLED here makes the app answer the rig's own dial
            room_name=room,
            participant_identity="caller",
            participant_name="caller",
        )
        try:
            # Returns on INVITE dispatch, not ringback; bound it so a hang can't wedge the test.
            await asyncio.wait_for(lk.sip.create_sip_participant(req), timeout=12)
        except Exception as exc:  # ringback timeout / non-200 is expected without an answerer — log, don't mask
            logger.warning("loopback dial failed: %s", exc)
        finally:
            await lk.aclose()

    return _dial


async def caller_rooms() -> set[str]:
    return {name for name in await room_names() if name.startswith(CALLER_ROOM_PREFIX)}


@pytest.fixture(scope="session")
def dial_and_await_room(dial_loopback):
    async def established(candidates: set[str]) -> str:
        for name in sorted(candidates):
            if "alloya-bridge" in await room_participants(name):
                return name
        return ""

    async def _dial(room: str = "e2e-caller", to: str = CALLED, timeout: float = 25.0) -> str:
        before = await caller_rooms()
        deadline = asyncio.get_running_loop().time() + timeout
        for _ in range(2):
            await dial_loopback(room=room, to=to)
            while asyncio.get_running_loop().time() < deadline:
                opened = await caller_rooms() - before
                winner = await established(opened)
                if winner:
                    for stray in opened - {winner}:
                        with suppress(Exception):
                            lk = livekit_api()
                            await lk.room.delete_room(api.DeleteRoomRequest(room=stray))
                            await lk.aclose()
                    return winner
                await asyncio.sleep(0.5)
            before = await caller_rooms()
            deadline = asyncio.get_running_loop().time() + 10.0
        return ""

    return _dial


@pytest.fixture
def list_rooms():
    async def _list() -> list[str]:
        lk = livekit_api()
        try:
            resp = await lk.room.list_rooms(api.ListRoomsRequest())
            return [r.name for r in resp.rooms]
        finally:
            await lk.aclose()

    return _list


async def room_names() -> list[str]:
    lk = livekit_api()
    try:
        resp = await lk.room.list_rooms(api.ListRoomsRequest())
        return [r.name for r in resp.rooms]
    finally:
        await lk.aclose()


async def room_participants(room: str) -> list[str]:
    lk = livekit_api()
    try:
        resp = await lk.room.list_participants(api.ListParticipantsRequest(room=room))
        return sorted(p.identity for p in resp.participants)
    except Exception:
        return []  # a deleted room 404s — no participants by definition
    finally:
        await lk.aclose()


async def await_participant(room: str, identity: str, timeout: float = 25.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if identity in await room_participants(room):
            return True
        await asyncio.sleep(0.5)
    return False


async def login(email: str, password: str) -> str:
    async with httpx2.AsyncClient(base_url=APP_BASE_URL, timeout=30) as client:
        resp = await client.post("/api/auth/login", json={"email": email, "password": password})
        resp.raise_for_status()
        return resp.json()["access_token"]


def ws_url(path: str) -> str:
    return f"{APP_BASE_URL.replace('http', 'ws', 1)}{path}"


def ws_subprotocols(token: str) -> list[str]:
    return [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]


@pytest.fixture
def web_call():
    @asynccontextmanager
    async def _open(seed=seed_web_caller):
        workspace_id, assistant_id, email = await seed()
        token = await login(email, WEB_CALLER_PASSWORD)
        url = ws_url(f"/api/playground/web-call?assistant_id={assistant_id}")
        async with websockets.connect(url, subprotocols=ws_subprotocols(token), max_size=None) as ws:
            yield workspace_id, ws

    return _open


@pytest.fixture
def dashboard_live_ws():
    @asynccontextmanager
    async def _open(workspace_id):
        email = await seed_dashboard_user(workspace_id)
        token = await login(email, WEB_CALLER_PASSWORD)
        async with websockets.connect(ws_url("/api/live/ws"), subprotocols=ws_subprotocols(token), max_size=None) as ws:
            frames: list[dict] = []

            async def pump() -> None:
                while True:  # incremental: the test polls `frames` while the call is still running
                    frames.append(orjson.loads(await ws.recv()))

            reader = asyncio.create_task(pump())
            try:
                yield frames
            finally:
                reader.cancel()

    return _open

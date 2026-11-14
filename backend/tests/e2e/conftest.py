import asyncio
import logging
import socket
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID

import httpx2
import orjson
import pytest
import websockets
from livekit import api
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.assistant import YandexVoiceEnum
from src.enums.compliance import ExternalObjectKindEnum
from src.enums.telephony import CallSessionStatusEnum, CallStatusEnum, SipTransportEnum, SpeakerEnum
from src.handlers.call_helpers.messages import TOOL_RESULT_PREVIEW_LIMIT
from src.handlers.call_helpers.telephony.livekit_sip_trunks import (
    PLATFORM_INBOUND_TRUNK_NAME,
    SIP_ROOM_PREFIX,
    LiveKitSipTrunkManager,
)
from src.handlers.call_helpers.write_ledger import CAP_REACHED_MESSAGE
from src.infrastructure.db import engine
from src.infrastructure.generation import get_selectel_client
from src.infrastructure.livekit import livekit_api
from src.infrastructure.speechkit import close_speechkit_channels, get_ai_studio
from src.infrastructure.yandex import get_yandex_vector_store_client
from src.models.assistant import Assistant
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.knowledge_document import KnowledgeDocument
from src.models.message import Message
from src.models.pending_external_deletion import PendingExternalDeletion
from src.security.auth import APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX
from src.services.assistant import AssistantService
from src.services.knowledge import KnowledgeService
from tests._servers import ThreadedServer, free_port
from tests._transcript import echo_pairs
from tests.e2e import fake_speechkit, fake_yandex
from tests.e2e._native_harness import NativeHarness
from tests.e2e.caller import BETWEEN_TURNS_SECONDS, speaking_caller
from tests.e2e.fake_classifier import build_app as build_classifier_app
from tests.e2e.fake_vendor import INTROSPECTION_PORT, RECEIVED_PATH
from tests.e2e.fake_yandex import ORDER_TURNS
from tests.e2e.seed import (
    KB_ASSISTANT_KB,
    WEB_CALLER_PASSWORD,
    attach_price_list,
    seed_dashboard_user,
    seed_escalating_assistant,
    seed_inbound_assistant,
    seed_inbound_team,
    seed_kb_assistant,
    seed_recording_assistant,
    seed_web_caller,
    seed_writing_assistant,
)

logger = logging.getLogger(__name__)

ESCALATE_OPERATOR = "+70000000001"
CALLED = "+70000000001"
CALLER = "+70000000002"
LOOPBACK_SIP_ADDRESS = "livekit-sip:5060"
CALLER_ROOM_PREFIX = f"{SIP_ROOM_PREFIX}_{CALLER}_"
APP_BASE_URL = "http://app:8000"


@pytest.fixture
async def native_seams(monkeypatch, tmp_path):
    fake = fake_yandex.FakeYandex()
    http_port = free_port()
    classifier_port = free_port()
    url = f"http://127.0.0.1:{http_port}"
    monkeypatch.setattr(fake_yandex, "CLASSIFIER_URL", f"http://127.0.0.1:{classifier_port}")
    monkeypatch.setattr(fake_speechkit, "NATIVE_URL", url)
    ledger = str(tmp_path / "spoken.jsonl")
    monkeypatch.setattr(fake_speechkit, "SPOKEN_LEDGER", ledger)
    monkeypatch.setattr(fake_yandex, "SPOKEN_LEDGER", ledger)
    grpc_server, grpc_port, synthesizer = fake_speechkit.build_server(0, "127.0.0.1")
    monkeypatch.setattr(CONFIG, "YANDEX_BASE_URL", f"{url}/v1")
    monkeypatch.setattr(CONFIG, "YANDEX_API_KEY", "native-e2e-fake")
    monkeypatch.setattr(CONFIG, "YANDEX_FOLDER_ID", "native-e2e-fake")
    monkeypatch.setattr(CONFIG, "SELECTEL_BASE_URL", f"{url}/v1")
    monkeypatch.setattr(CONFIG, "SELECTEL_API_KEY", "native-e2e-fake")
    monkeypatch.setattr(CONFIG, "SPEECHKIT_TLS", False)
    monkeypatch.setattr(CONFIG, "SPEECHKIT_STT_ENDPOINT", f"127.0.0.1:{grpc_port}")
    monkeypatch.setattr(CONFIG, "SPEECHKIT_TTS_ENDPOINT", f"127.0.0.1:{grpc_port}")
    get_ai_studio.cache_clear()
    get_yandex_vector_store_client.cache_clear()
    get_selectel_client.cache_clear()
    harness = NativeHarness(fake)
    with (
        ThreadedServer(fake_yandex.build_app(fake), http_port),
        ThreadedServer(build_classifier_app(), classifier_port),
    ):
        await grpc_server.start()
        try:
            yield harness, synthesizer
        finally:
            await harness.close()
            if get_yandex_vector_store_client.cache_info().currsize:
                await get_yandex_vector_store_client().close()
            if get_selectel_client.cache_info().currsize:
                await get_selectel_client().close()
            await close_speechkit_channels()
            get_ai_studio.cache_clear()
            get_yandex_vector_store_client.cache_clear()
            get_selectel_client.cache_clear()
            await grpc_server.stop(0)


@pytest.fixture
async def seeded_workspace():
    return await seed_inbound_assistant(CALLED, YandexVoiceEnum.SOFIA)


@pytest.fixture
async def seeded_stalled_workspace():
    return await seed_inbound_assistant(CALLED, YandexVoiceEnum.VERA)


@pytest.fixture
async def seeded_team():
    return await seed_inbound_team(CALLED)


@pytest.fixture
async def seeded_recording_workspace():
    return await seed_recording_assistant(CALLED)


@asynccontextmanager
async def _owned_knowledge_workspaces():
    owned: list[tuple[UUID, UUID]] = []

    async def _seed(recording_enabled: bool, price_list: str) -> tuple[UUID, UUID]:
        workspace_id, assistant_id = await seed_kb_assistant(CALLED, recording_enabled)
        owned.append((workspace_id, assistant_id))
        async with AsyncSession(engine, expire_on_commit=False) as db:
            assistant = await db.get(Assistant, assistant_id)
            assert assistant is not None
            await attach_price_list(db, workspace_id, assistant, price_list)
        return workspace_id, assistant_id

    try:
        yield _seed
    finally:
        failures = []
        for workspace_id, assistant_id in owned:
            try:
                await _delete_seeded_knowledge(workspace_id, assistant_id)
            except Exception as exc:
                failures.append(exc)
        if failures:
            raise ExceptionGroup("Owned knowledge cleanup failed", failures)


@pytest.fixture(scope="module")
async def seeded_knowledge_workspace():
    async with _owned_knowledge_workspaces() as seed:
        yield seed


async def _delete_seeded_knowledge(workspace_id: UUID, assistant_id: UUID) -> None:
    async with asyncio.timeout(90):
        while True:
            async with AsyncSession(engine) as db:
                pending = await db.scalar(
                    select(CallSession.id)
                    .where(
                        CallSession.workspace_id == workspace_id,
                        CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
                        CallSession.handler_id.is_not(None),
                    )
                    .limit(1)
                )
            if pending is None:
                break
            await asyncio.sleep(0.25)
    async with AsyncSession(engine, expire_on_commit=False) as db:
        documents = list(
            (
                await db.execute(
                    select(
                        KnowledgeDocument.id, KnowledgeDocument.vector_store_file_id, KnowledgeDocument.storage_key
                    ).where(KnowledgeDocument.workspace_id == workspace_id)
                )
            ).all()
        )
        store_id = await db.scalar(select(Assistant.vector_store_id).where(Assistant.id == assistant_id))
        references = set(
            (
                await db.execute(
                    select(PendingExternalDeletion.kind, PendingExternalDeletion.reference).where(
                        PendingExternalDeletion.workspace_id == workspace_id
                    )
                )
            ).all()
        )
        if store_id:
            references.add((ExternalObjectKindEnum.VECTOR_STORE, store_id))
        for document in documents:
            if document.vector_store_file_id:
                references.add((ExternalObjectKindEnum.YANDEX_FILE, document.vector_store_file_id))
            references.add((ExternalObjectKindEnum.STORAGE_OBJECT, document.storage_key))
        await db.commit()
        failures = []
        try:
            await AssistantService(db).delete_assistant(assistant_id, workspace_id)
        except Exception as exc:
            await db.rollback()
            failures.append(exc)
        service = KnowledgeService(db)
        document_file_ids = {document.vector_store_file_id for document in documents}
        for document in documents:
            try:
                await service.delete_document(document.id, workspace_id)
            except Exception as exc:
                await db.rollback()
                failures.append(exc)
        for kind, reference in sorted(references):
            try:
                if kind is ExternalObjectKindEnum.VECTOR_STORE and reference != store_id:
                    await service.delete_retired_store(reference, workspace_id)
                elif kind is ExternalObjectKindEnum.YANDEX_FILE and reference not in document_file_ids:
                    await service.backend.delete_file(reference)
                    await db.execute(
                        delete(PendingExternalDeletion).where(
                            PendingExternalDeletion.workspace_id == workspace_id,
                            PendingExternalDeletion.kind == kind,
                            PendingExternalDeletion.reference == reference,
                        )
                    )
                    await db.commit()
            except Exception as exc:
                await db.rollback()
                failures.append(exc)
        if failures:
            targets = [
                {"workspace_id": str(workspace_id), "kind": kind.value, "reference": reference}
                for kind, reference in sorted(references)
            ]
            logger.error(f"Knowledge cleanup has unconfirmed deletions: {orjson.dumps(targets).decode()}")
            raise ExceptionGroup("Knowledge resource deletion failed", failures)


@pytest.fixture(scope="module")
async def seeded_kb_workspace(seeded_knowledge_workspace):
    return await seeded_knowledge_workspace(False, KB_ASSISTANT_KB)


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
async def _no_call_outlives_its_test(request):
    yield
    if request.node.get_closest_marker("e2e") is None:
        return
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
def call_turn_tape():
    async def _fetch(call_id) -> list | None:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            return await db.scalar(select(Call.turn_tape).where(Call.id == call_id))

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
async def platform_inbound_trunk(livekit_ready):
    mgr = LiveKitSipTrunkManager()
    source = socket.gethostbyname("livekit-sip")
    inbound = await mgr.create_inbound_trunk(PLATFORM_INBOUND_TRUNK_NAME, [], None, None, [source])
    assert await mgr.reconcile_platform_dispatch_rule()
    return inbound


@pytest.fixture(scope="session")
async def loopback_trunk(platform_inbound_trunk):
    mgr = LiveKitSipTrunkManager()
    return await mgr.create_outbound_trunk(
        "e2e-loopback",
        LOOPBACK_SIP_ADDRESS,
        SipTransportEnum.UDP,
        [CALLED],
        None,
        None,
    )


@pytest.fixture(scope="session")
def dial_loopback(loopback_trunk):
    async def _dial(room: str = "e2e-caller", to: str = CALLED) -> None:
        lk = livekit_api()
        req = api.CreateSIPParticipantRequest(
            sip_trunk_id=loopback_trunk,
            sip_call_to=to,
            sip_number=CALLER,
            room_name=room,
            participant_identity="caller",
            participant_name="caller",
        )
        try:
            await asyncio.wait_for(lk.sip.create_sip_participant(req), timeout=12)
        except Exception as exc:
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
        return ""

    return _dial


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
        return []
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
                while True:
                    frames.append(orjson.loads(await ws.recv()))

            reader = asyncio.create_task(pump())
            try:
                yield frames
            finally:
                reader.cancel()

    return _open


CHAIN_TAPE = Path(__file__).parent / "stack" / "chain_tape.json"
CHAIN_TAPE_CALLS = orjson.loads(CHAIN_TAPE.read_bytes())
WRITE_TAPE = Path(__file__).parent / "stack" / "write_tape.json"
WRITE_TAPE_CALLS = orjson.loads(WRITE_TAPE.read_bytes())
SETTLE_TIMEOUT_SECONDS = 30
TOOL_RESULT_PREFIX = "Результат инструмента"


@dataclass(frozen=True)
class ChainRun:
    timeline: list[tuple[SpeakerEnum, str]]
    orders: list[dict]

    def index_of(self, speaker: SpeakerEnum, needle: str) -> int:
        found = [i for i, (s, c) in enumerate(self.timeline) if s == speaker and needle in c]
        assert found
        return found[0]

    def caller_turns_before(self, index: int) -> int:
        return sum(1 for speaker, _ in self.timeline[:index] if speaker == SpeakerEnum.CALLER)


async def _workspace_timeline(workspace_id) -> list[tuple[SpeakerEnum, str]]:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        rows = await db.execute(
            select(Message.speaker, Message.content)
            .join(Call, Message.call_id == Call.id)
            .where(Call.workspace_id == workspace_id)
            .order_by(Message.sequence)
        )
        return [(speaker, content) for speaker, content in rows.all()]


@pytest.fixture(scope="module")
async def chain_run(dial_and_await_room) -> ChainRun:
    writing_workspace = await seed_writing_assistant(CALLED)
    await forget_vendor_orders()
    await post_shape(FAKE_YANDEX_CONTROL, {"script": "orders", "tool_calls": CHAIN_TAPE.read_text()})
    try:
        yield await _chain_run(writing_workspace, dial_and_await_room)
    finally:
        await post_shape(FAKE_YANDEX_CONTROL, {})


async def _chain_run(writing_workspace, dial_and_await_room) -> ChainRun:
    caller_room = "e2e-chain"
    assert await dial_and_await_room(room=caller_room)

    timeline: list[tuple[SpeakerEnum, str]] = []
    async with speaking_caller(caller_room, "chain-caller") as turn:
        await turn()
        for _ in range(90):
            timeline = await _workspace_timeline(writing_workspace)
            if not _tool_in_flight(timeline) and any(
                speaker == SpeakerEnum.TOOL_CALL and CHAIN_TAPE_CALLS[-1]["name"] in content
                for speaker, content in timeline
            ):
                break
            await asyncio.sleep(1)

    orders = await vendor_orders()
    logger.warning("chain run timeline: %s", timeline)
    logger.warning("chain run vendor orders: %s", orders)
    return ChainRun(timeline, orders)


@dataclass(frozen=True)
class WriteRun:
    timeline: list[tuple[SpeakerEnum, str]]
    orders: list[dict]

    def results(self) -> list[str]:
        return [content for speaker, content in self.timeline if speaker == SpeakerEnum.SYSTEM]

    def position_of(self, needle: str) -> int:
        return next(i for i, (_, content) in enumerate(self.timeline) if needle in content)

    def orders_named(self, first_name: str) -> list[dict]:
        return [order for order in self.orders if order.get("firstName") == first_name]


def _tape_is_exhausted(timeline: list[tuple[SpeakerEnum, str]]) -> bool:
    contents = [content for _, content in timeline]
    cap_preview = CAP_REACHED_MESSAGE[:TOOL_RESULT_PREVIEW_LIMIT]
    return any(cap_preview in c for c in contents) and any(ORDER_TURNS[-1] in c for c in contents)


def _tool_in_flight(timeline: list[tuple[SpeakerEnum, str]]) -> bool:
    dispatched = len([1 for speaker, _ in timeline if speaker is SpeakerEnum.TOOL_CALL])
    settled = len([1 for speaker, content in timeline if content.startswith(TOOL_RESULT_PREFIX)])
    return dispatched > settled


async def _await_settled(workspace_id) -> list[tuple[SpeakerEnum, str]]:
    timeline: list[tuple[SpeakerEnum, str]] = []
    for _ in range(SETTLE_TIMEOUT_SECONDS):
        timeline = await _workspace_timeline(workspace_id)
        if not _tool_in_flight(timeline) or _tape_is_exhausted(timeline):
            break
        await asyncio.sleep(1)
    return timeline


@pytest.fixture(scope="module")
async def write_run(dial_and_await_room) -> WriteRun:
    writing_workspace = await seed_writing_assistant(CALLED)
    await forget_vendor_orders()
    await post_shape(FAKE_YANDEX_CONTROL, {"script": "orders", "tool_calls": WRITE_TAPE.read_text()})
    try:
        yield await _write_run(writing_workspace, dial_and_await_room)
    finally:
        await post_shape(FAKE_YANDEX_CONTROL, {})


async def _write_run(writing_workspace, dial_and_await_room) -> WriteRun:
    caller_room = "e2e-write"
    assert await dial_and_await_room(room=caller_room)

    timeline: list[tuple[SpeakerEnum, str]] = []
    async with speaking_caller(caller_room, "write-caller") as turn:
        for _ in range(len(ORDER_TURNS)):
            await turn()
            await asyncio.sleep(BETWEEN_TURNS_SECONDS)
            timeline = await _await_settled(writing_workspace)
            if _tape_is_exhausted(timeline):
                break
        for _ in range(SETTLE_TIMEOUT_SECONDS):
            timeline = await _workspace_timeline(writing_workspace)
            if _tape_is_exhausted(timeline):
                break
            await asyncio.sleep(1)

    orders = await vendor_orders()
    logger.warning("write run timeline: %s", timeline)
    logger.warning("write run vendor orders: %s", orders)
    return WriteRun(timeline, orders)

import asyncio
import socket
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from uuid import UUID, uuid4

import httpx2
import pytest
from livekit import api
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.assistant import YandexVoiceEnum
from src.enums.common import WorkspaceRoleEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallStatusEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    SipTransportEnum,
    SpeakerEnum,
)
from src.handlers.call_helpers.telephony.livekit_sip_trunks import LiveKitSipTrunkManager
from src.infrastructure.db import engine
from src.infrastructure.livekit import livekit_api
from src.infrastructure.storage import delete_file, get_file, recording_storage_key, save_file
from src.models.assistant import Assistant
from src.models.call import Call
from src.models.message import Message
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.phone_number import PhoneNumber
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.schemas.phone_number import ByocSipCreate
from src.services.compliance import retry_pending_external_deletions
from src.services.numbers import SipRouteChangedError
from src.services.phone_number import PhoneNumberService
from src.services.user import UserService
from src.utils.time_utils import utcnow
from tests.e2e.audio import REPLY_VOICE_HZ
from tests.e2e.caller import caller_speech_pcm
from tests.e2e.conftest import APP_BASE_URL, CALLER, LOOPBACK_SIP_ADDRESS, caller_rooms, login
from tests.e2e.fake_yandex import ANSWER, ORDER_TURNS
from tests.e2e.seed import OPENING_LINE, WEB_CALLER_PASSWORD, seed_inbound_assistant, seed_web_caller
from tests.e2e.speaking_participant import SAMPLE_RATE, speaking_participant
from tests.e2e.turn_tape import MARKER_RMS_FLOOR, audio_runs, line_settled, tone_levels

pytestmark = [pytest.mark.e2e, pytest.mark.telephony]

CARRIER_URL = "http://carrier-server:7880"
RECIPIENT = "+70000000999"
RENTED_DID = "+70000000701"
FORWARDING_DID = "+70000000702"
LEGACY_DID = "+70000000703"
EXTERNAL_DID = "+70000000704"


def _speaker(url, room):
    return speaking_participant(
        url.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        room,
        "handset",
    )


async def _hear_assistant(line, start):
    async with asyncio.timeout(25):
        while True:
            levels = tone_levels(line.heard_pcm[start:], REPLY_VOICE_HZ)
            if any(end - begin >= 0.2 for begin, end in audio_runs(levels, floor=MARKER_RMS_FLOOR)):
                return
            await asyncio.sleep(0.2)


async def _sip_leg(lk, room, trunk_id, caller, destination):
    participants = (await lk.room.list_participants(api.ListParticipantsRequest(room=room))).participants
    return next(
        (
            p
            for p in participants
            if p.attributes.get("sip.trunkID") == trunk_id
            and p.attributes.get("sip.phoneNumber") == caller
            and p.attributes.get("sip.trunkPhoneNumber") == destination
        ),
        None,
    )


@asynccontextmanager
async def _incoming(origin_url, destination, expected_trunk):
    room = f"e2e-carrier-{uuid4().hex}"
    before = await caller_rooms()
    async with (
        aclosing(api.LiveKitAPI(origin_url, CONFIG.LIVEKIT_API_KEY, CONFIG.LIVEKIT_API_SECRET)) as origin,
        aclosing(livekit_api()) as app,
        _speaker(origin_url, room) as say,
    ):
        await origin.sip.create_sip_participant(
            api.CreateSIPParticipantRequest(
                trunk=api.SIPOutboundConfig(
                    hostname=LOOPBACK_SIP_ADDRESS, transport=api.SIPTransport.SIP_TRANSPORT_UDP
                ),
                sip_number=CALLER,
                sip_call_to=destination,
                room_name=room,
                participant_identity="carrier-line",
            )
        )
        try:
            async with asyncio.timeout(15):
                while not (opened := await caller_rooms() - before):
                    await asyncio.sleep(0.1)
                (served,) = opened
                while not await _sip_leg(app, served, expected_trunk, CALLER, destination):
                    await asyncio.sleep(0.1)
            yield say, served
        finally:
            await origin.room.delete_room(api.DeleteRoomRequest(room=room))


async def _assert_rejected(origin_url, destination, trunk):
    async with _incoming(origin_url, destination, trunk) as (say, served):
        async with asyncio.timeout(15):
            while served in await caller_rooms():
                await asyncio.sleep(0.2)
        assert any(level > 500 for _, level in say.line.heard), "caller did not hear the refusal before teardown"
        async with AsyncSession(engine) as db:
            assert await db.scalar(select(Call.id).where(Call.call_sid == served)) is None


@pytest.mark.parametrize(
    "customer_did,sip_uri,expected_transport",
    [
        pytest.param("+70000000801", "sip:carrier-sip:5060", api.SIPTransport.SIP_TRANSPORT_UDP, id="udp"),
        pytest.param("+70000000803", "sips:carrier-sip:5061", api.SIPTransport.SIP_TRANSPORT_TLS, id="tls"),
    ],
)
async def test_customer_trunk_delivers_queued_call_and_caller_id(
    customer_did,
    sip_uri,
    expected_transport,
    platform_inbound_trunk,
    provider_shape,
    speechkit_shape,
):
    workspace_id, assistant_id, email = await seed_web_caller()
    async with AsyncSession(engine) as db:
        await db.execute(update(User).where(User.email == email).values(email_verified_at=utcnow()))
        await db.commit()
    token = await login(email, WEB_CALLER_PASSWORD)
    room = f"recipient-{uuid4().hex}"
    await provider_shape(script="orders", audible=True, audio_ms=800)
    await speechkit_shape(chunks=75, audio="speech")
    async with (
        httpx2.AsyncClient(
            base_url=f"{APP_BASE_URL}/api/",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        ) as client,
        aclosing(api.LiveKitAPI(CARRIER_URL, CONFIG.LIVEKIT_API_KEY, CONFIG.LIVEKIT_API_SECRET)) as carrier,
        aclosing(livekit_api()) as app,
        AsyncExitStack() as cleanup,
    ):
        prior_trunks = (await app.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest())).items
        prior_rules = (await app.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest())).items
        registration = await client.post(
            "phone-numbers/byoc/sip",
            json={
                "phone_number": customer_did,
                "sip_uri": sip_uri,
                "sip_username": "fixture-carrier",
                "sip_password": "fixture-password",
            },
        )
        assert registration.status_code == 201, registration.text
        phone = registration.json()
        assert phone["status"] == "active" and phone["source"] == "byoc_sip"
        phone_id = UUID(phone["id"])
        async with AsyncSession(engine) as db:
            row = await db.get_one(PhoneNumber, phone_id)
            assert row.sip_provider_resource_id and not row.sip_inbound_trunk_id and not row.sip_dispatch_rule_id
            outbound_id = row.sip_provider_resource_id
        outbound = await app.sip.list_outbound_trunk(api.ListSIPOutboundTrunkRequest(trunk_ids=[outbound_id]))
        assert [trunk.transport for trunk in outbound.items] == [expected_transport]
        assert {t.sip_trunk_id for t in (await app.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest())).items} == {
            t.sip_trunk_id for t in prior_trunks
        }
        assert {
            r.sip_dispatch_rule_id for r in (await app.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest())).items
        } == {r.sip_dispatch_rule_id for r in prior_rules}

        await _assert_rejected(CONFIG.LIVEKIT_API_URL, customer_did, platform_inbound_trunk)
        receiver = await carrier.sip.create_inbound_trunk(
            api.CreateSIPInboundTrunkRequest(
                trunk=api.SIPInboundTrunkInfo(
                    name="e2e-carrier-recipient",
                    numbers=[RECIPIENT],
                    auth_username="fixture-carrier",
                    auth_password="fixture-password",
                )
            )
        )
        cleanup.push_async_callback(
            carrier.sip.delete_trunk,
            api.DeleteSIPTrunkRequest(sip_trunk_id=receiver.sip_trunk_id),
        )
        binding = await carrier.sip.create_dispatch_rule(
            api.CreateSIPDispatchRuleRequest(
                trunk_ids=[receiver.sip_trunk_id],
                rule=api.SIPDispatchRule(dispatch_rule_direct=api.SIPDispatchRuleDirect(room_name=room)),
            )
        )
        cleanup.push_async_callback(
            carrier.sip.delete_dispatch_rule,
            api.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=binding.sip_dispatch_rule_id),
        )
        dial_request = {
            "called_number": RECIPIENT,
            "assistant_id": str(assistant_id),
            "phone_number_id": str(phone_id),
        }
        password_path = f"phone-numbers/{phone_id}/sip-password"
        (await client.post(password_path, json={"sip_password": "wrong-fixture-password"})).raise_for_status()
        rejected = await client.post("calls/dial", json=dial_request)
        rejected.raise_for_status()
        async with asyncio.timeout(35):
            while True:
                result = await client.get(f"calls/{rejected.json()['call_id']}/status")
                result.raise_for_status()
                refusal = result.json()
                if refusal["ended_at"] is not None:
                    break
                await asyncio.sleep(0.25)
        assert refusal["end_call_reason"] == "dial_rejected", refusal
        assert refusal["started_at"] is None and refusal["duration"] == 0 and not refusal["messages"]
        summary = await client.get("analytics/summary")
        summary.raise_for_status()
        assert summary.json()["answered_calls"] == 0
        async with AsyncSession(engine) as db:
            refused_call = await db.get_one(Call, UUID(rejected.json()["call_id"]))
            assert refused_call.billing_plan_id is None and refused_call.billed_cost == 0
        (await client.post(password_path, json={"sip_password": "fixture-password"})).raise_for_status()
        async with _speaker(CARRIER_URL, room) as handset:
            cleanup.push_async_callback(carrier.room.delete_room, api.DeleteRoomRequest(room=room))
            dial = await client.post("calls/dial", json=dial_request)
            dial.raise_for_status()
            call_id = UUID(dial.json()["call_id"])
            async with asyncio.timeout(35):
                while not await _sip_leg(carrier, room, receiver.sip_trunk_id, customer_did, RECIPIENT):
                    await asyncio.sleep(0.2)
            await _hear_assistant(handset.line, 0)
            await line_settled(handset.line, since=0)
            start = len(handset.line.heard_pcm)
            await handset.pcm(caller_speech_pcm(3500, SAMPLE_RATE))
            await _hear_assistant(handset.line, start)
            await line_settled(handset.line, since=handset.line.heard_pcm[start][0])
            await carrier.room.remove_participant(
                api.RoomParticipantIdentity(
                    room=room,
                    identity=(await _sip_leg(carrier, room, receiver.sip_trunk_id, customer_did, RECIPIENT)).identity,
                )
            )
            async with asyncio.timeout(45):
                while True:
                    status = await client.get(f"calls/{call_id}/status")
                    status.raise_for_status()
                    journal = status.json()
                    if journal["ended_at"] is not None:
                        break
                    await asyncio.sleep(0.5)
            assert journal["status"] == "completed", journal
            summary = await client.get("analytics/summary")
            summary.raise_for_status()
            assert summary.json()["answered_calls"] == 1
            messages = [(m["speaker"], m["content"]) for m in journal["messages"]]
            assert ("caller", ORDER_TURNS[0]) in messages, messages
            assert ANSWER in " ".join(text for speaker, text in messages if speaker == "assistant"), messages
            assert (journal["direction"], journal["outgoing_number"], journal["called_number"]) == (
                "outgoing",
                customer_did,
                RECIPIENT,
            )
            async with AsyncSession(engine) as db:
                call = await db.get_one(Call, call_id)
                assert (call.workspace_id, call.phone_number_id, call.assistant_id) == (
                    workspace_id,
                    phone_id,
                    assistant_id,
                )


async def test_secure_carrier_route_is_stored_as_tls(livekit_ready):
    workspace_id, _, email = await seed_web_caller()
    async with AsyncSession(engine) as db:
        await db.execute(update(User).where(User.email == email).values(email_verified_at=utcnow()))
        await db.commit()
    token = await login(email, WEB_CALLER_PASSWORD)
    manager = LiveKitSipTrunkManager()
    async with httpx2.AsyncClient(
        base_url=f"{APP_BASE_URL}/api/", headers={"Authorization": f"Bearer {token}"}
    ) as client:
        for index, route in enumerate(
            (
                {"sip_uri": "sips:carrier-sip:5061", "sip_outbound_proxy": ""},
                {"sip_uri": "sip:carrier-sip", "sip_outbound_proxy": " SIPS:carrier-sip:5061 "},
            )
        ):
            number = f"+7000000096{index}"
            path = "phone-numbers/byoc/sip"
            invalid = await client.post(path, json={"phone_number": number, **route, "sip_outbound_proxy": "sips:"})
            assert invalid.status_code == 422
            for transport in ("udp", "tcp"):
                refused = await client.post(path, json={"phone_number": number, **route, "sip_transport": transport})
                assert refused.status_code == 422
            response = await client.post(path, json={"phone_number": number, **route})
            assert response.status_code == 201
            phone = response.json()
            try:
                assert phone["workspace_id"] == str(workspace_id) and phone["sip_transport"] == "tls"
                trunk = await manager.find_outbound_trunk(UUID(phone["id"]), number)
                assert trunk and trunk.transport == api.SIPTransport.SIP_TRANSPORT_TLS
                assert trunk.address == "carrier-sip:5061"
            finally:
                (await client.delete(f"phone-numbers/{phone['id']}")).raise_for_status()


async def test_inbound_rotation_respects_source_restrictions():
    manager = LiveKitSipTrunkManager()
    carrier_sources = [socket.gethostbyname("carrier-sip")]
    for sources in (carrier_sources, []):
        async with AsyncExitStack() as cleanup:
            trunk_id = await manager.create_inbound_trunk(
                "e2e-managed-inbound",
                [LEGACY_DID],
                "fixture-user",
                "fixture-before",
                sources,
            )
            cleanup.push_async_callback(manager.delete_trunk, trunk_id)
            snapshot = await manager.get_inbound_trunk(trunk_id)
            assert snapshot is not None
            for observed in (carrier_sources, []):
                snapshot.allowed_addresses[:] = observed
                if sources or observed:
                    with pytest.raises(SipRouteChangedError):
                        await manager.update_inbound_credentials(snapshot, "fixture-after")
                    expected_password = "fixture-before"
                else:
                    await manager.update_inbound_credentials(snapshot, "fixture-after")
                    expected_password = "fixture-after"
                live = await manager.get_inbound_trunk(trunk_id)
                assert live is not None and live.sip_trunk_id == trunk_id
                assert list(live.numbers) == [LEGACY_DID] and list(live.allowed_addresses) == sources
                assert (live.auth_username, live.auth_password) == ("fixture-user", expected_password)


async def test_platform_forwarding_and_existing_customer_binding(
    platform_inbound_trunk,
    provider_shape,
    speechkit_shape,
    finalized_call,
):
    manager = LiveKitSipTrunkManager()
    async with AsyncExitStack() as cleanup:
        legacy = await manager.create_inbound_trunk(
            "e2e-existing-carrier",
            [LEGACY_DID, FORWARDING_DID],
            None,
            None,
            [socket.gethostbyname("carrier-sip")],
        )
        cleanup.push_async_callback(manager.delete_trunk, legacy)
        rule = await manager.create_dispatch_rule("e2e-existing-carrier", legacy)
        cleanup.push_async_callback(manager.delete_dispatch_rule, rule)

        routes = []
        for number, source, greeting in (
            (RENTED_DID, PhoneNumberSourceEnum.PROVIDER_RENTED, OPENING_LINE),
            (FORWARDING_DID, PhoneNumberSourceEnum.BYOC_FORWARDING, "Здравствуйте! Автосервис слушает."),
            (LEGACY_DID, PhoneNumberSourceEnum.BYOC_SIP, "Добрый день! Это мастерская."),
            (EXTERNAL_DID, PhoneNumberSourceEnum.BYOC_SIP, "Здравствуйте! Это приёмная."),
        ):
            workspace = await seed_inbound_assistant(number, YandexVoiceEnum.SOFIA)
            async with AsyncSession(engine, expire_on_commit=False) as db:
                phone = (await db.scalars(select(PhoneNumber).where(PhoneNumber.phone_number == number))).one()
                assistant = await db.get_one(Assistant, phone.assistant_id)
                assistant.first_message = greeting
                phone.source = source
                if source == PhoneNumberSourceEnum.BYOC_FORWARDING:
                    phone.marketed_number = "+70000000802"
                if number == LEGACY_DID:
                    phone.sip_uri = "sips:carrier-sip:5061"
                    phone.sip_transport = SipTransportEnum.UDP
                    phone.sip_inbound_trunk_id = legacy
                    phone.sip_dispatch_rule_id = rule
                await db.commit()
                routes.append((workspace, phone, greeting))

        await _assert_rejected(CARRIER_URL, FORWARDING_DID, legacy)
        for workspace, phone, greeting in routes:
            await provider_shape(script="orders", audible=True, audio_ms=800)
            await speechkit_shape(chunks=75, audio="speech")
            origin = CARRIER_URL if phone.sip_inbound_trunk_id else CONFIG.LIVEKIT_API_URL
            trunk = phone.sip_inbound_trunk_id or platform_inbound_trunk
            async with _incoming(origin, phone.phone_number, trunk) as (say, served):
                await _hear_assistant(say.line, 0)
                await line_settled(say.line, since=0)
                start = len(say.line.heard_pcm)
                await say.pcm(caller_speech_pcm(3500, SAMPLE_RATE))
                await _hear_assistant(say.line, start)
                await line_settled(say.line, since=say.line.heard_pcm[start][0])
            call = await finalized_call(workspace, lambda c, room=served: c.call_sid == room)
            assert (
                call.direction,
                call.phone_number_id,
                call.assistant_id,
                call.outgoing_number,
                call.called_number,
            ) == (CallDirectionEnum.INCOMING, phone.id, phone.assistant_id, CALLER, phone.phone_number)
            async with AsyncSession(engine) as db:
                messages = (
                    await db.execute(select(Message.speaker, Message.content).where(Message.call_id == call.id))
                ).all()
            assert (SpeakerEnum.CALLER, ORDER_TURNS[0]) in messages
            assert (SpeakerEnum.ASSISTANT, greeting) in messages
            assert ANSWER in " ".join(text for speaker, text in messages if speaker == SpeakerEnum.ASSISTANT)


@pytest.mark.parametrize("retry_first", [True, False], ids=["reconnect", "delete-directly"])
async def test_lost_dispatch_acknowledgement(livekit_ready, monkeypatch, retry_first):
    workspace_id, _, _ = await seed_web_caller()
    manager = LiveKitSipTrunkManager()
    async with AsyncSession(engine, expire_on_commit=False) as db, AsyncExitStack() as cleanup:
        service = PhoneNumberService(db, sip_trunk_manager=manager)
        phone = await service.attach_byoc_sip(
            ByocSipCreate(
                phone_number="+70000000951" if retry_first else "+70000000952", sip_uri="sip:carrier-sip:5060"
            ),
            workspace_id,
        )
        cleanup.push_async_callback(manager.delete_trunk, phone.sip_provider_resource_id)
        trunk_id = await manager.create_inbound_trunk(f"byoc-in-{phone.id}", [phone.phone_number], None, None, [])
        cleanup.push_async_callback(manager.delete_trunk, trunk_id)
        phone.sip_inbound_trunk_id = trunk_id
        await db.commit()
        created = []
        create_rule = manager.create_dispatch_rule

        async def lose_ack(name, inbound_trunk_id):
            rule_id = await create_rule(name, inbound_trunk_id)
            created.append(rule_id)
            cleanup.push_async_callback(manager.delete_dispatch_rule, rule_id)
            raise TimeoutError()

        with monkeypatch.context() as patch:
            patch.setattr(manager, "create_dispatch_rule", lose_ack)
            await service.retry_attach_byoc_sip(phone.id, workspace_id)
        assert phone.status == PhoneNumberStatusEnum.FAILED and phone.sip_dispatch_rule_id is None
        (rule_id,) = created
        assert await manager.dispatch_rule_matches(rule_id, trunk_id)
        if retry_first:
            await service.retry_attach_byoc_sip(phone.id, workspace_id)
            await db.refresh(phone)
            assert phone.status == PhoneNumberStatusEnum.ACTIVE and phone.sip_dispatch_rule_id == rule_id
        assert await service.delete_phone_number(phone.id, workspace_id)
        assert await manager.get_individual_dispatch_rule(rule_id) is None
        assert await manager.get_inbound_trunk(trunk_id) is None


async def test_two_workspace_deletion_revokes_the_trunk_while_reconnect_waits(livekit_ready, monkeypatch):
    workspace_id, _, email = await seed_web_caller()
    manager = LiveKitSipTrunkManager()
    async with AsyncSession(engine, expire_on_commit=False) as db, AsyncExitStack() as cleanup:
        user_id = (await db.scalars(select(User.id).where(User.email == email))).one()
        extra = Workspace(name="Second", slug=f"e2e-{uuid4()}")
        db.add(extra)
        await db.flush()
        db.add(
            WorkspaceMembership(
                workspace_id=extra.id,
                user_id=user_id,
                role=WorkspaceRoleEnum.OWNER,
                joined_at=utcnow(),
            )
        )
        first, second = sorted((workspace_id, extra.id))
        call_id = uuid4()
        key = recording_storage_key(call_id)
        db.add(
            Call(
                id=call_id,
                workspace_id=first,
                outgoing_number=CALLER,
                called_number=RECIPIENT,
                status=CallStatusEnum.COMPLETED,
                recording_key=key,
            )
        )
        await db.commit()
        await save_file(key, b"fixture recording", "audio/mpeg")
        cleanup.push_async_callback(delete_file, key)
        phone = await PhoneNumberService(db).attach_byoc_sip(
            ByocSipCreate(phone_number="+70000000953", sip_uri="sip:carrier-sip:5060"),
            second,
        )
        trunk_id = phone.sip_provider_resource_id
        assert phone.status == PhoneNumberStatusEnum.ACTIVE and await manager.get_outbound_trunk(trunk_id)
        cleanup.push_async_callback(manager.delete_trunk, trunk_id)
        removed, resume = asyncio.Event(), asyncio.Event()

        async def pause_after_removal(recording_key):
            assert recording_key == key and await delete_file(key)
            removed.set()
            await resume.wait()
            return True

        monkeypatch.setattr("src.services.compliance.delete_file", pause_after_removal)
        async with (
            AsyncSession(engine) as eraser,
            AsyncSession(engine, expire_on_commit=False) as caller,
            asyncio.TaskGroup() as tasks,
        ):
            holder = await eraser.scalar(text("SELECT pg_backend_pid()"))
            deletion = tasks.create_task(UserService(eraser).delete_user(user_id))
            async with asyncio.timeout(10):
                try:
                    await removed.wait()
                    reconnect = tasks.create_task(PhoneNumberService(caller).retry_attach_byoc_sip(phone.id, second))
                    while not await db.scalar(
                        text(
                            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted AND :holder = ANY(pg_blocking_pids(pid)))"
                        ),
                        {"holder": holder},
                    ):
                        await asyncio.sleep(0.01)
                finally:
                    resume.set()
        assert deletion.result().workspace_deleted and reconnect.result() is None
        assert await get_file(key) is None
        assert not list(await db.scalars(select(Workspace.id).where(Workspace.id.in_([first, second]))))
        await db.execute(
            update(PendingExternalDeletion)
            .where(PendingExternalDeletion.workspace_id == second)
            .values(next_attempt_at=utcnow())
        )
        await db.commit()
        assert (await retry_pending_external_deletions(db))["failed"] == 0
        assert await manager.find_outbound_trunk(phone.id, phone.phone_number) is None

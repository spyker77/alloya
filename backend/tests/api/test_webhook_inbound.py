import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.api.webhook import handle_media_stream
from src.config import CONFIG
from src.enums.assistant import FirstMessageModeEnum, VoiceEngineEnum, YandexVoiceEnum
from src.enums.telephony import CallSessionStatusEnum, CallStatusEnum
from src.enums.websocket import WebSocketCloseEnum
from src.security.jwt import create_stream_token
from src.services.call import CallService
from src.services.call_session import HANDLER_ID, CallSessionService
from src.utils.time_utils import current_business_time


def _stream_ws(token: str | None, via: str = "header", draining: bool = False) -> AsyncMock:
    ws = AsyncMock()
    if via == "header":
        ws.headers = {"authorization": f"Bearer {token}"} if token is not None else {}
        ws.query_params = {}
    else:
        ws.headers = {}
        ws.query_params = {"token": token} if token is not None else {}
    event = asyncio.Event()
    if draining:
        event.set()
    ws.app.state.shutdown_event = event
    return ws


async def test_media_stream_rejects_missing_token():
    ws = _stream_ws(None)
    await handle_media_stream(uuid4(), ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once_with()


async def test_media_stream_rejects_invalid_token():
    ws = _stream_ws("not.a.valid.token")
    await handle_media_stream(uuid4(), ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()


async def test_media_stream_rejects_token_for_different_call():
    other_call_id = uuid4()
    ws = _stream_ws(create_stream_token(other_call_id))
    await handle_media_stream(uuid4(), ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()


async def test_media_stream_passes_auth_gate_with_valid_token():
    call_id = uuid4()
    ws = _stream_ws(create_stream_token(call_id))
    await handle_media_stream(call_id, ws)
    ws.accept.assert_called_once()
    ws.close.assert_called_once()
    assert ws.close.call_args.kwargs["code"] == 4004


async def test_media_stream_accepts_bearer_header_token():
    call_id = uuid4()
    ws = _stream_ws(create_stream_token(call_id), via="header")
    await handle_media_stream(call_id, ws)
    ws.accept.assert_called_once()


async def test_media_stream_rejects_header_token_for_different_call():
    ws = _stream_ws(create_stream_token(uuid4()), via="header")
    await handle_media_stream(uuid4(), ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once()


async def test_media_stream_rejects_while_draining():
    call_id = uuid4()
    ws = _stream_ws(create_stream_token(call_id), draining=True)
    await handle_media_stream(call_id, ws)
    ws.accept.assert_not_called()
    ws.close.assert_called_once_with()


async def test_media_stream_is_claimed_once_before_the_handler_starts(
    create_call,
    test_user,
    db_session,
    monkeypatch,
):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await CallSessionService(db_session).acquire_slot(call.id, None, test_user.workspace_id)
    handler = AsyncMock()
    handler.state = SimpleNamespace(concurrency=None)
    handler_type = MagicMock(return_value=handler)
    monkeypatch.setattr("src.api.webhook.CallWebSocketHandler", handler_type)

    first = _stream_ws(create_stream_token(call.id))
    await handle_media_stream(call.id, first)

    claimed = handler_type.call_args.args[6]
    assert claimed.status == CallSessionStatusEnum.ACTIVE
    assert claimed.handler_id == HANDLER_ID
    assert handler.state.concurrency == {"platform": 1, "workspace": 1}
    handler.handle_call.assert_awaited_once()

    duplicate = _stream_ws(create_stream_token(call.id))
    await handle_media_stream(call.id, duplicate)

    assert handler_type.call_count == 1
    duplicate.close.assert_awaited_once_with(
        code=WebSocketCloseEnum.CALL_NOT_ACTIVE,
        reason=WebSocketCloseEnum.CALL_NOT_ACTIVE.reason,
    )


@pytest.mark.parametrize("allowlists", [(None, []), ([], None), ([uuid4()], [uuid4()])])
async def test_media_admission_reassembles_only_platform_instructions_from_the_frozen_profile(
    create_assistant,
    create_team,
    create_call,
    test_user,
    db_session,
    monkeypatch,
    allowlists,
):
    assistant = await create_assistant(
        system_prompt="Цена консультации — 3200 рублей",
        voice=YandexVoiceEnum.VERA,
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        first_message="Здравствуйте, чем помочь?",
        recording_enabled=False,
        transcript_email_recipients=["reports@example.com"],
        enabled_integration_connection_ids=allowlists[0],
        enabled_mcp_connection_ids=allowlists[1],
    )
    teammate = await create_assistant(name="Мария", description="Технические вопросы")
    await create_team(member_ids=[assistant.id, teammate.id], entry_assistant_id=assistant.id)
    service = CallService(db_session)
    monkeypatch.setattr(CONFIG, "VOICE_ENGINE", VoiceEngineEnum.REALTIME)
    queued = await service.load_assistant_config(assistant.id, test_user.workspace_id)
    assert [member.assistant_id for member in queued.teammates] == [teammate.id]
    assert queued.enabled_integration_connection_ids == allowlists[0]
    assert queued.enabled_mcp_connection_ids == allowlists[1]
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        assistant_id=assistant.id,
        assistant_config=queued.model_dump(mode="json"),
    )
    assistant.system_prompt = "Новая цена — 4500 рублей"
    assistant.voice = YandexVoiceEnum.SOFIA
    assistant.first_message_mode = FirstMessageModeEnum.USER_SPEAKS_FIRST
    assistant.first_message = None
    assistant.recording_enabled = True
    assistant.transcript_email_recipients = []
    assistant.enabled_integration_connection_ids = [str(uuid4())]
    assistant.enabled_mcp_connection_ids = [str(uuid4())]
    teammate.name = "Елена"
    teammate.description = "Другие вопросы"
    await db_session.commit()
    await CallSessionService(db_session).acquire_slot(call.id, None, test_user.workspace_id)
    admission = current_business_time() + timedelta(days=2)
    monkeypatch.setattr(CONFIG, "VOICE_ENGINE", VoiceEngineEnum.CASCADE)
    monkeypatch.setattr("src.services.call.current_business_time", lambda: admission)
    monkeypatch.setattr("src.services.call.can_workspace_make_calls", AsyncMock(return_value=(False, "")))
    handler = AsyncMock()
    handler.state = SimpleNamespace(concurrency=None)
    factory = MagicMock(return_value=handler)
    monkeypatch.setattr("src.api.webhook.CallWebSocketHandler", factory)

    await handle_media_stream(call.id, _stream_ws(create_stream_token(call.id)))

    runtime = factory.call_args.args[3]
    expected = assemble_system_prompt(
        queued.raw_system_prompt,
        False,
        bool(queued.forward_phone_number),
        False,
        PromptModeEnum.CASCADE,
        queued.voice,
        [{"name": member.name, "description": member.covers} for member in queued.teammates],
        admission,
    )
    assert runtime.system_prompt == expected
    assert runtime.raw_system_prompt == queued.raw_system_prompt
    assert runtime.system_prompt != queued.system_prompt
    assert "Новая цена — 4500 рублей" not in runtime.system_prompt
    await db_session.refresh(call)
    assert call.assistant_config == runtime.model_dump(mode="json")
    assert {key: value for key, value in call.assistant_config.items() if key != "system_prompt"} == {
        key: value for key, value in queued.model_dump(mode="json").items() if key != "system_prompt"
    }

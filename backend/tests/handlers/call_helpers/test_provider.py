import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson
import pytest
import websockets

from src.config import CONFIG
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import MessageContentTypeEnum, MessageKindEnum, SpeakerEnum
from src.handlers.call_helpers import provider as provider_module
from src.handlers.call_helpers.constants import REALTIME_WS
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.provider import (
    ACCEPTED_ACTION_INSTRUCTIONS,
    BLOCKED_ACTION_INSTRUCTIONS,
    READBACK_ACTION_INSTRUCTIONS,
    UNKNOWN_ACTION_INSTRUCTIONS,
    WHISPER_PREFIX,
    StandingWhisper,
    connect_realtime_ws,
    directive_item,
    is_recoverable_provider_error,
    is_transient_server_error,
    recoverable_error_should_reprompt,
    replayed_conversation,
    send_tool_response,
)
from src.handlers.call_helpers.realtime_provider import get_realtime_provider
from src.integrations.base import IntegrationOutcome


async def _send_directive(ws, directive: str) -> bool:
    await ws.send(orjson.dumps(directive_item(directive, "directive_test")).decode())
    return True


async def _request_reply(ws, payload: dict) -> bool:
    await ws.send(orjson.dumps(payload).decode())
    return True


def test_yandex_realtime_url_honors_config_base(monkeypatch):
    monkeypatch.setattr(CONFIG, "YANDEX_REALTIME_BASE_URL", "ws://127.0.0.1:9101")
    url, headers = get_realtime_provider(CONFIG.REALTIME_MODEL).connection_params(CONFIG.REALTIME_MODEL)
    assert url.startswith("ws://127.0.0.1:9101/v1/realtime?model=gpt://")
    assert headers["Authorization"].startswith("Api-Key ")


async def test_connect_retries_transient_failures_then_succeeds(monkeypatch):
    ws = object()
    attempts = []

    async def fake_connect(url, **kwargs):
        attempts.append(url)
        if len(attempts) < REALTIME_WS.CONNECT_ATTEMPTS:
            raise OSError("connection refused")
        return ws

    monkeypatch.setattr(provider_module.websockets, "connect", fake_connect)
    monkeypatch.setattr(provider_module.asyncio, "sleep", AsyncMock())

    assert await connect_realtime_ws("wss://example", {}) is ws
    assert len(attempts) == REALTIME_WS.CONNECT_ATTEMPTS


async def test_connect_raises_after_final_attempt(monkeypatch):
    async def fake_connect(url, **kwargs):
        raise OSError("connection refused")

    sleeps = AsyncMock()
    monkeypatch.setattr(provider_module.websockets, "connect", fake_connect)
    monkeypatch.setattr(provider_module.asyncio, "sleep", sleeps)

    with pytest.raises(OSError):
        await connect_realtime_ws("wss://example", {})

    assert sleeps.await_count == REALTIME_WS.CONNECT_ATTEMPTS - 1


async def test_connect_does_not_retry_open_timeout(monkeypatch):
    attempts = []

    async def fake_connect(url, **kwargs):
        attempts.append(1)
        raise TimeoutError("open timeout")

    sleeps = AsyncMock()
    monkeypatch.setattr(provider_module.websockets, "connect", fake_connect)
    monkeypatch.setattr(provider_module.asyncio, "sleep", sleeps)

    with pytest.raises(TimeoutError):
        await connect_realtime_ws("wss://example", {})

    assert len(attempts) == 1
    sleeps.assert_not_called()


async def test_connect_does_not_retry_deterministic_rejection(monkeypatch):
    attempts = []

    async def fake_connect(url, **kwargs):
        attempts.append(1)
        raise websockets.exceptions.InvalidStatus(SimpleNamespace(status_code=401))

    monkeypatch.setattr(provider_module.websockets, "connect", fake_connect)

    with pytest.raises(websockets.exceptions.InvalidStatus):
        await connect_realtime_ws("wss://example", {})

    assert len(attempts) == 1


async def test_connect_retries_throttling(monkeypatch):
    ws = object()
    attempts = []

    async def fake_connect(url, **kwargs):
        attempts.append(1)
        if len(attempts) < 2:
            raise websockets.exceptions.InvalidStatus(SimpleNamespace(status_code=429))
        return ws

    monkeypatch.setattr(provider_module.websockets, "connect", fake_connect)
    monkeypatch.setattr(provider_module.asyncio, "sleep", AsyncMock())

    assert await connect_realtime_ws("wss://example", {}) is ws
    assert len(attempts) == 2


@pytest.mark.parametrize(
    "message",
    [
        "Model called unexpected tool file_search",
        "Invalid request: unmatched tool call with name: end_call",
        "response.create rejected: WAITING_FOR_TOOL_RESULT",
        "INVALID_ARGUMENT: Empty text, internal_id=a06cfe9a&request_id=ai-rt-1a53cf4a&client_request_id=undefined",
    ],
)
def test_observed_benign_grammars_are_recoverable(message):
    assert is_recoverable_provider_error({"message": message}) is True


@pytest.mark.parametrize("error", [{"message": "internal server error"}, {}, {"code": "boom"}])
def test_unknown_errors_stay_fatal(error):
    assert is_recoverable_provider_error(error) is False


def test_transient_server_errors_use_structured_identity_or_the_observed_status_grammar():
    for error in (
        {"type": "server_error", "code": "internal_error", "message": "Internal error. (request id: observed)"},
        {"type": "server_error", "code": "internal_error", "message": "Внутренняя ошибка"},
        {"type": "server_error", "code": "internal_error"},
        {"type": "server_error", "message": "Runtime error: 503: null", "code": None},
        {"message": "Runtime error: 502: upstream unavailable"},
        {"type": "server_error", "message": "504: timeout"},
    ):
        assert is_transient_server_error(error), error
        assert not is_recoverable_provider_error(error), error
    for error in (
        None,
        {},
        "Internal error",
        {"message": "Internal error. (request id: observed)"},
        {"type": "invalid_request_error", "code": "internal_error"},
        {"type": "server_error", "code": "unknown_error"},
        {"type": "server_error", "message": "INVALID_ARGUMENT: Empty text, request_id=ai-rt-503"},
        {"type": "server_error", "message": "Runtime error: 400: invalid argument"},
        {"type": "invalid_request_error", "message": "Unknown parameter: session.tools"},
        {"type": "authentication_error", "message": "401: unauthorized"},
    ):
        assert not is_transient_server_error(error), error


@pytest.mark.parametrize(
    ("message", "recoverable", "reprompt"),
    [
        ("INVALID_ARGUMENT: Empty text, internal_id=a06cfe9a", True, True),
        ("response.create rejected: WAITING_FOR_TOOL_RESULT", True, False),
        ("Model called unexpected tool file_search", True, False),
        ("internal server error", False, False),
    ],
    ids=["empty-text-reprompts", "waiting-for-tool-result-recovers", "unoffered-tool-recovers", "fatal-error"],
)
def test_only_empty_text_triggers_a_reprompt(message, recoverable, reprompt):
    err = {"message": message}
    assert is_recoverable_provider_error(err) is recoverable
    assert recoverable_error_should_reprompt(err) is reprompt


@pytest.mark.parametrize(
    ("status", "directive"),
    [
        (IntegrationOutcomeStatusEnum.ACCEPTED, ACCEPTED_ACTION_INSTRUCTIONS),
        (IntegrationOutcomeStatusEnum.DECLINED, BLOCKED_ACTION_INSTRUCTIONS),
        (IntegrationOutcomeStatusEnum.UNKNOWN, UNKNOWN_ACTION_INSTRUCTIONS),
        (IntegrationOutcomeStatusEnum.BLOCKED, BLOCKED_ACTION_INSTRUCTIONS),
        (IntegrationOutcomeStatusEnum.READBACK_REQUIRED, READBACK_ACTION_INSTRUCTIONS),
    ],
    ids=["accepted", "declined", "unknown", "blocked", "readback_required"],
)
async def test_a_tool_outcome_rule_reaches_the_model_as_a_whisper_before_a_plain_request(status, directive):
    ws = AsyncMock()

    requested = await send_tool_response(
        ws,
        "call_1",
        "book",
        IntegrationOutcome(text="нет ответа", status=status),
        "call",
        lambda: True,
        _send_directive,
        _request_reply,
    )

    sent = [orjson.loads(call.args[0]) for call in ws.send.call_args_list]
    assert requested
    assert [event["type"] for event in sent] == [
        "conversation.item.create",
        "conversation.item.create",
        "response.create",
    ]
    assert sent[0]["item"]["type"] == "function_call_output"
    assert sent[1]["item"]["content"][0]["text"] == f"{WHISPER_PREFIX} {directive}"
    assert "instructions" not in (sent[2].get("response") or {})


async def test_a_tool_response_without_a_socket_or_a_call_id_sends_nothing():
    ws = AsyncMock()

    without_socket = await send_tool_response(
        None,
        "call_1",
        "book",
        IntegrationOutcome.read("результат"),
        "Call c",
        lambda: True,
        _send_directive,
        _request_reply,
    )
    without_call = await send_tool_response(
        ws,
        "",
        "book",
        IntegrationOutcome.read("результат"),
        "Call c",
        lambda: True,
        _send_directive,
        _request_reply,
    )

    ws.send.assert_not_called()
    assert (without_socket, without_call) == (False, False)


async def test_a_refused_outcome_rule_is_logged_and_its_reply_is_not_requested(caplog):
    ws = AsyncMock()

    async def refused(_ws, _directive):
        return False

    with caplog.at_level(logging.WARNING):
        requested = await send_tool_response(
            ws,
            "call_1",
            "book",
            IntegrationOutcome.blocked("нельзя"),
            "Call c",
            lambda: True,
            refused,
            _request_reply,
        )

    sent = [orjson.loads(call.args[0]) for call in ws.send.call_args_list]
    assert requested is False
    assert [event["type"] for event in sent] == ["conversation.item.create"]
    assert [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING] == [
        "Call c - the outcome rule for book was not sent; its reply is not requested"
    ]


async def test_a_confirmed_tool_outcome_asks_for_the_reply_with_nothing_to_whisper():
    ws = AsyncMock()

    await send_tool_response(
        ws,
        "call_1",
        "book",
        IntegrationOutcome.written("записано"),
        "call",
        lambda: True,
        _send_directive,
        _request_reply,
    )

    sent = [orjson.loads(call.args[0]) for call in ws.send.call_args_list]
    assert [event["type"] for event in sent] == ["conversation.item.create", "response.create"]


REPLAY_FATES = {
    **{(SpeakerEnum.CALLER, kind): "user" for kind in MessageKindEnum},
    **{(SpeakerEnum.ASSISTANT, kind): "assistant" for kind in MessageKindEnum},
    **{(SpeakerEnum.OPERATOR, kind): None for kind in MessageKindEnum},
    **{(SpeakerEnum.TOOL_CALL, kind): None for kind in MessageKindEnum},
    **{(SpeakerEnum.SYSTEM, kind): None for kind in MessageKindEnum if kind is not MessageKindEnum.WHISPER},
    (SpeakerEnum.SYSTEM, MessageKindEnum.WHISPER): "whisper",
}


def test_every_speaker_and_kind_has_a_declared_replay_fate():
    assert set(REPLAY_FATES) == {(speaker, kind) for speaker in SpeakerEnum for kind in MessageKindEnum}
    for (speaker, kind), fate in REPLAY_FATES.items():
        items = replayed_conversation(
            [MessageInput(speaker=speaker, content="Сколько стоит стрижка?", kind=kind)],
            [],
            MessageContentTypeEnum.INPUT_TEXT,
            1,
        )
        replayed = [(item["item"]["role"], item["item"]["content"][0]["text"]) for item in items]
        expected = {
            "user": [("user", "Сколько стоит стрижка?")],
            "assistant": [("assistant", "Сколько стоит стрижка?")],
            "whisper": [("user", f"{WHISPER_PREFIX} Сколько стоит стрижка?")],
            None: [],
        }[fate]
        assert replayed == expected


def test_a_replay_keeps_each_whisper_where_it_was_given_when_our_later_replies_are_left_out():
    rows = [
        MessageInput(speaker=SpeakerEnum.CALLER, content="Перезвоните мне завтра"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Готово, перезвоним вам завтра."),
        MessageInput(speaker=SpeakerEnum.SYSTEM, content="Предложи запись на субботу.", kind=MessageKindEnum.WHISPER),
    ]

    items = replayed_conversation(
        rows,
        [StandingWhisper("обратный звонок уже оформлен", 2)],
        MessageContentTypeEnum.INPUT_TEXT,
        1,
    )

    assert [item["item"]["content"][0]["text"] for item in items] == [
        "Перезвоните мне завтра",
        f"{WHISPER_PREFIX} обратный звонок уже оформлен",
        f"{WHISPER_PREFIX} Предложи запись на субботу.",
    ]

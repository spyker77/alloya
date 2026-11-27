import asyncio
import contextlib
import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import grpc
import httpx2
import orjson
import pytest
from openai import APIConnectionError, APIStatusError
from openai.types.chat import ChatCompletionChunk

from src.ai.agents.call_end_agent import CallEnding, CallerMove
from src.ai.control import call_end_agent
from src.ai.models import TEXT_MODEL_ORDER, Unit
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers import cascade, control_plane
from src.handlers.call_helpers.cascade import CascadeSession
from src.handlers.call_helpers.conversation_context import ConversationParticipant
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.infrastructure.generation import generation_model_name
from src.infrastructure.speechkit import SpeechSynthesisError, SpeechWord
from tests.handlers._parity import LEGS, callback_terms

HEADER = '{"intent":"question","actions":[],"action":"stay","sentences":['
FIRST = "Цена — 7000 рублей."
SECOND = "Продолжительность — 180 минут."


def _chunk(text, finish, operation):
    return ChatCompletionChunk.construct(
        **{
            "id": "chatcmpl_sentence_test",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": cascade.VOICE_ANSWER_MODEL,
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_sentence_test" if operation else "",
                                "type": "function" if operation else "",
                                "function": {"name": operation or "", "arguments": text},
                            }
                        ]
                    },
                    "finish_reason": finish,
                }
            ],
        }
    )


class SentenceStream:
    def __init__(self, operation):
        self.operation = operation
        self.started = False
        self.chunks = asyncio.Queue()
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def __aiter__(self):
        while (chunk := await self.chunks.get()) is not None:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    def content(self, text, finish):
        self.chunks.put_nowait(_chunk(text, finish, None if self.started else self.operation))
        self.started = True

    def finish(self):
        self.chunks.put_nowait(
            ChatCompletionChunk.model_validate(
                {
                    "id": "chatcmpl_sentence_test",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": cascade.VOICE_ANSWER_MODEL,
                    "choices": [],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32},
                }
            )
        )
        self.chunks.put_nowait(None)


@contextlib.asynccontextmanager
async def _running(monkeypatch, quiet_handler, make_leg):
    leg = make_leg()
    owner = quiet_handler(leg.h)
    owner.realtime = CascadeProvider()
    owner._cp_caller_turns = 1
    owner.state.messages = [MessageInput(SpeakerEnum.CALLER, "Сколько стоит и сколько времени занимает?")]
    owner._cp_conversation_context().participants[0] = ConversationParticipant(None, "Тест")
    session = CascadeSession(owner)
    owner.provider_ws = session
    session.configuration = owner.realtime.build_session_update(owner.assistant_config, "Отвечай по фактам", [])[
        "session"
    ]
    stream = SentenceStream("conversation_turn")
    requests, synthesized, completions, costs = [], [], [], []
    audio, done = asyncio.Event(), asyncio.Event()

    async def create(**request):
        requests.append(request)
        return stream if len(requests) == 1 else SentenceStream("conversation_turn")

    async def synthesize(fragments, voice, role, rate, timeout, usage):
        async for text in fragments:
            synthesized.append(text)
            usage.submitted_characters += len(text)
            pcm = b"\x01\x00" * 480
            usage.received_bytes += len(pcm)
            yield pcm
        usage.completed = True

    async def consume():
        async for event in session:
            await owner._cp_dispatch_provider_event(event)
            if event["type"] == "response.audio.delta" and leg.audio_emitted():
                audio.set()
            if event["type"] == "response.done":
                completions.append(event)
                done.set()

    monkeypatch.setattr(
        cascade,
        "get_generation_client",
        lambda model: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )
    monkeypatch.setattr(cascade, "stream_speech", synthesize)
    monkeypatch.setattr(owner, "_cp_record_vendor_cost", lambda *args: costs.append(args))
    owner._maybe_recover_dead_turn = AsyncMock()
    pump = asyncio.create_task(consume())
    try:
        await owner._cp_send_provider(session, {"type": "response.create"})
        async with asyncio.timeout(3):
            yield SimpleNamespace(
                leg=leg,
                owner=owner,
                session=session,
                stream=stream,
                requests=requests,
                synthesized=synthesized,
                completions=completions,
                costs=costs,
                audio=audio,
                done=done,
            )
    finally:
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
async def test_generation_fallback_preserves_the_reply_and_actual_provider_usage(monkeypatch, quiet_handler, make_leg):
    monkeypatch.setattr(cascade, "CASCADE_PRIMARY_OPEN_TIMEOUT", 0.05)
    primary, backup = TEXT_MODEL_ORDER
    for failure in (429, 503, "connection", "ending_timeout", "slow_open", "unowned_consent"):
        async with _running(monkeypatch, quiet_handler, make_leg) as run:
            requests = []

            async def create(requests, failure, **request):
                requests.append(request)
                if len(requests) == 1:
                    if failure == "slow_open":
                        await asyncio.Future()
                    wire = httpx2.Request("POST", "https://provider.invalid/v1/chat/completions")
                    if failure == "connection":
                        raise APIConnectionError(request=wire)
                    raise APIStatusError(
                        "unavailable",
                        response=httpx2.Response(failure if type(failure) is int else 503, request=wire),
                        body=None,
                    )
                return run.stream

            monkeypatch.setattr(
                cascade,
                "get_generation_client",
                partial(
                    lambda create, model: SimpleNamespace(
                        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
                    ),
                    partial(create, requests, failure),
                ),
            )
            if failure == "unowned_consent":
                run.stream.operation = "schedule_callback"
                run.stream.content(
                    '{"caller_turn":0,"intent":"other","actions":[],"action":"stay","sentences":[],"basis":"Подтверждение",'
                    '"callback":{"all_terms_accepted":true,"destination":"current_line","phone":null,'
                    '"datetime_iso":"2099-01-02T15:00:00","asap":false,"notes":null}}',
                    "tool_calls",
                )
            elif failure in ("connection", "ending_timeout"):
                run.leg.seed_messages([MessageInput(SpeakerEnum.CALLER, "Спасибо, до свидания")])
                del run.owner._cp_spawn_control_tail
                del run.owner._cp_commit_assistant_turn
                run.owner._cp_apply_end = AsyncMock()
                run.owner._cp_record_chat_cost = Mock()

                async def verify(failure, prompt, usage, model):
                    assert model.model_name == generation_model_name(backup)
                    assert [t["content"] for t in orjson.loads(prompt)][-2:] == ["Спасибо, до свидания", "До свидания!"]
                    if failure == "ending_timeout":
                        usage.unmeasured_requests = 1
                        raise TimeoutError()
                    usage.requests = 1
                    usage.input_tokens = 16
                    usage.output_tokens = 8
                    return SimpleNamespace(output=CallEnding(question_pending=False, last_caller_move=CallerMove.CLOSE))

                monkeypatch.setattr(call_end_agent, "run", partial(verify, failure))

                run.stream.content(
                    '{"intent":"other","actions":[],"action":"end","sentences":["До свидания!"],"basis":"Завершение"}',
                    "tool_calls",
                )
            else:
                run.stream.content(
                    HEADER + orjson.dumps(FIRST).decode() + ',"' + SECOND + '"],"basis":"Прайс"}', "tool_calls"
                )
            run.stream.finish()
            await run.done.wait()
            assert len(requests) == 2
            assert [request["model"] for request in requests] == [
                generation_model_name(primary),
                generation_model_name(backup),
            ]
            assert {k: v for k, v in requests[0].items() if k != "model"} == {
                k: v for k, v in requests[1].items() if k != "model"
            }
            reply = run.session.reply
            assert len(run.completions) == 1
            generation = [cost for cost in run.costs if cost[0] is run.owner._cp_conversation_cost_category]
            assert [cost[1] for cost in generation] == [primary, backup]
            assert generation[0][2] == {} and generation[0][4] is False
            assert [cost[3] for cost in generation] == [
                {"response_id": reply.identity, "attempt": 1},
                {"response_id": reply.identity, "attempt": 2},
            ]
            if failure == "unowned_consent":
                assert not run.synthesized and not run.leg.audio_emitted()
                assert reply.control is None and reply.completion_status is CompletionStatusEnum.FAILED
            elif failure in ("connection", "ending_timeout"):
                assert run.synthesized == ["До свидания!"] and run.leg.audio_emitted()
                await run.owner._cp_await_tail()
                if failure == "ending_timeout":
                    run.owner._cp_apply_end.assert_not_awaited()
                    category, model, usage = run.owner._cp_record_chat_cost.call_args.args
                    assert (category, model, usage.requests, usage.unmeasured_requests) == (
                        CostCategoryEnum.CONTROL_PLANE,
                        backup,
                        0,
                        1,
                    )
                    continue
                run.owner._cp_apply_end.assert_awaited_once()
                category, model, usage = run.owner._cp_record_chat_cost.call_args.args
                assert (category, model, usage.input_tokens) == (
                    CostCategoryEnum.CONTROL_PLANE,
                    backup,
                    16,
                )
            else:
                assert run.synthesized == [FIRST, SECOND] and run.leg.audio_emitted()
                assert reply.completion_status is CompletionStatusEnum.COMPLETED
                assert generation[1][4] and generation[1][2][Unit.OUTPUT_TEXT_TOKEN] == 12
                assert run.owner.realtime.completion(run.completions[0]).control.fallback_model is None


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize(
    ("delivery", "failed_open"),
    [("none", False), ("direct", False), ("direct", True), ("held", False), ("eof", False), ("tts_pending", False)],
)
async def test_opened_stream_failure_never_restarts_on_another_provider(
    monkeypatch,
    quiet_handler,
    make_leg,
    delivery,
    failed_open,
):
    spoken = delivery not in ("none", "tts_pending")
    async with _running(monkeypatch, quiet_handler, make_leg) as run:
        if failed_open:

            async def create(**request):
                run.requests.append(request)
                if len(run.requests) == 1:
                    raise APIConnectionError(
                        request=httpx2.Request("POST", "https://provider.invalid/v1/chat/completions")
                    )
                return run.stream

            monkeypatch.setattr(
                cascade,
                "get_generation_client",
                lambda model: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
            )
        if spoken:
            if run.leg.name == "telephony":
                run.owner.tools_executor = CallToolsExecutor(run.owner)
            del run.owner._cp_spawn_control_tail
            del run.owner._maybe_recover_dead_turn
            run.owner._cp_synthesize_reengagement = AsyncMock(return_value=None)
            run.owner._cp_apply_end = AsyncMock()
            if delivery == "held":
                held = asyncio.Event()
                dispatch = run.owner._cp_dispatch_provider_event

                async def capture(event):
                    if event["type"] == "response.audio.delta":
                        run.owner.turn.awaiting_words = True
                    await dispatch(event)
                    if event["type"] == "response.audio.delta":
                        held.set()

                monkeypatch.setattr(run.owner, "_cp_dispatch_provider_event", capture)
                run.owner._cp_tail_lock = asyncio.Lock()
                await run.owner._cp_tail_lock.acquire()
            run.stream.content(HEADER + orjson.dumps(FIRST).decode(), None)
            if delivery == "held":
                await held.wait()
                assert not run.leg.audio_emitted()
            else:
                await run.audio.wait()
        if delivery == "tts_pending":
            pending = asyncio.Event()

            async def delayed_speech(*args):
                pending.set()
                await asyncio.Future()
                yield b""

            monkeypatch.setattr(cascade, "stream_speech", delayed_speech)
            run.stream.content(HEADER + orjson.dumps(FIRST).decode(), None)
            await pending.wait()
        run.stream.chunks.put_nowait(None if delivery in ("eof", "tts_pending") else httpx2.ReadError("stream lost"))
        await run.done.wait()
        if delivery == "held":
            run.owner.turn.awaiting_words = False
            await run.owner._cp_release_patience_now()
            assert run.leg.audio_emitted()
            run.owner._cp_tail_lock.release()
        if spoken:
            await run.owner._cp_await_tail()
            run.owner._cp_apply_end.assert_awaited_once()
            run.owner._cp_synthesize_reengagement.assert_awaited_once()
            assert run.owner.debt.answered_turn != run.owner._cp_caller_turns
        attempts = [request["model"] for request in run.requests]
        expected = TEXT_MODEL_ORDER if failed_open else TEXT_MODEL_ORDER[:1]
        assert attempts == [generation_model_name(model) for model in expected] and run.stream.closed
        assert run.synthesized == ([FIRST] if spoken else [])
        expected_status = CompletionStatusEnum.INCOMPLETE if delivery == "tts_pending" else CompletionStatusEnum.FAILED
        assert run.session.reply.completion_status is expected_status
        assert run.session.reply.control is None
        assert len(run.session.reply.generations) == len(expected)


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
async def test_generation_fallback_does_not_retry_permanent_failure_or_stale_authority(
    monkeypatch,
    quiet_handler,
    make_leg,
):
    monkeypatch.setattr(cascade, "CASCADE_PRIMARY_OPEN_TIMEOUT", 0.05)
    for boundary in (
        400,
        401,
        403,
        "denied_on_timeout",
        "billing",
        "billing_type",
        "stale",
        "pending",
        "cancel",
        "both_failed",
    ):
        async with _running(monkeypatch, quiet_handler, make_leg) as run:
            requests = []

            async def create(requests, boundary, **request):
                requests.append(request)
                if boundary == "denied_on_timeout":
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.Future()
                    boundary = 401
                if boundary == "stale":
                    run.owner._cp_response_origins[run.session.reply.identity].retired = True
                elif boundary == "pending":
                    run.owner.turn.awaiting_words = True
                elif boundary == "cancel":
                    raise asyncio.CancelledError()
                status = boundary if type(boundary) is int else 429 if boundary.startswith("billing") else 503
                raise APIStatusError(
                    "unavailable",
                    response=httpx2.Response(
                        status, request=httpx2.Request("POST", "https://provider.invalid/v1/chat/completions")
                    ),
                    body={"code": "insufficient_quota", "type": "insufficient_quota"}
                    if boundary == "billing"
                    else {"type": "billing_hard_limit_reached"}
                    if boundary == "billing_type"
                    else None,
                )

            monkeypatch.setattr(
                cascade,
                "get_generation_client",
                partial(
                    lambda create, model: SimpleNamespace(
                        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
                    ),
                    partial(create, requests, boundary),
                ),
            )
            await run.done.wait()
            assert len(requests) == (2 if boundary == "both_failed" else 1)
            assert not run.synthesized and not run.leg.audio_emitted()
            assert run.session.reply.control is None
            assert run.session.reply.completion_status is not CompletionStatusEnum.COMPLETED
            generation = [cost for cost in run.costs if cost[0] is run.owner._cp_conversation_cost_category]
            assert len(generation) == len(requests) and all(cost[4] is False for cost in generation)


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
async def test_generation_fallback_keeps_the_original_deadline(monkeypatch, quiet_handler, make_leg):
    timeout_at = asyncio.timeout_at
    deadlines = []

    def capture(when):
        deadline = timeout_at(when)
        deadlines.append(deadline)
        return deadline

    monkeypatch.setattr(cascade.asyncio, "timeout_at", capture)
    async with _running(monkeypatch, quiet_handler, make_leg) as run:
        requests = []

        async def create(**request):
            requests.append(request)
            if len(requests) == 1:
                assert len(deadlines) == 1
                raise APIConnectionError(request=httpx2.Request("POST", "https://provider.invalid/v1/chat/completions"))
            assert len(deadlines) == 1
            deadlines[0].reschedule(asyncio.get_running_loop().time())
            await asyncio.Future()

        monkeypatch.setattr(
            cascade,
            "get_generation_client",
            lambda model: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
        )
        await run.done.wait()
        assert deadlines[0].expired() and len(requests) == 2
        assert run.completions[0]["response"]["status_details"]["reason"] == "native_reply_deadline_exhausted"
        assert not run.synthesized and not run.leg.audio_emitted()
        assert run.session.reply.control is None


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize("fragmented", [False, True])
async def test_confirmation_without_an_owned_readback_cannot_release_control(
    monkeypatch,
    quiet_handler,
    make_leg,
    fragmented,
):
    async with _running(monkeypatch, quiet_handler, make_leg) as run:
        run.stream.operation = "schedule_callback"
        prefix = '{"intent":"question","actions":[],"action":"stay","sentences":["' + FIRST + '"],'
        tail = (
            '"basis":"Подтверждение","caller_turn":0,"callback":{"all_terms_accepted":true,'
            '"destination":"current_line","phone":null,"datetime_iso":"2099-01-02T15:00:00",'
            '"asap":false,"notes":null}}'
        )
        if fragmented:
            run.stream.content(prefix, None)
            await run.audio.wait()
            run.stream.content(tail, "tool_calls")
        else:
            run.stream.content(prefix + tail, "tool_calls")
        run.stream.finish()
        await run.done.wait()
        callback_schema = next(
            tool["function"]["parameters"]["properties"]["callback"]
            for tool in run.requests[0]["tools"]
            if tool["function"]["name"] == "schedule_callback"
        )
        assert callback_schema["properties"]["all_terms_accepted"]["enum"] == [False]
        assert bool(run.leg.audio_bytes()) is fragmented
        assert run.synthesized == ([FIRST] if fragmented else [])
        assert run.completions[0]["control"] is None
        assert run.session.reply.completion_status is CompletionStatusEnum.FAILED


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize("cut", [False, True])
@pytest.mark.parametrize("samples", [9600, 9603], ids=["whole_ms", "fractional_ms"])
async def test_finished_sentence_history_survives_metadata_cancellation_without_waiting_for_recognition(
    monkeypatch,
    quiet_handler,
    make_leg,
    cut,
    samples,
):
    release = asyncio.Event()

    async def recognize(pcm, rate, usage):
        await release.wait()
        for word in ():
            yield word

    monkeypatch.setattr(control_plane, "transcribe_clip", recognize)
    try:
        async with _running(monkeypatch, quiet_handler, make_leg) as run:

            async def synthesize(fragments, voice, role, rate, timeout, usage):
                async for text in fragments:
                    usage.submitted_characters += len(text)
                    pcm = b"\x01\x00" * samples
                    usage.received_bytes += len(pcm)
                    yield pcm
                usage.completed = True

            monkeypatch.setattr(cascade, "stream_speech", synthesize)
            run.stream.content(HEADER + orjson.dumps(FIRST).decode(), None)
            await run.audio.wait()
            for _ in range(20):
                await asyncio.sleep(0)
            reply = run.session.reply
            assert reply.synthesis[0].completed and not run.done.is_set()
            origin = run.owner._cp_response_origins[reply.identity]
            playback = origin.playback
            total_ms = playback.sent_bytes * 1000 // (playback.sample_rate * 2)
            playback.queued_until = run.owner.clock.now() + (0.2 if cut else -1)
            if run.leg.name == "web":
                run.owner._cp_on_playback_position(reply.item_id, total_ms // 2 if cut else total_ms, True)
            run.owner._cp_retire_response()
            await origin.history_task
            assert origin.history is not None
            assert origin.history.content == (FIRST if not cut and samples == 9600 else "")
            assert origin.history.interrupted
            assert origin.control is None
            assert run.owner._cp_readback_delivered_at(origin.history_sequence) is None
            assert run.owner.debt.answered_turn != run.owner._cp_caller_turns
            assert not release.is_set()
    finally:
        release.set()


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize("retry_sentence", [None, FIRST, SECOND], ids=["healthy", "retry-first", "retry-second"])
async def test_complete_sentences_reach_transport_before_generation_eof_and_bill_each_request(
    monkeypatch,
    quiet_handler,
    make_leg,
    retry_sentence,
    subtests,
):
    for intent in ("question", "other"):
        with subtests.test(intent=intent):
            intent_header = HEADER.replace('"intent":"question"', f'"intent":"{intent}"')
            async with _running(monkeypatch, quiet_handler, make_leg) as run:

                async def synthesize(fragments, voice, role, rate, timeout, usage):
                    async for text in fragments:
                        run.synthesized.append(text)
                        usage.submitted_characters += len(text)
                        if text == retry_sentence and run.synthesized.count(text) == 1:
                            raise SpeechSynthesisError() from grpc.aio.AioRpcError(grpc.StatusCode.UNAVAILABLE, (), ())
                        pcm = b"\x01\x00" * 480
                        usage.received_bytes += len(pcm)
                        yield pcm
                    usage.completed = True

                monkeypatch.setattr(cascade, "stream_speech", synthesize)
                header = intent_header.replace('"callback":null,', "") if retry_sentence is None else intent_header
                run.stream.content(header + orjson.dumps(FIRST).decode(), None)
                await run.audio.wait()
                assert run.leg.audio_bytes()
                assert run.synthesized == [FIRST] * (2 if retry_sentence == FIRST else 1)
                assert not run.done.is_set() and not run.stream.closed
                run.stream.content("," + orjson.dumps(SECOND).decode() + '],"basis":"Ответ по условиям"}', "stop")
                run.stream.finish()
                await run.done.wait()
                reply = run.session.reply
                assert reply.text == FIRST + " " + SECOND
                assert reply.completion_status is CompletionStatusEnum.COMPLETED
                expected = [
                    sentence for sentence in (FIRST, SECOND) for _ in range(2 if sentence == retry_sentence else 1)
                ]
                assert run.synthesized == expected
                assert len(run.requests) == 1
                assert run.requests[0]["tool_choice"] == "required"
                assert run.requests[0]["parallel_tool_calls"] is False
                assert run.requests[0]["reasoning_effort"] == "none"
                synthesis = [cost for cost in run.costs if cost[0] is CostCategoryEnum.SPEECH_SYNTHESIS]
                assert [cost[2] for cost in synthesis] == [{Unit.SYNTHESIS_REQUEST: 1}] * len(expected)
                assert [cost[3]["submitted_characters"] for cost in synthesis] == list(map(len, expected))
                failed_index = expected.index(retry_sentence) if retry_sentence is not None else None
                assert [cost[4] for cost in synthesis] == [index != failed_index for index in range(len(expected))]
                generation = [cost for cost in run.costs if cost[0] is run.owner._cp_conversation_cost_category]
                assert len(generation) == 1
                assert generation[0][2] == {
                    Unit.INPUT_TEXT_TOKEN: 20,
                    Unit.CACHED_INPUT_TEXT_TOKEN: 0,
                    Unit.OUTPUT_TEXT_TOKEN: 12,
                }
                assert generation[0][4]
                assert run.completions[0]["control"]["actions"] == []
                assert run.stream.closed


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize(
    "boundary",
    ["complete", "withdrawal", "correction", "withdrawal_pending", "correction_pending", "invalid", "disconnect"],
)
async def test_early_callback_answer_cannot_export_control_before_current_valid_metadata(
    monkeypatch,
    quiet_handler,
    make_leg,
    boundary,
):
    async with _running(monkeypatch, quiet_handler, make_leg) as run:
        run.stream.operation = "schedule_callback"
        prefix = '{"caller_turn":0,"intent":"question","actions":[],"action":"stay","sentences":['
        run.stream.content(prefix + orjson.dumps(FIRST).decode(), None)
        await run.audio.wait()
        assert run.synthesized == [FIRST] and run.leg.audio_bytes()
        assert not run.done.is_set() and not run.completions and not run.stream.closed
        reply = run.session.reply
        origin = run.owner._cp_response_origins[reply.identity]
        assert origin.control is None
        recognition = asyncio.Event()
        recognizing = None
        if boundary.startswith(("withdrawal", "correction")):
            caller = (
                "Не перезванивайте" if boundary.startswith("withdrawal") else "Нет, в семнадцать, а не в пятнадцать"
            )
            run.owner.update_call_messages.side_effect = run.owner.state.messages.append
            run.owner._cp_replay.forwarded((bytes(cascade.CASCADE_RATE * 2 * 3),), cascade.CASCADE_RATE, 1)
            run.owner._cp_replay.committed(False, run.owner.clock.now())
            run.owner._cp_replay.bind_input("input_callback_revision")
            run.owner._cp_replay.requested()

            async def recognize():
                await recognition.wait()
                await run.owner._cp_ingest_caller_transcript(
                    {"item_id": "input_callback_revision", "content_index": 0, "transcript": caller}
                )

            recognizing = run.session.recognized = asyncio.create_task(recognize())
            if not boundary.endswith("pending"):
                recognition.set()
                await recognizing
                assert not run.session.current(reply)
        if boundary == "disconnect":
            run.stream.chunks.put_nowait(ConnectionError("Metadata disconnected"))
        else:
            run.stream.content(
                '],"callback":{"destination":"current_line","phone":null,"datetime_iso":"2099-01-02T15:00:00","asap":false,"notes":null},"basis":'
                + ("null}" if boundary == "invalid" else '"Текущая просьба"}'),
                "stop",
            )
            run.stream.finish()
        if boundary.endswith("pending"):
            for _ in range(20):
                await asyncio.sleep(0)
            assert not run.done.is_set() and reply.control is None
            recognition.set()
            await recognizing
            assert not run.session.current(reply)
        await run.done.wait()
        if boundary == "complete":
            assert reply.completion_status is CompletionStatusEnum.COMPLETED
            assert run.completions[0]["control"]["actions"] == ["schedule_callback"]
        else:
            assert reply.completion_status is not CompletionStatusEnum.COMPLETED
            assert run.completions[0]["control"] is None
            assert run.owner.debt.answered_turn != run.owner._cp_caller_turns
        assert run.synthesized == [FIRST]
        if recognizing is None:
            assert len(run.requests) == 1
        else:
            assert run.owner.state.messages[-1].content == caller
        assert run.stream.closed


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize(
    "content,finish,usage",
    [("", "stop", True), (" \n\t", "stop", True), ("", None, True), ("", None, False), (None, None, False)],
)
async def test_empty_completed_stream_keeps_incomplete_recovery_and_received_usage(
    monkeypatch,
    quiet_handler,
    make_leg,
    content,
    finish,
    usage,
    caplog,
):
    async with _running(monkeypatch, quiet_handler, make_leg) as run:
        if content is not None:
            run.stream.content(content, finish)
        if usage:
            run.stream.finish()
        else:
            run.stream.chunks.put_nowait(None)
        await run.done.wait()
        reply = run.session.reply
        assert reply.completion_status is CompletionStatusEnum.INCOMPLETE
        assert not run.synthesized and not run.leg.audio_bytes()
        assert not reply.text and reply.validation_feedback is None
        assert run.completions[0]["control"] is None
        generation = [cost for cost in run.costs if cost[0] is run.owner._cp_conversation_cost_category]
        assert len(generation) == 1 and generation[0][4] is usage
        assert generation[0][2] == (
            {Unit.INPUT_TEXT_TOKEN: 20, Unit.CACHED_INPUT_TEXT_TOKEN: 0, Unit.OUTPUT_TEXT_TOKEN: 12} if usage else {}
        )
        assert run.stream.closed
        assert (
            f"finish={finish!r} content_chars={len(content or '')} chunks={int(content is not None) + int(usage)}"
            in caplog.text
        )
        assert f"output_tokens={12 if usage else None}" in caplog.text
        assert f"provider_id={('chatcmpl_sentence_test' if content is not None else None)!r}" in caplog.text
        assert run.owner.state.messages[0].content not in caplog.text


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize(
    "failure",
    [
        "invalid_final",
        "calculation_with_callback",
        "unknown_field",
        "invalid_sentences",
        "duplicate_key",
        "length",
        "content_filter",
        "missing_stop",
        "connection",
        "cancel",
    ],
)
async def test_failed_stream_keeps_released_prefix_without_control_or_full_answer_credit(
    monkeypatch,
    quiet_handler,
    make_leg,
    failure,
    caplog,
    subtests,
):
    for intent in ("question", "other"):
        with subtests.test(intent=intent):
            intent_header = HEADER.replace('"intent":"question"', f'"intent":"{intent}"')
            async with _running(monkeypatch, quiet_handler, make_leg) as run:
                if failure == "calculation_with_callback":
                    run.stream.operation = "calculate_answer"
                    run.stream.content(intent_header.removesuffix('"sentences":[') + '"basis":"4 × ', None)
                    intent_header = '940 = 3760","sentences":['
                run.stream.content(intent_header + orjson.dumps(FIRST).decode(), None)
                await run.audio.wait()
                if failure == "cancel":
                    run.session.reply.task.cancel()
                elif failure == "connection":
                    run.stream.chunks.put_nowait(ConnectionError("Generation disconnected"))
                else:
                    suffix = {
                        "invalid_final": '],"basis":null}',
                        "calculation_with_callback": '],"caller_turn":0,"callback":{}}',
                        "unknown_field": '],"basis":"Ответ","PRIVATE_FIELD":"PRIVATE_CONTENT"}',
                        "invalid_sentences": ',1],"basis":"Ответ"}',
                        "duplicate_key": '],"basis":"Ответ","action":"end"}',
                        "length": '],"basis":"Незакончено',
                        "content_filter": '],"basis":"Незакончено',
                        "missing_stop": '],"basis":"Ответ по условиям"}',
                    }[failure]
                    finish = (
                        failure
                        if failure in ("length", "content_filter")
                        else None
                        if failure == "missing_stop"
                        else "stop"
                    )
                    run.stream.content(suffix, finish)
                    run.stream.finish()
                await run.done.wait()
                reply = run.session.reply
                assert reply.completion_status is not CompletionStatusEnum.COMPLETED
                assert reply.text == FIRST
                assert run.completions[0]["control"] is None
                assert reply.validation_feedback is None
                assert run.owner.debt.answered_turn != run.owner._cp_caller_turns
                assert run.stream.closed
                if failure == "unknown_field":
                    assert "PRIVATE_FIELD" not in caplog.text and "PRIVATE_CONTENT" not in caplog.text
                if failure in ("length", "content_filter"):
                    content = intent_header + orjson.dumps(FIRST).decode() + suffix
                    assert reply.incomplete and reply.generations[-1].usage is None
                    assert run.stream.chunks.qsize() == 2
                    generation = [cost for cost in run.costs if cost[0] is run.owner._cp_conversation_cost_category]
                    assert len(generation) == 1 and generation[0][2] == {} and generation[0][4] is False
                    assert (
                        f"finish={finish!r} content_chars={len(content)} chunks=2 output_tokens=None "
                        "provider_id='chatcmpl_sentence_test'" in caplog.text
                    )
                    assert content not in caplog.text
                    assert run.owner.state.messages[0].content not in caplog.text
                synthesis = [cost for cost in run.costs if cost[0] is CostCategoryEnum.SPEECH_SYNTHESIS]
                assert len(synthesis) == 1
                assert synthesis[0][4]


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize(
    "header,sentences,awaiting_confirmation",
    [
        ({"intent": "other", "actions": [], "action": "end"}, ["До свидания!"], False),
        ({"intent": "question", "actions": [], "action": "end"}, [FIRST], False),
        ({"intent": "other", "actions": [], "action": "stay"}, ["Готово, перезвоним."], True),
    ],
    ids=["farewell", "answer_end", "callback_result"],
)
async def test_control_speech_retains_complete_decision_and_pending_confirmation_authority(
    monkeypatch,
    quiet_handler,
    make_leg,
    header,
    sentences,
    awaiting_confirmation,
):
    async with _running(monkeypatch, quiet_handler, make_leg) as run:
        if awaiting_confirmation:
            run.owner._cp_callback_result_notice = control_plane.CallbackResultNotice(
                callback_terms("2099-01-02T12:00:00+00:00|"),
                None,
                "Перезвон запланирован.",
                "Перезвон запланирован.",
                control_plane.CallbackDeliveryEnum.PENDING,
            )
        partial = orjson.dumps({**header, "sentences": sentences}).decode()[:-1]
        run.stream.content(partial, None)
        for _ in range(15):
            await asyncio.sleep(0)
        assert run.requests and not run.synthesized and not run.leg.audio_emitted()
        run.stream.content(',"basis":"Текущая просьба учтена"}', "stop")
        run.stream.finish()
        await run.done.wait()
        if awaiting_confirmation:
            assert run.session.reply.completion_status is CompletionStatusEnum.FAILED
            assert not run.synthesized and not run.leg.audio_emitted()
            assert run.completions[0]["control"] is None
            assert run.owner._cp_callback_result_notice.delivery is control_plane.CallbackDeliveryEnum.PENDING
        else:
            assert run.session.reply.completion_status is CompletionStatusEnum.COMPLETED
            assert run.leg.audio_emitted()
            assert run.session.reply.text == sentences[0]


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
async def test_unfinished_string_never_reaches_synthesis(monkeypatch, quiet_handler, make_leg):
    async with _running(monkeypatch, quiet_handler, make_leg) as run:
        encoded = json.dumps(FIRST)
        run.stream.content(HEADER, None)
        for character in encoded[:-1]:
            run.stream.content(character, None)
            await asyncio.sleep(0)
        for _ in range(15):
            await asyncio.sleep(0)
        assert run.requests and not run.synthesized
        run.stream.content(encoded[-1] + '],"basis":"Условия компании"}', "stop")
        run.stream.finish()
        await run.done.wait()
        assert run.synthesized == [FIRST]
        assert run.session.reply.completion_status is CompletionStatusEnum.COMPLETED


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize(
    "suffix",
    [' ],"basis":"Условия компании"} BAD', ' "второе предложение"', ' ] "basis":"Условия компании"'],
    ids=["trailing_junk", "missing_sentence_comma", "missing_field_comma"],
)
async def test_already_invalid_nonterminal_json_never_reaches_synthesis(
    monkeypatch,
    quiet_handler,
    make_leg,
    suffix,
):
    async with _running(monkeypatch, quiet_handler, make_leg) as run:
        run.stream.content(HEADER + orjson.dumps(FIRST).decode() + suffix, None)
        for _ in range(15):
            await asyncio.sleep(0)
        assert run.requests and not run.synthesized and not run.leg.audio_emitted()
        run.stream.content("", "stop")
        run.stream.finish()
        await run.done.wait()
        assert run.session.reply.completion_status is CompletionStatusEnum.FAILED
        assert run.completions[0]["control"] is None
        assert not run.session.reply.text


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize("terminal_usage,with_choice", [(False, False), (True, False), (True, True)])
async def test_interim_usage_cannot_certify_the_final_generation_charge(
    monkeypatch,
    quiet_handler,
    make_leg,
    terminal_usage,
    with_choice,
):
    async with _running(monkeypatch, quiet_handler, make_leg) as run:
        chunk = _chunk(HEADER + orjson.dumps(FIRST).decode(), None, "conversation_turn").model_dump(mode="json")
        chunk["usage"] = {"prompt_tokens": 20, "completion_tokens": 1, "total_tokens": 21}
        run.stream.chunks.put_nowait(ChatCompletionChunk.model_validate(chunk))
        run.stream.started = True
        await run.audio.wait()
        if terminal_usage:
            if with_choice:
                final = _chunk('],"basis":"Условия компании"}', "tool_calls", None).model_dump(mode="json")
                final["usage"] = {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32}
                run.stream.chunks.put_nowait(ChatCompletionChunk.construct(**final))
                run.stream.chunks.put_nowait(None)
            else:
                run.stream.content('],"basis":"Условия компании"}', "stop")
                run.stream.chunks.put_nowait(
                    ChatCompletionChunk.model_validate(
                        {
                            "id": "chatcmpl_sentence_test",
                            "object": "chat.completion.chunk",
                            "created": 0,
                            "model": cascade.VOICE_ANSWER_MODEL,
                            "choices": [],
                            "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32},
                        }
                    )
                )
        else:
            run.stream.chunks.put_nowait(ConnectionError("No terminal usage"))
        await run.done.wait()
        generation = [cost for cost in run.costs if cost[0] is run.owner._cp_conversation_cost_category]
        assert len(generation) == 1
        assert generation[0][4] is terminal_usage
        if terminal_usage:
            assert run.stream.closed
            assert run.completions[0]["response"]["status"] == "completed"
        assert generation[0][2] == (
            {
                Unit.INPUT_TEXT_TOKEN: 20,
                Unit.CACHED_INPUT_TEXT_TOKEN: 0,
                Unit.OUTPUT_TEXT_TOKEN: 12,
            }
            if terminal_usage
            else {}
        )


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize("release_first", [False, True])
async def test_incomplete_sentence_history_follows_released_pcm_in_both_completion_orders(
    monkeypatch,
    quiet_handler,
    make_leg,
    release_first,
):
    async with _running(monkeypatch, quiet_handler, make_leg) as run:
        produced = asyncio.Event()

        async def synthesize(fragments, voice, role, rate, timeout, usage):
            async for text in fragments:
                usage.submitted_characters += len(text)
                pcm = b"\x01\x00" * 9600
                usage.received_bytes += len(pcm)
                run.owner.turn.awaiting_words = True
                yield pcm
                produced.set()
            usage.completed = True

        async def recognize(pcm, rate, usage):
            usage.submitted_bytes = usage.sent_bytes = len(pcm)
            yield (SpeechWord("Цена", 0, 150),)
            usage.completed = True

        monkeypatch.setattr(cascade, "stream_speech", synthesize)
        monkeypatch.setattr(control_plane, "transcribe_clip", recognize)
        run.stream.content(HEADER + orjson.dumps(FIRST).decode(), None)
        await produced.wait()
        assert not run.leg.audio_emitted()
        if release_first:
            run.owner.turn.awaiting_words = False
            await run.owner._cp_release_patience_now()
            assert run.leg.audio_emitted()
        run.stream.content('],"basis":"Оборвано', "length")
        await run.done.wait()
        if not release_first:
            run.owner.turn.awaiting_words = False
            await run.owner._cp_release_patience_now()
        await run.owner._cp_drain_history()
        origin = run.owner._cp_response_origins[run.session.reply.identity]
        assert run.leg.audio_emitted()
        assert not origin.playback.completed_prefixes
        assert origin.completion_status is CompletionStatusEnum.INCOMPLETE
        assert origin.history.content == "Цена"
        assert origin.history.interrupted
        assert run.owner.debt.answered_turn != run.owner._cp_caller_turns
        generation = [cost for cost in run.costs if cost[0] is run.owner._cp_conversation_cost_category]
        assert len(generation) == 1
        assert generation[0][2] == {} and not generation[0][4]


@pytest.mark.parametrize("make_leg", LEGS, ids=["web", "telephony"])
@pytest.mark.parametrize("delivery", ["cut-second", "both-complete", "first-held"])
async def test_completed_unit_survives_cut_second_sentence_but_not_a_shorter_playback_receipt(
    monkeypatch,
    quiet_handler,
    make_leg,
    delivery,
):
    release = asyncio.Event()
    second = asyncio.Event()
    units = asyncio.Queue()

    async def recognize(pcm, rate, usage):
        await release.wait()
        yield (SpeechWord(FIRST, 0, 350), SpeechWord(SECOND, 400, 750))
        usage.completed = True

    monkeypatch.setattr(control_plane, "transcribe_clip", recognize)
    try:
        async with _running(monkeypatch, quiet_handler, make_leg) as run:
            unit_done = run.owner._cp_on_audio_unit_done

            def completed(event):
                unit_done(event)
                units.put_nowait(event)

            monkeypatch.setattr(run.owner, "_cp_on_audio_unit_done", completed)

            async def synthesize(fragments, voice, role, rate, timeout, usage):
                async for text in fragments:
                    usage.submitted_characters += len(text)
                    pcm = b"\x01\x00" * 9600
                    usage.received_bytes += len(pcm)
                    if delivery == "first-held" and text == FIRST:
                        run.owner.turn.awaiting_words = True
                    yield pcm
                    if text == SECOND:
                        second.set()
                        if delivery == "cut-second":
                            await release.wait()
                usage.completed = True

            monkeypatch.setattr(cascade, "stream_speech", synthesize)
            run.stream.content(HEADER + orjson.dumps(FIRST).decode(), None)
            await units.get()
            if delivery == "first-held":
                assert not run.leg.audio_emitted()
                run.owner.turn.awaiting_words = False
                await run.owner._cp_release_patience_now()
                assert run.leg.audio_emitted()
            else:
                await run.audio.wait()
            run.stream.content("," + orjson.dumps(SECOND).decode(), None)
            await second.wait()
            if delivery != "cut-second":
                await units.get()
            reply = run.session.reply
            origin = run.owner._cp_response_origins[reply.identity]
            playback = origin.playback
            assert len(playback.completed_prefixes) == (2 if delivery == "both-complete" else 1)
            assert playback.sent_bytes == playback.sample_rate * 2 * 800 // 1000
            playback.queued_until = run.owner.clock.now() + (0.2 if delivery == "cut-second" else -1)
            run.owner._cp_on_caller_speech()
            await origin.history_task
            expected = FIRST if delivery == "cut-second" else f"{FIRST} {SECOND}"
            assert origin.history.content == expected and origin.history.interrupted
            release.set()
            await run.owner._cp_drain_history()
            assert playback.words and origin.history.content == expected
            run.owner._cp_on_playback_position(reply.item_id, 320, True)
            await origin.history_task
            assert origin.history.content == ""
            assert origin.control is None
            assert run.owner._cp_readback_delivered_at(origin.history_sequence) is None
            assert run.owner.debt.answered_turn != origin.caller_turn
    finally:
        release.set()

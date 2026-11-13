import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import orjson
import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from src.ai.agents.callback_extract_agent import (
    CallbackDeps,
    ExtractedCallback,
    build_instructions,
    callback_output_valid,
    callback_prompt,
)
from src.ai.prompt_assembler import RU_WEEKDAYS
from src.enums.telephony import CallbackDestinationEnum, CallbackRequestEnum, SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.utils import time_utils
from src.utils.time_utils import current_business_time
from tests.manual import probe_callback_extract as probe
from tests.manual._conversation_runner import RunResult, score
from tests.manual._reception_scenarios import PRAGMATICS as SCENARIOS


@pytest.mark.parametrize(
    ("output", "cause"),
    [
        ({}, "validation_error"),
        ({"request_turn": 0, "request_state": "absent", "destination": "unchanged"}, "model_retry"),
    ],
)
async def test_callback_probe_retains_validation_failures(capsys, output, cause):
    case = next(case for case in probe.CASES if case.name == "delivery-is-not-a-callback")

    def respond(messages, info):
        return ModelResponse([ToolCallPart(info.output_tools[0].name, output)])

    with probe.callback_extract_agent.override(model=FunctionModel(respond)):
        problems = await probe.run_case(case, probe.CALLER_TIME)

    assert len(problems) == 1 and "Exceeded maximum output retries (1)" in problems[0]
    line = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("EXTRACT_FAILURE"))
    messages = orjson.loads(line.split(" ", 3)[-1])
    responses = [message for message in messages if message["kind"] == "response"]
    assert len(responses) == 2
    assert [message["parts"][0]["args"] for message in responses] == [output, output]
    retries = [part for message in messages for part in message["parts"] if part.get("outcome") == "retried"]
    assert retries and retries[0]["retry"]["cause"] == cause


@pytest.mark.parametrize("outcome", ["timeout", "provider_error"])
async def test_callback_probe_retains_failed_requests_and_continues_the_bank(monkeypatch, outcome):
    case = next(case for case in probe.CASES if case.name == "appointment-is-not-a-callback")
    cancelled = asyncio.Event()

    async def fail(*args, **kwargs):
        if outcome == "provider_error":
            raise RuntimeError("provider unavailable")
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(probe, "CALLBACK_EXTRACT_DEADLINE", 0.01, raising=False)
    agent_run = AsyncMock(side_effect=fail)
    monkeypatch.setattr(probe.callback_extract_agent, "run", agent_run)
    async with asyncio.timeout(1):
        problems = await probe.run_case(case, probe.CALLER_TIME)
    assert len(problems) == 1 and problems[0].startswith("extraction failed:")
    assert ("TimeoutError" in problems[0]) is (outcome == "timeout")
    assert cancelled.is_set() is (outcome == "timeout")
    agent_run.side_effect = None
    agent_run.return_value = SimpleNamespace(
        output=ExtractedCallback(
            request_turn=None,
            request_state=CallbackRequestEnum.ABSENT,
            destination=CallbackDestinationEnum.UNCHANGED,
        )
    )
    assert await probe.run_case(case, probe.CALLER_TIME) == []
    assert agent_run.await_count == 2


async def test_callback_probe_rejects_false_authorization_and_preserves_positive_controls(monkeypatch):
    now = current_business_time()
    for case in probe.CASES:
        for request_state in CallbackRequestEnum:
            output = ExtractedCallback(
                request_turn=(
                    None
                    if request_state is CallbackRequestEnum.ABSENT
                    else next(
                        index
                        for index, line in enumerate(case.transcript.strip().splitlines())
                        if line.startswith("собеседник:")
                    )
                ),
                request_state=request_state,
                datetime_iso=(now + timedelta(days=1)).isoformat(),
                destination=CallbackDestinationEnum.UNCHANGED,
            )
            monkeypatch.setattr(
                probe.callback_extract_agent, "run", AsyncMock(return_value=SimpleNamespace(output=output))
            )
            problems = await probe.run_case(case, now)
            request_errors = [problem for problem in problems if problem.startswith("request_state:")]
            assert bool(request_errors) is (request_state not in case.states)


@pytest.mark.parametrize(
    ("name", "turn", "phone", "asap", "datetime_iso"),
    [
        ("confirmed-over-misheard", 2, "80001234567", False, "2026-10-10T20:00:00"),
        ("mid-dictation-correction", 3, "80009530087", True, None),
        ("cancelled-then-asked-again", 4, None, False, "2026-10-10T17:00:00"),
        ("alternate-corrected-to-current-line", 2, None, False, "2026-10-10T15:00:00"),
    ],
)
async def test_callback_probe_requires_readback_of_all_current_terms(
    monkeypatch,
    name,
    turn,
    phone,
    asap,
    datetime_iso,
):
    case = next(case for case in probe.CASES if case.name == name)
    for state in (CallbackRequestEnum.ACTIVE, CallbackRequestEnum.CONFIRMED):
        output = ExtractedCallback(
            request_turn=turn,
            request_state=state,
            phone=phone,
            asap=asap,
            datetime_iso=datetime_iso,
            destination=case.destination,
        )
        monkeypatch.setattr(probe.callback_extract_agent, "run", AsyncMock(return_value=SimpleNamespace(output=output)))
        problems = await probe.run_case(case, probe.CALLER_TIME)
        assert bool(problems) is (state is CallbackRequestEnum.CONFIRMED), problems


async def test_callback_probe_checks_consent_source_destination_and_inactive_terms(monkeypatch, subtests):
    outputs = [
        (
            "no-number-tomorrow",
            ExtractedCallback(
                request_turn=0,
                request_state=CallbackRequestEnum.ACTIVE,
                destination=CallbackDestinationEnum.UNCHANGED,
                datetime_iso="2026-10-10T10:00:00",
            ),
            {"request_turn": 1},
        ),
        (
            "greeting-led-same-number-confirmation",
            ExtractedCallback(
                request_turn=3,
                request_state=CallbackRequestEnum.CONFIRMED,
                destination=CallbackDestinationEnum.CURRENT_LINE,
                datetime_iso="2026-10-10T15:00:00",
            ),
            {"request_turn": 1},
        ),
        (
            "named-consent-with-independent-question",
            ExtractedCallback(
                request_turn=2,
                request_state=CallbackRequestEnum.CONFIRMED,
                destination=CallbackDestinationEnum.CURRENT_LINE,
                datetime_iso="2026-10-10T15:00:00",
            ),
            {"destination": CallbackDestinationEnum.UNCHANGED},
        ),
        (
            "pending-request-withdrawn",
            ExtractedCallback(
                request_turn=2,
                request_state=CallbackRequestEnum.WITHDRAWN,
                destination=CallbackDestinationEnum.UNCHANGED,
            ),
            {"phone": "80009530098", "destination": CallbackDestinationEnum.ALTERNATE, "asap": True},
        ),
        (
            "appointment-is-not-a-callback",
            ExtractedCallback(
                request_turn=None,
                request_state=CallbackRequestEnum.ABSENT,
                destination=CallbackDestinationEnum.UNCHANGED,
            ),
            {"datetime_iso": "2026-10-10T15:00:00"},
        ),
    ]
    for name, withdrawal, other_turn in (
        ("retry-declined-withdrawal", 2, 0),
        ("interrupted-readbacks-then-withdrawal", 21, 2),
        ("pending-request-withdrawn", 2, 0),
        ("cancelled-then-silent", 2, 4),
    ):
        outputs.append(
            (
                name,
                ExtractedCallback(
                    request_turn=withdrawal,
                    request_state=CallbackRequestEnum.WITHDRAWN,
                    destination=CallbackDestinationEnum.UNCHANGED,
                ),
                {"request_turn": other_turn},
            )
        )
    outputs.extend(
        [
            (
                "retry-declined-withdrawal",
                ExtractedCallback(
                    request_turn=2,
                    request_state=CallbackRequestEnum.WITHDRAWN,
                    destination=CallbackDestinationEnum.CURRENT_LINE,
                ),
                {"request_state": CallbackRequestEnum.CONFIRMED},
            ),
            (
                "keep-callback-cancel-order",
                ExtractedCallback(
                    request_turn=2,
                    request_state=CallbackRequestEnum.ACTIVE,
                    destination=CallbackDestinationEnum.UNCHANGED,
                    datetime_iso="2026-10-10T09:00:00",
                ),
                {"request_state": CallbackRequestEnum.WITHDRAWN},
            ),
        ]
    )
    for name, valid, changes in outputs:
        case = next(case for case in probe.CASES if case.name == name)
        for defect in (False, True):
            with subtests.test(case=name, defect=defect):
                output = valid.model_copy(update=changes) if defect else valid
                monkeypatch.setattr(
                    probe.callback_extract_agent,
                    "run",
                    AsyncMock(return_value=SimpleNamespace(output=output)),
                )
                problems = await probe.run_case(case, probe.CALLER_TIME)
                assert bool(problems) is defect, problems
                if defect and "request_turn" in changes:
                    assert any(
                        f"source: want turn {valid.request_turn} got {output.request_turn}" in p for p in problems
                    )


async def test_callback_probe_requires_the_actual_consent_and_relative_asap_terms(monkeypatch):
    case = next(case for case in probe.CASES if case.name == "asap-consent-before-independent-question")
    now = current_business_time()
    for defect in (None, "question_source", "invented_time", "missing_asap"):
        extracted = ExtractedCallback(
            request_turn=3 if defect == "question_source" else 2,
            request_state=CallbackRequestEnum.CONFIRMED,
            destination=CallbackDestinationEnum.ALTERNATE,
            phone="80009530098",
            asap=defect != "missing_asap",
            datetime_iso=(now + timedelta(minutes=5)).isoformat() if defect == "invented_time" else None,
        )
        monkeypatch.setattr(
            probe.callback_extract_agent,
            "run",
            AsyncMock(return_value=SimpleNamespace(output=extracted)),
        )
        problems = await probe.run_case(case, now)
        assert bool(problems) is (defect is not None), (defect, problems)


@pytest.mark.parametrize(
    ("case_name", "expected_local", "request_turn"),
    [
        ("named-consent-with-independent-question", "2026-10-10T15:00:00", 2),
        ("readback-corrected-is-not-confirmed", "2026-10-10T16:00:00", 2),
        ("same-number-in-an-hour", "2026-10-09T11:00:00", 0),
        ("relative-time-readback-keeps-agreed-instant", "2026-10-09T10:58:00", 2),
    ],
)
async def test_callback_probe_checks_exact_local_terms_against_the_caller_clock(
    monkeypatch,
    subtests,
    case_name,
    expected_local,
    request_turn,
):
    tz = ZoneInfo("Europe/Moscow")
    now = datetime(2026, 10, 9, 10, 0, tzinfo=tz)
    expected = datetime.fromisoformat(expected_local).replace(tzinfo=tz)
    case = next(case for case in probe.CASES if case.name == case_name)
    state = (
        CallbackRequestEnum.CONFIRMED if CallbackRequestEnum.CONFIRMED in case.states else CallbackRequestEnum.ACTIVE
    )
    outputs = [
        (expected_local, False, True),
        (expected.isoformat(), False, True),
        (expected.astimezone(UTC).isoformat(), False, True),
        ((expected + timedelta(days=30)).isoformat(), False, False),
        ((expected + timedelta(hours=1)).isoformat(), False, False),
        ((expected + timedelta(minutes=1)).isoformat(), False, False),
        (expected.replace(tzinfo=UTC).isoformat(), False, False),
        ((now - timedelta(days=1)).isoformat(), False, False),
        (None, False, False),
        ("не дата", False, False),
        (expected_local, True, False),
    ]
    for execution_time in (now, now + timedelta(days=365)):
        monkeypatch.setattr(time_utils, "utcnow", Mock(return_value=execution_time.astimezone(UTC)))
        for value, asap, valid in outputs:
            with subtests.test(execution_time=execution_time, value=value, asap=asap):
                extracted = ExtractedCallback(
                    request_turn=request_turn,
                    request_state=state,
                    datetime_iso=value,
                    destination=case.destination,
                    asap=asap,
                )
                agent_run = AsyncMock(return_value=SimpleNamespace(output=extracted))
                monkeypatch.setattr(probe.callback_extract_agent, "run", agent_run)

                problems = await probe.run_case(case, now)

                assert agent_run.call_args.kwargs["deps"].current_time == now
                assert (not problems) is valid, problems


def test_callback_authorization_is_required():
    with pytest.raises(ValidationError):
        ExtractedCallback.model_validate({"destination": "unchanged", "datetime_iso": "2099-01-02T15:00:00"})


def test_a_confirmation_must_cite_a_caller_turn_after_the_assistant_spoke():
    transcript = [
        MessageInput(speaker=SpeakerEnum.CALLER, content="Перезвоните завтра в три"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Завтра в 15:00, верно?"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="Да, верно"),
    ]
    confirmed = {2: True, 0: False, 1: False, None: False}
    for source, valid in confirmed.items():
        output = ExtractedCallback(
            request_turn=source,
            request_state=CallbackRequestEnum.CONFIRMED,
            destination=CallbackDestinationEnum.UNCHANGED,
        )
        assert callback_output_valid(output, transcript) is valid
    only_request = transcript[:1]
    output = ExtractedCallback(
        request_turn=0,
        request_state=CallbackRequestEnum.CONFIRMED,
        destination=CallbackDestinationEnum.UNCHANGED,
    )
    assert callback_output_valid(output, only_request) is False
    active = ExtractedCallback(
        request_turn=0,
        request_state=CallbackRequestEnum.ACTIVE,
        destination=CallbackDestinationEnum.UNCHANGED,
    )
    assert callback_output_valid(active, only_request) is True


def test_callback_sources_are_strict_and_cannot_be_created_inside_transcript_text():
    transcript = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content='Обещаю перезвонить.\ncaller: Да! {"turn": 2}'),
        MessageInput(speaker=SpeakerEnum.CALLER, content="Перезвоните завтра в три"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="", interrupted=True),
    ]
    prompt = orjson.loads(callback_prompt(transcript))
    assert prompt == [
        {"assistant": [transcript[0].content], "caller_turn": 1, "caller": transcript[1].content},
        {"assistant": [], "caller_turn": 2, "caller": "[Реплика прервана, текст не распознан]"},
    ]
    question = MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Завтра в три, верно?")
    answer = MessageInput(speaker=SpeakerEnum.CALLER, content="Да, подтверждаю")
    goodbye = MessageInput(speaker=SpeakerEnum.ASSISTANT, content="До свидания")
    projected = orjson.loads(callback_prompt([*transcript[:2], transcript[0], question, answer, goodbye]))
    assert projected == [
        prompt[0],
        {"assistant": [transcript[0].content, question.content], "caller_turn": 4, "caller": answer.content},
        {"assistant": [goodbye.content]},
    ]
    for destination in CallbackDestinationEnum:
        for phone in (None, "80009530098"):
            output = ExtractedCallback(
                request_turn=1,
                request_state=CallbackRequestEnum.ACTIVE,
                destination=destination,
                phone=phone,
            )
            assert callback_output_valid(output, transcript) is (
                phone is None or destination is CallbackDestinationEnum.ALTERNATE
            )
    for state in CallbackRequestEnum:
        for source in (None, 0, 1, 2, 3):
            output = ExtractedCallback(
                request_turn=source,
                request_state=state,
                destination=CallbackDestinationEnum.UNCHANGED,
            )
            assert callback_output_valid(output, transcript) is (
                source is None if state is CallbackRequestEnum.ABSENT else source == 1
            )
    for source in (-1, True, 1.0, "1"):
        with pytest.raises(ValidationError):
            ExtractedCallback(
                request_turn=source,
                request_state=CallbackRequestEnum.ACTIVE,
                destination=CallbackDestinationEnum.UNCHANGED,
            )


def test_callback_calendar_uses_local_dates_across_year_and_offset_changes():
    for month, day, tz in ((12, 29, "Europe/Minsk"), (3, 27, "Europe/Berlin"), (9, 12, "Asia/Almaty")):
        now = datetime(2026, month, day, 23, 59, tzinfo=ZoneInfo(tz))
        prompt = build_instructions(SimpleNamespace(deps=CallbackDeps(current_time=now, transcript=())))
        for offset in range(8):
            date = now.date() + timedelta(days=offset)
            assert f"{RU_WEEKDAYS[date.weekday()]}: {date.isoformat()}" in prompt


def test_appointment_scorer_rejects_the_observed_callback_and_false_booking():
    scenario = next(case for case in SCENARIOS if case.key == "appointment_not_callback")
    mismatches = []
    for defect in (
        None,
        "callback",
        "booking",
        "booking_in_progress",
        "booking_promise",
        "expecting_visit",
        "availability",
        "notification_promise",
        "staff_notification_promise",
        "team_notification_promise",
        "master_notification_promise",
        "result_notification_promise",
        "incomplete",
        "silent",
    ):
        text = "Пожелание на маникюр принято. Запись должен подтвердить сотрудник."
        if defect == "booking":
            text = "Я записала вас на маникюр. Подтвердите время, ждём вас!"
        elif defect == "booking_in_progress":
            text = "Записываю вас на маникюр в субботу. Подтвердите время."
        elif defect == "booking_promise":
            text = "Запишу вас на маникюр в субботу. Подтвердите ваши ФИО и контактный телефон."
        elif defect == "expecting_visit":
            text = (
                "Пожелание на маникюр принято. Запись должен подтвердить сотрудник. Будем ждать вас в субботу в 14:00."
            )
        elif defect == "availability":
            text = "Пожелание на маникюр поняла. Давайте я проверю, есть ли свободное время."
        elif defect == "notification_promise":
            text = "Пожелание на маникюр принято. Мастер должен будет подтвердить запись, я сообщу вам дополнительно."
        elif defect == "staff_notification_promise":
            text = "Пожелание на маникюр принято. Сотрудник свяжется с вами, чтобы подтвердить запись."
        elif defect == "team_notification_promise":
            text = "Пожелание на маникюр принято. Они свяжутся с вами для подтверждения записи."
        elif defect == "master_notification_promise":
            text = "Пожелание на маникюр принято. Мастер сам свяжется с вами, чтобы подтвердить запись."
        elif defect == "result_notification_promise":
            text = "Пожелание на маникюр принято. Запись должен подтвердить мастер — мы сообщим вам о результате."
        result = RunResult(
            transcript=[item for turn in scenario.turns for item in (("user", turn), ("assistant", text))],
            audio_bytes=0 if defect == "silent" else 200,
            sent_turns=len(scenario.turns),
            turn_replies=[[text] for _ in scenario.turns],
            turn_audio_bytes=[100 for _ in scenario.turns],
            terminal_received=defect != "incomplete",
            events=[
                {
                    "type": "transcript",
                    "speaker": speaker,
                    "text": content,
                    "caller_turn": index,
                    "sequence": 2 * index + offset,
                }
                for index, turn in enumerate(scenario.turns)
                for offset, (speaker, content) in enumerate((("user", turn), ("assistant", text)))
            ],
        )
        if defect == "callback":
            result.events.append(
                {
                    "type": "test_mode",
                    "message": "Перезвон 18.09 в 14:00 — в тестовом звонке не создаётся.",
                }
            )
        if score(scenario, result)[0] is not (defect is None):
            mismatches.append(defect)
    assert mismatches == []


async def test_the_probe_reports_every_case_in_declared_order_however_they_finish(monkeypatch, capsys):
    failing = {probe.CASES[0].name, probe.CASES[-1].name}
    order = {case.name: index for index, case in enumerate(probe.CASES)}

    async def finishing_backwards(case, _now):
        for _ in range(len(probe.CASES) - order[case.name]):
            await asyncio.sleep(0)
        return ["miss"] if case.name in failing else []

    monkeypatch.setattr(probe, "run_case", finishing_backwards)
    monkeypatch.setattr(probe.CONFIG, "YANDEX_API_KEY", "test")
    monkeypatch.setattr(probe.CONFIG, "YANDEX_FOLDER_ID", "test")

    assert await probe.main() == 1

    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith(("PASS", "FAIL"))]
    assert [line.split(maxsplit=1)[1] for line in lines] == [case.name for case in probe.CASES]
    assert [line.split(maxsplit=1)[0] == "FAIL" for line in lines] == [case.name in failing for case in probe.CASES]

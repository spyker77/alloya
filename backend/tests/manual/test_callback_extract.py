from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from tests.manual import probe_callback_extract as probe
from tests.manual._conversation_runner import RunResult, score
from tests.manual._reception_scenarios import PRAGMATICS as SCENARIOS

from src.ai.agents.callback_extract_agent import CallbackDeps, ExtractedCallback, build_instructions
from src.ai.prompt_assembler import RU_WEEKDAYS
from src.enums.telephony import CallbackDestinationEnum
from src.utils.time_utils import current_business_time


async def test_callback_probe_rejects_false_authorization_and_preserves_positive_controls(monkeypatch):
    now = current_business_time()
    for case in probe.CASES:
        for requested in (False, True):
            output = ExtractedCallback(
                requested=requested,
                datetime_iso=(now + timedelta(days=1)).isoformat(),
                destination=CallbackDestinationEnum.UNCHANGED,
            )
            monkeypatch.setattr(
                probe.callback_extract_agent, "run", AsyncMock(return_value=SimpleNamespace(output=output))
            )
            problems = await probe.run_case(case, now)
            request_errors = [problem for problem in problems if problem.startswith("requested:")]
            assert bool(request_errors) is (requested != (case.when != "none"))
            if not requested and case.when == "none":
                assert problems == []


def test_callback_authorization_is_required():
    with pytest.raises(ValidationError):
        ExtractedCallback.model_validate({"destination": "unchanged", "datetime_iso": "2099-01-02T15:00:00"})


def test_callback_calendar_uses_local_dates_across_year_and_offset_changes():
    for month, day, tz in ((12, 29, "Europe/Minsk"), (3, 27, "Europe/Berlin"), (9, 12, "Asia/Almaty")):
        now = datetime(2026, month, day, 23, 59, tzinfo=ZoneInfo(tz))
        prompt = build_instructions(SimpleNamespace(deps=CallbackDeps(current_time=now)))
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

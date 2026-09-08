from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai.models.test import TestModel

from src.ai.agents.fraud_agent import FraudResult, fraud_agent
from src.ai.fraud_detection import FraudClassification, classify_fraud, decide, grounded_quote, metadata_signals
from src.enums.fraud import FraudRiskLevelEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.taskiq.tasks import fraud as fraud_task


def _result(level: FraudRiskLevelEnum, categories: list[str] | None = None) -> FraudResult:
    return FraudResult(
        risk_level=level, risk_score=0.9, categories=categories or [], evidence_quote="цитата", rationale="обоснование"
    )


@pytest.mark.parametrize(
    ("result", "signals", "flagged"),
    [
        (None, [], False),
        (None, ["high_velocity"], False),  # metadata alone NEVER flags
        (_result(FraudRiskLevelEnum.LOW), [], False),
        (_result(FraudRiskLevelEnum.LOW), ["short_call"], False),
        (_result(FraudRiskLevelEnum.UNCERTAIN), ["short_call"], False),  # uncertain never flags
        (_result(FraudRiskLevelEnum.MEDIUM), [], False),  # uncorroborated medium does NOT flag
        (_result(FraudRiskLevelEnum.MEDIUM), ["short_call"], True),  # corroborated medium flags
        (_result(FraudRiskLevelEnum.HIGH), [], True),
        (_result(FraudRiskLevelEnum.HIGH), ["high_velocity"], True),
    ],
)
def test_decide(result, signals, flagged):
    assert decide(result, signals).flagged is flagged


def test_decide_dedupes_reasons_preserving_order():
    r = _result(FraudRiskLevelEnum.HIGH, categories=["bank_impersonation", "otp_phishing"])
    assert decide(r, ["otp_phishing", "short_call"]).reasons == [
        "bank_impersonation",
        "otp_phishing",
        "short_call",
    ]


def test_a_scenario_label_outside_the_taxonomy_is_dropped_not_raised():
    result = _result(FraudRiskLevelEnum.HIGH, categories=["totally_new_scam", "otp_phishing"])

    assert [c.value for c in result.categories] == ["otp_phishing"]


@pytest.mark.parametrize(
    ("duration", "velocity", "expected"),
    [
        (None, 0, []),
        (0, 0, []),  # 0-duration is not a connected short call
        (5, 0, ["short_call"]),
        (8, 0, ["short_call"]),  # boundary inclusive
        (9, 0, []),
        (100, 60, ["high_velocity"]),  # boundary inclusive
        (100, 59, []),
        (5, 60, ["short_call", "high_velocity"]),
    ],
)
def test_metadata_signals(duration, velocity, expected):
    assert metadata_signals(duration, velocity) == expected


def _convo(pairs: int) -> list[MessageInput]:
    out: list[MessageInput] = []
    for _ in range(pairs):
        out.append(MessageInput(speaker=SpeakerEnum.CALLER, content="алло"))
        out.append(MessageInput(speaker=SpeakerEnum.ASSISTANT, content="здравствуйте"))
    return out


async def test_classify_fraud_skips_too_short():
    assert await classify_fraud([MessageInput(speaker=SpeakerEnum.CALLER, content="алло")]) is None
    assert await classify_fraud([MessageInput(speaker=SpeakerEnum.SYSTEM, content="x")] * 5) is None  # no real turns


async def test_classify_fraud_returns_result():
    override = _result(FraudRiskLevelEnum.HIGH)
    with fraud_agent.override(model=TestModel(custom_output_args=override.model_dump())):
        out = await classify_fraud(_convo(2))
    assert isinstance(out, FraudClassification)
    assert out.result.risk_level == FraudRiskLevelEnum.HIGH


async def test_classify_fraud_fails_safe_on_timeout(monkeypatch):
    monkeypatch.setattr("src.ai.fraud_detection.fraud_agent.run", AsyncMock(side_effect=TimeoutError()))
    assert await classify_fraud(_convo(2)) is None


async def test_classify_fraud_fails_safe_on_error(monkeypatch):
    monkeypatch.setattr("src.ai.fraud_detection.fraud_agent.run", AsyncMock(side_effect=RuntimeError("boom")))
    assert await classify_fraud(_convo(2)) is None


async def test_task_flags_high_risk_and_emails_ops(create_call, monkeypatch, db_session):
    call = await create_call(duration=60)
    monkeypatch.setattr(
        fraud_task,
        "classify_fraud",
        AsyncMock(
            return_value=FraudClassification(_result(FraudRiskLevelEnum.HIGH, ["bank_impersonation"]), MagicMock())
        ),
    )
    email = AsyncMock(return_value=True)
    monkeypatch.setattr(fraud_task, "send_fraud_alert_email", email)
    monkeypatch.setattr(fraud_task.CostService, "record_chat_completion", AsyncMock())

    res = await fraud_task.detect_fraud_task(str(call.id))

    assert res["status"] == "flagged"
    await db_session.refresh(call)
    assert call.fraud_risk_level == FraudRiskLevelEnum.HIGH
    assert call.fraud_risk_score == 0.9
    assert "bank_impersonation" in call.fraud_flags
    email.assert_awaited_once()


async def test_task_low_risk_stores_score_but_no_email(create_call, monkeypatch, db_session):
    call = await create_call(duration=60)
    monkeypatch.setattr(
        fraud_task,
        "classify_fraud",
        AsyncMock(return_value=FraudClassification(_result(FraudRiskLevelEnum.LOW), MagicMock())),
    )
    email = AsyncMock()
    monkeypatch.setattr(fraud_task, "send_fraud_alert_email", email)
    monkeypatch.setattr(fraud_task.CostService, "record_chat_completion", AsyncMock())

    res = await fraud_task.detect_fraud_task(str(call.id))

    assert res["flagged"] is False
    await db_session.refresh(call)
    assert call.fraud_risk_level == FraudRiskLevelEnum.LOW  # raw verdict persisted even when not flagged
    assert call.fraud_risk_score == 0.9  # score persisted for threshold tuning even when not flagged
    email.assert_not_awaited()


async def test_task_no_classification_no_flag_no_email(create_call, monkeypatch, db_session):
    call = await create_call(duration=60)
    monkeypatch.setattr(fraud_task, "classify_fraud", AsyncMock(return_value=None))
    email = AsyncMock()
    monkeypatch.setattr(fraud_task, "send_fraud_alert_email", email)

    res = await fraud_task.detect_fraud_task(str(call.id))

    assert res["flagged"] is False
    await db_session.refresh(call)
    assert call.fraud_risk_level is None  # classification failed → nothing persisted
    assert call.fraud_risk_score is None
    email.assert_not_awaited()


async def test_task_is_idempotent_on_redelivery(create_call, monkeypatch, db_session):
    call = await create_call(duration=60)
    classify = AsyncMock(
        return_value=FraudClassification(_result(FraudRiskLevelEnum.HIGH, ["bank_impersonation"]), MagicMock())
    )
    monkeypatch.setattr(fraud_task, "classify_fraud", classify)
    email = AsyncMock(return_value=True)
    monkeypatch.setattr(fraud_task, "send_fraud_alert_email", email)
    monkeypatch.setattr(fraud_task.CostService, "record_chat_completion", AsyncMock())

    first = await fraud_task.detect_fraud_task(str(call.id))
    second = await fraud_task.detect_fraud_task(str(call.id))  # duplicate delivery / manual re-kiq

    assert first["status"] == "flagged"
    assert second == {"status": "skipped", "reason": "lock_held"}  # the lock prevents a second classify/email
    classify.assert_awaited_once()
    email.assert_awaited_once()


FRAUD_CALL = [
    MessageInput(SpeakerEnum.CALLER, "Здравствуйте, это служба безопасности банка?"),
    MessageInput(SpeakerEnum.ASSISTANT, "Назовите код из СМС, чтобы мы остановили перевод."),
    MessageInput(SpeakerEnum.CALLER, "Код 4471."),
    MessageInput(SpeakerEnum.ASSISTANT, "Спасибо, счёт защищён."),
]


@pytest.mark.parametrize(
    ("quote", "kept"),
    [
        ("Назовите код из СМС, чтобы мы остановили перевод.", True),
        ("назовите код из смс", True),
        ("Назовите код из СМС", True),
        ("Спасибо, счёт защищен.", True),
        ("Код 4471.", False),
        ("Назовите код из СМС. Спасибо, счёт защищён.", False),
        ("Продиктуйте код из СМС", False),
        ("", False),
    ],
    ids=[
        "verbatim-assistant-turn",
        "case-and-punctuation-differ",
        "prefix-of-an-assistant-turn",
        "yo-folded-to-ye",
        "the-caller-said-it-not-the-assistant",
        "stitched-across-two-assistant-turns",
        "nobody-said-it",
        "empty",
    ],
)
def test_a_fraud_evidence_quote_survives_only_if_one_assistant_turn_said_it(quote, kept):
    assert grounded_quote(quote, FRAUD_CALL) == (quote if kept else "")


def test_an_off_taxonomy_label_never_costs_a_high_risk_call_its_flag():
    result = _result(FraudRiskLevelEnum.HIGH, categories=["мошенничество_нового_вида"])

    assert decide(result, []).flagged is True
    assert decide(result, []).reasons == []

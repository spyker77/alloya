import pytest
from pydantic import ValidationError

from src.config import Config


def _config(**kwargs) -> Config:
    return Config(_env_file=None, **kwargs)


def test_mailboxes_derived_from_email_domain():
    cfg = _config(EMAIL_DOMAIN="alloya.by")
    assert cfg.EMAIL_HELLO == "hello@alloya.by"
    assert cfg.EMAIL_SUPPORT == "support@alloya.by"
    assert cfg.EMAIL_DEMO == "demo@alloya.by"
    assert cfg.EMAIL_BILLING == "billing@alloya.by"
    assert cfg.EMAIL_PRIVACY == "privacy@alloya.by"


def test_privacy_terms_urls_derived_from_base_url():
    cfg = _config(PUBLIC_BASE_URL="https://alloya.by")
    assert cfg.PRIVACY_URL == "https://alloya.by/privacy"
    assert cfg.TERMS_URL == "https://alloya.by/terms"
    assert cfg.BRAND_MARK_URL == "https://alloya.by/apple-touch-icon.png"


def test_url_derivation_strips_trailing_slash():
    cfg = _config(PUBLIC_BASE_URL="https://alloya.kz/")
    assert cfg.PRIVACY_URL == "https://alloya.kz/privacy"
    assert cfg.TERMS_URL == "https://alloya.kz/terms"
    assert cfg.BRAND_MARK_URL == "https://alloya.kz/apple-touch-icon.png"


def test_defaults_are_ru_shaped():
    cfg = _config()
    assert cfg.PUBLIC_LEGAL_ENTITY_NAME == "аллоя"
    assert cfg.PUBLIC_LEGAL_ENTITY_NAME_LATIN == "Alloya"
    assert cfg.EMAIL_DOMAIN == "alloya.ru"
    assert cfg.EMAIL_HELLO == "hello@alloya.ru"


def test_retired_voice_settings_cannot_override_the_application_mode():
    cfg = _config(
        VOICE_ENGINE="realtime",
        REALTIME_MODEL="gpt-realtime-2.1",
        VOICE_ANSWER_MODEL="gpt-6-sol",
        MANUAL_REPLY_DELAY_MS=900,
        YANDEX_REALTIME_BASE_URL="ws://127.0.0.1:9101",
    )
    assert {
        "VOICE_ENGINE",
        "REALTIME_MODEL",
        "VOICE_ANSWER_MODEL",
        "MANUAL_REPLY_DELAY_MS",
        "YANDEX_REALTIME_BASE_URL",
    }.isdisjoint(cfg.model_dump())


def test_eou_rung_thresholds_must_be_probabilities():
    with pytest.raises(ValidationError):
        _config(EOU_RUNG_THRESHOLDS=())

    with pytest.raises(ValidationError):
        _config(EOU_RUNG_THRESHOLDS=(0.5, 1.5))

    with pytest.raises(ValidationError):
        _config(EOU_RUNG_THRESHOLDS=(0.81, 0.9, 0.95, 0.99))

    with pytest.raises(ValidationError):
        _config(EOU_RUNG_THRESHOLDS=(0.995, 0.96))

    assert _config().EOU_RUNG_THRESHOLDS == (0.97, 0.96, 0.77)
    assert _config(EOU_RUNG_THRESHOLDS=(0.81,)).EOU_RUNG_THRESHOLDS == (0.81,)
    assert _config(EOU_RUNG_THRESHOLDS=(0.81, 0.9)).EOU_RUNG_THRESHOLDS == (0.81, 0.9)
    assert _config(EOU_RUNG_THRESHOLDS=(0.81, 0.81, 0.81)).EOU_RUNG_THRESHOLDS == (0.81, 0.81, 0.81)


def test_the_silence_timeout_defaults_to_thirty_seconds_and_keeps_the_check_in_reachable():
    assert _config().SILENCE_TIMEOUT_SECONDS == 30
    assert _config(SILENCE_TIMEOUT_SECONDS=20).SILENCE_TIMEOUT_SECONDS == 20
    with pytest.raises(ValidationError):
        _config(SILENCE_TIMEOUT_SECONDS=17)

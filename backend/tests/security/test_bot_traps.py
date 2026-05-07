import time

from src.security.bot_traps import BotTrapFields, looks_like_bot


def test_clean_payload_passes():
    payload = BotTrapFields(fax_number=None, rendered_at_ms=int(time.time() * 1000) - 5_000)
    assert looks_like_bot(payload) is None


def test_honeypot_filled_returns_honeypot_reason():
    payload = BotTrapFields(fax_number="i-am-a-bot")
    assert looks_like_bot(payload) == "honeypot"


def test_honeypot_takes_precedence_over_timing():
    payload = BotTrapFields(fax_number="trip", rendered_at_ms=int(time.time() * 1000) - 10_000)
    assert looks_like_bot(payload) == "honeypot"


def test_submission_under_2s_returns_timing_reason():
    payload = BotTrapFields(rendered_at_ms=int(time.time() * 1000) - 500)
    assert looks_like_bot(payload) == "timing"


def test_submission_at_2s_boundary_passes():
    payload = BotTrapFields(rendered_at_ms=int(time.time() * 1000) - 2_500)
    assert looks_like_bot(payload) is None


def test_negative_elapsed_passes():
    payload = BotTrapFields(rendered_at_ms=int(time.time() * 1000) + 5_000)
    assert looks_like_bot(payload) is None


def test_missing_rendered_at_ms_alone_passes():
    payload = BotTrapFields(fax_number=None, rendered_at_ms=None)
    assert looks_like_bot(payload) is None


def test_empty_string_honeypot_does_not_trigger():
    payload = BotTrapFields(fax_number="")
    assert looks_like_bot(payload) is None

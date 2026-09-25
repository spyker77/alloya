from src.config import CONFIG
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider


def test_the_yandex_realtime_session_asks_yandex_not_to_log_the_call():
    _, headers = YandexRealtimeProvider().connection_params(CONFIG.REALTIME_MODEL)

    assert headers["x-data-logging-enabled"] == "false"

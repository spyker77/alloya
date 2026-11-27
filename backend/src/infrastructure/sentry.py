import logging

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration, ignore_logger_for_events
from sentry_sdk.integrations.pydantic_ai import PydanticAIIntegration

from src.config import CONFIG
from src.enums.common import EnvironmentEnum
from src.logging_config import TELEMETRY_LOGGER


def init_sentry() -> None:
    if CONFIG.ENVIRONMENT == EnvironmentEnum.TEST:
        return

    ignore_logger_for_events(f"{TELEMETRY_LOGGER}.*")
    sentry_sdk.init(
        dsn=CONFIG.SENTRY_DSN,
        environment=CONFIG.ENVIRONMENT.value,
        release=CONFIG.APP_VERSION,
        data_collection={
            "user_info": False,
            "http_bodies": [],
            "http_headers": {"request": {"mode": "off"}},
            "cookies": {"mode": "off"},
            "url_query_params": {"mode": "off"},
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": False, "outputs": False},
            "graphql": {"document": False, "variables": False},
            "database_query_data": False,
            "queues": False,
            "stack_frame_variables": False,
        },
        integrations=[LoggingIntegration(level=None, event_level=logging.ERROR)],
        disabled_integrations=[PydanticAIIntegration],
        traces_sample_rate=0.0,
        attach_stacktrace=True,
    )

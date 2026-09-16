import sentry_sdk
from sentry_sdk.integrations.logging import ignore_logger

from src.config import CONFIG
from src.enums.common import EnvironmentEnum
from src.logging_config import TELEMETRY_LOGGER


def init_sentry() -> None:
    ignore_logger(f"{TELEMETRY_LOGGER}.*")
    if CONFIG.ENVIRONMENT == EnvironmentEnum.TEST:
        return

    sentry_sdk.init(
        dsn=CONFIG.SENTRY_DSN,
        environment=CONFIG.ENVIRONMENT.value,
        release=CONFIG.APP_VERSION,
        send_default_pii=False,
        include_local_variables=False,
        traces_sample_rate=0.0,
        profiles_sample_rate=0.0,
        attach_stacktrace=True,
    )

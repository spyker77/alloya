import sentry_sdk

from src.config import CONFIG
from src.enums.common import EnvironmentEnum


def init_sentry() -> None:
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

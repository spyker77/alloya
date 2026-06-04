import sentry_sdk
from taskiq import TaskiqMessage, TaskiqMiddleware, TaskiqResult


class SentryMiddleware(TaskiqMiddleware):
    # taskiq has no Sentry auto-integration; forward task failures. capture_exception is a no-op
    # when Sentry is uninitialized (no DSN / test env), so this is always safe to register.
    def on_error(self, message: TaskiqMessage, result: TaskiqResult[object], exception: BaseException) -> None:
        sentry_sdk.capture_exception(exception)

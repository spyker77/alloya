import sentry_sdk
from taskiq import TaskiqMessage, TaskiqMiddleware, TaskiqResult


class SentryMiddleware(TaskiqMiddleware):
    def on_error(self, message: TaskiqMessage, result: TaskiqResult[object], exception: BaseException) -> None:
        sentry_sdk.capture_exception(exception)

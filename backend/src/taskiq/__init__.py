import taskiq_fastapi
from taskiq.middlewares.simple_retry_middleware import SimpleRetryMiddleware
from taskiq_redis import ListQueueBroker, RedisAsyncResultBackend

from src.config import CONFIG
from src.taskiq.middleware import SentryMiddleware

TASK_RESULT_TTL_SECONDS = 3600

result_backend = RedisAsyncResultBackend(redis_url=CONFIG.REDIS_URL, result_ex_time=TASK_RESULT_TTL_SECONDS)
broker = ListQueueBroker(
    url=CONFIG.REDIS_URL,
    socket_timeout=None,
    socket_connect_timeout=5,
).with_result_backend(result_backend)
broker.add_middlewares(SimpleRetryMiddleware(default_retry_count=3), SentryMiddleware())

taskiq_fastapi.init(broker, "src.main:app")

# Import all task modules so @broker.task-decorated functions are registered
# whenever the broker is loaded (by the worker, scheduler, or FastAPI app).
from src.taskiq.tasks import billing as _billing  # noqa: F401
from src.taskiq.tasks import call as _call  # noqa: F401
from src.taskiq.tasks import campaign as _campaign  # noqa: F401
from src.taskiq.tasks import email as _email  # noqa: F401
from src.taskiq.tasks import fraud as _fraud  # noqa: F401
from src.taskiq.tasks import knowledge as _knowledge  # noqa: F401
from src.taskiq.tasks import maintenance as _maintenance  # noqa: F401
from src.taskiq.tasks import notification as _notification  # noqa: F401
from src.taskiq.tasks import reflection as _reflection  # noqa: F401
from src.taskiq.tasks import webhook as _webhook  # noqa: F401

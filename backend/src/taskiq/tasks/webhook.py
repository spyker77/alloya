import logging
from typing import Any

from src.infrastructure.db import db_context
from src.services.webhook import (
    deliver_due_webhooks,
    delivery_transport,
    fan_out_deliveries,
    materialize_events,
)
from src.taskiq import broker
from src.taskiq.task_guard import report_failures

logger = logging.getLogger(__name__)


@broker.task(schedule=[{"cron": "* * * * *"}])
@report_failures
async def dispatch_webhooks_task() -> dict[str, Any]:
    async with db_context() as db:
        events = await materialize_events(db)
        deliveries = await fan_out_deliveries(db)
        stats = await deliver_due_webhooks(db, delivery_transport())
    return {"status": "ok", "events": events, "deliveries": deliveries, **stats}

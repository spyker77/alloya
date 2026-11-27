import asyncio
import logging
import subprocess
import sys
from functools import partial
from unittest.mock import patch
from uuid import uuid4

import orjson
import pytest
import sentry_sdk
from pydantic_ai import Agent
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from sentry_sdk.transport import Transport

from src.config import CONFIG
from src.enums.common import EnvironmentEnum
from src.infrastructure.sentry import init_sentry


def _check_error_delivery():
    events = []
    rejected_argument = uuid4().hex

    class MemoryTransport(Transport):
        def capture_envelope(self, envelope):
            events.extend(item.get_event() for item in envelope.items if item.type == "event")

    with (
        patch.object(CONFIG, "ENVIRONMENT", EnvironmentEnum.DEV),
        patch.object(CONFIG, "SENTRY_DSN", "https://public@sentry.invalid/1"),
        patch.object(sentry_sdk, "init", partial(sentry_sdk.init, transport=MemoryTransport)),
    ):
        init_sentry()

    def invalid_quantity(messages, info):
        return ModelResponse(parts=[ToolCallPart("quote", {"quantity": rejected_argument})])

    agent = Agent(FunctionModel(invalid_quantity), retries=0)

    @agent.tool_plain
    def quote(quantity: int) -> int:
        return quantity

    with pytest.raises(UnexpectedModelBehavior):
        asyncio.run(agent.run("Посчитайте стоимость"))

    logging.getLogger("src.services.dial").warning("application-breadcrumb")
    logging.getLogger("opentelemetry.exporter.otlp").error("discard-exporter-error")
    logging.getLogger("src.handlers.call").error("application-error")
    sentry_sdk.flush()

    assert [event["logger"] for event in events] == ["src.handlers.call"]
    payload = orjson.dumps(events)
    assert b"application-error" in payload
    assert rejected_argument.encode() not in payload
    categories = [crumb["category"] for crumb in events[0]["breadcrumbs"]["values"]]
    assert "src.services.dial" in categories
    assert "opentelemetry.exporter.otlp" not in categories


def test_telemetry_plumbing_never_becomes_a_sentry_event():
    subprocess.run([sys.executable, "-m", __name__], check=True, timeout=30)


if __name__ == "__main__":
    _check_error_delivery()

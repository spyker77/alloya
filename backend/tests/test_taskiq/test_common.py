import ast
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

import src.taskiq.tasks
from src.enums.telephony import CallStatusEnum
from src.taskiq.tasks.call import process_call_task
from src.taskiq.tasks.campaign import (
    check_campaign_completion_task,
    process_campaign_calls_task,
    process_campaign_pending_calls_task,
    process_recurring_campaigns_task,
    process_scheduled_calls_task,
)
from src.taskiq.tasks.email import send_daily_digest_task, send_transcript_email_task
from src.taskiq.tasks.knowledge import process_knowledge_document_task, sync_knowledge_assistant_task
from src.taskiq.tasks.reflection import reflect_on_call_task


@pytest.mark.parametrize(
    "task_fn, args, expected_status, expected_match_key, expected_match_value",
    [
        (process_call_task, lambda: (str(uuid4()),), CallStatusEnum.ERROR, "message", "не найден"),
        (process_knowledge_document_task, lambda: (str(uuid4()), str(uuid4())), "error", "message", "не найден"),
        (send_transcript_email_task, lambda: (str(uuid4()), ["user@example.com"]), "error", "message", "не найден"),
        (send_daily_digest_task, lambda: (str(uuid4()), ["user@example.com"]), "error", "message", "не найден"),
        (process_campaign_calls_task, lambda: (str(uuid4()),), "error", "message", "не найден"),
        (reflect_on_call_task, lambda: (str(uuid4()),), "skipped", "reason", "call_not_found"),
    ],
    ids=[
        "process_call",
        "knowledge_doc",
        "transcript_email",
        "daily_digest",
        "campaign_calls",
        "reflect_on_call",
    ],
)
async def test_task_not_found(task_fn, args, expected_status, expected_match_key, expected_match_value):
    result = await task_fn(*args())

    assert result["status"] == expected_status
    assert expected_match_value in result[expected_match_key]


@pytest.mark.parametrize(
    "task_fn,task_args,db_module",
    [
        pytest.param(
            sync_knowledge_assistant_task,
            lambda: (str(uuid4()), "manual"),
            "src.taskiq.tasks.knowledge",
            id="sync_knowledge",
        ),
        pytest.param(process_campaign_pending_calls_task, lambda: (), "src.taskiq.tasks.campaign", id="pending_calls"),
        pytest.param(
            process_recurring_campaigns_task, lambda: (), "src.taskiq.tasks.campaign", id="recurring_campaigns"
        ),
        pytest.param(process_scheduled_calls_task, lambda: (), "src.taskiq.tasks.campaign", id="scheduled_calls"),
        pytest.param(
            process_campaign_calls_task, lambda: (str(uuid4()),), "src.taskiq.tasks.campaign", id="campaign_calls"
        ),
        pytest.param(check_campaign_completion_task, lambda: (), "src.taskiq.tasks.campaign", id="campaign_completion"),
    ],
)
async def test_task_outer_db_exception(db_session, task_fn, task_args, db_module):
    @asynccontextmanager
    async def _failing_ctx():
        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(side_effect=Exception("DB failure"))
        yield mock_db

    with patch(f"{db_module}.db_context", side_effect=lambda: _failing_ctx()):
        result = await task_fn(*task_args())

    assert result["status"] == "error"
    assert "DB failure" in result["message"]


def hand_rolled_failure_reports() -> list[str]:
    found = []
    for path in sorted((Path(src.taskiq.tasks.__file__).parent).glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if "broker.task" not in " ".join(ast.unparse(d) for d in node.decorator_list):
                continue
            for block in node.body:
                if not isinstance(block, ast.Try) or block.finalbody or block.orelse or len(block.handlers) != 1:
                    continue
                handler = block.handlers[0]
                if not (isinstance(handler.type, ast.Name) and handler.type.id == "Exception"):
                    continue
                if len(handler.body) != 2:
                    continue
                body = ast.unparse(handler).replace('"', "'")
                if body.count("logger.exception") == 1 and "return {'status': 'error', 'message': str(e)}" in body:
                    found.append(f"{path.name}:{node.lineno} {node.name}")
    return found


def test_a_task_reports_a_plain_failure_through_the_shared_decorator():
    assert hand_rolled_failure_reports() == []

import ast
import inspect
from pathlib import Path

import pytest

import src.taskiq
from src.taskiq.tasks import billing
from src.taskiq.tasks.billing import check_subscription_renewals_task, retry_past_due_subscriptions_task

BILLING_SOURCE = Path(inspect.getfile(billing))
BROKER_PACKAGE = Path(inspect.getfile(src.taskiq))

# Tasks that are enqueued by another task or a request, so they carry no cron of their own.
ON_DEMAND_TASKS = frozenset(
    {
        "process_subscription_renewal_task",
        "process_phone_renewal_task",
        "notify_low_balance_task",
    }
)


def broker_tasks() -> dict[str, list[dict]]:
    tree = ast.parse(BILLING_SOURCE.read_text(encoding="utf-8"))
    tasks: dict[str, list[dict]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            target = decorator.func
            if not (isinstance(target, ast.Attribute) and target.attr == "task"):
                continue
            schedule = next(
                (ast.literal_eval(kw.value) for kw in decorator.keywords if kw.arg == "schedule"),
                [],
            )
            tasks[node.name] = schedule
    return tasks


def test_the_task_scan_finds_the_billing_tasks():
    assert len(broker_tasks()) >= 10


def test_every_billing_task_is_scheduled_or_declared_on_demand():
    scanned = broker_tasks()
    unscheduled = {name for name, schedule in scanned.items() if not schedule}

    assert unscheduled == ON_DEMAND_TASKS


@pytest.mark.parametrize("name", sorted(set(broker_tasks()) - ON_DEMAND_TASKS))
def test_every_scheduled_billing_task_carries_a_cron(name):
    assert all(entry.get("cron") for entry in broker_tasks()[name])


def test_the_billing_tasks_module_is_imported_where_the_scheduler_reads_it():
    tree = ast.parse(BROKER_PACKAGE.read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "src.taskiq.tasks"
        for alias in node.names
    }

    assert "billing" in imported


def test_the_renewal_sweep_runs_before_the_past_due_retry():
    sweep = check_subscription_renewals_task.labels["schedule"][0]["cron"]
    retry = retry_past_due_subscriptions_task.labels["schedule"][0]["cron"]

    sweep_minute, sweep_hour = int(sweep.split()[0]), int(sweep.split()[1])
    retry_minute, retry_hour = int(retry.split()[0]), int(retry.split()[1])

    assert (sweep_hour, sweep_minute) < (retry_hour, retry_minute)

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.config import CONFIG
from src.handlers.drain_token import DRAIN_TOKEN_HEADER
from src.main import app
from src.services.health import HealthService


async def test_liveness_returns_ok(root_test_client):
    response = await root_test_client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": CONFIG.APP_VERSION}


async def test_health_all_deps_healthy(root_test_client, health_check_state):
    response = await root_test_client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["accepting_requests"] is True
    assert body["checks"] == {
        "database": {"ok": True, "gating": True},
        "redis": {"ok": True, "gating": True},
        "storage": {"ok": True, "gating": False},
    }


@pytest.mark.parametrize(
    ("failed_dep", "expected_status_code", "expected_body_status"),
    [
        ("database", 503, "unhealthy"),
        ("redis", 503, "unhealthy"),
        ("storage", 200, "degraded"),
    ],
)
async def test_health_dep_failure(
    root_test_client,
    health_check_state,
    failed_dep,
    expected_status_code,
    expected_body_status,
):
    health_check_state[failed_dep] = False

    response = await root_test_client.get("/health")

    assert response.status_code == expected_status_code
    body = response.json()
    assert body["status"] == expected_body_status
    assert body["accepting_requests"] is (expected_status_code == 200)
    assert body["checks"][failed_dep]["ok"] is False
    # No detail leak — failure messages stay in server logs, not the body.
    assert "error" not in body["checks"][failed_dep]


async def test_run_returns_true_on_success():
    factory = AsyncMock(return_value=None)
    assert await HealthService(db=MagicMock(), redis=MagicMock())._run(factory, "dep") is True
    factory.assert_awaited_once()


async def test_run_returns_false_on_timeout(monkeypatch):
    async def slow() -> None:
        await asyncio.sleep(10)

    # Tight cap so the test completes in <100ms instead of waiting the real 2s default.
    monkeypatch.setattr("src.services.health.CHECK_TIMEOUT_SECONDS", 0.05)
    assert await HealthService(db=MagicMock(), redis=MagicMock())._run(slow, "dep") is False


async def test_run_returns_false_on_exception():
    factory = AsyncMock(side_effect=RuntimeError("dep blew up"))
    assert await HealthService(db=MagicMock(), redis=MagicMock())._run(factory, "dep") is False
    factory.assert_awaited_once()


async def test_health_shutdown_short_circuits_dep_checks(root_test_client, health_check_state):
    shutdown_event = asyncio.Event()
    shutdown_event.set()
    original = getattr(app.state, "shutdown_event", None)
    app.state.shutdown_event = shutdown_event
    try:
        response = await root_test_client.get("/health")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "shutting_down"
        assert body["accepting_requests"] is False
        assert body["checks"] is None
    finally:
        if original is not None:
            app.state.shutdown_event = original
        else:
            del app.state.shutdown_event


async def test_drain_is_invisible_without_the_pod_drain_token(root_test_client, monkeypatch):
    manager = MagicMock(graceful_shutdown=AsyncMock())
    monkeypatch.setattr(app.state, "shutdown_manager", manager, raising=False)
    monkeypatch.setattr(app.state, "drain_token", "pod-token", raising=False)

    bare = await root_test_client.get("/health/drain")
    wrong = await root_test_client.get("/health/drain", headers={DRAIN_TOKEN_HEADER: "pod-tokenx"})

    assert (bare.status_code, wrong.status_code) == (404, 404)
    manager.graceful_shutdown.assert_not_awaited()


async def test_drain_with_the_pod_token_starts_the_graceful_shutdown(root_test_client, monkeypatch):
    manager = MagicMock(graceful_shutdown=AsyncMock())
    monkeypatch.setattr(app.state, "shutdown_manager", manager, raising=False)
    monkeypatch.setattr(app.state, "drain_token", "pod-token", raising=False)

    response = await root_test_client.get("/health/drain", headers={DRAIN_TOKEN_HEADER: "pod-token"})

    assert response.status_code == 200
    assert response.json() == {"status": "drained"}
    manager.graceful_shutdown.assert_awaited_once()


async def test_drain_stays_closed_when_no_token_was_issued(root_test_client, monkeypatch):
    monkeypatch.delattr(app.state, "drain_token", raising=False)

    response = await root_test_client.get("/health/drain", headers={DRAIN_TOKEN_HEADER: ""})

    assert response.status_code == 404

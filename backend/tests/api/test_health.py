import asyncio

import pytest

from src.main import app


async def test_liveness_returns_ok(root_test_client):
    response = await root_test_client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_health_all_deps_healthy(root_test_client, health_check_state):
    response = await root_test_client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["accepting_requests"] is True
    assert body["checks"] == {
        "database": {"ok": True, "gating": True},
        "redis": {"ok": True, "gating": True},
        "qdrant": {"ok": True, "gating": False},
        "storage": {"ok": True, "gating": False},
    }


@pytest.mark.parametrize(
    ("failed_dep", "expected_status_code", "expected_body_status"),
    [
        ("database", 503, "unhealthy"),
        ("redis", 503, "unhealthy"),
        ("qdrant", 200, "degraded"),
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

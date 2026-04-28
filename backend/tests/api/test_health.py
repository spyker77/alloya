import asyncio
from unittest.mock import AsyncMock

from httpx import ASGITransport, AsyncClient

from src.infrastructure.db import get_db
from src.main import app


async def test_health_check_success():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as test_client:
        response = await test_client.get("/health")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["database"]["ok"] is True
        assert data["database"]["error"] is None


async def test_health_check_database_failure():
    mock_session = AsyncMock()
    mock_session.execute.side_effect = Exception("Database connection failed")

    async def mock_get_db():
        yield mock_session

    app.dependency_overrides[get_db] = mock_get_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as test_client:
            response = await test_client.get("/health")

            assert response.status_code == 503
            data = response.json()
            assert data["status"] == "degraded"
            assert data["database"]["ok"] is False
            assert "Database connection failed" in data["database"]["error"]
    finally:
        app.dependency_overrides.clear()


async def test_health_check_shutdown_mode():
    # Simulate the shutdown event being set.
    shutdown_event = asyncio.Event()
    shutdown_event.set()
    original_state = getattr(app.state, "shutdown_event", None)
    app.state.shutdown_event = shutdown_event

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as test_client:
            response = await test_client.get("/health")

            assert response.status_code == 503
            data = response.json()
            assert data["status"] == "shutting_down"
            assert data["accepting_requests"] is False
            assert "shutting down" in data["message"].lower()
    finally:
        if original_state is not None:
            app.state.shutdown_event = original_state
        else:
            del app.state.shutdown_event

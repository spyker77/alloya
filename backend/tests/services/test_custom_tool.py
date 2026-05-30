from unittest.mock import AsyncMock, patch
from uuid import uuid4

import orjson
import pytest

from src.schemas.tool import ToolServer
from src.services.custom_tool import CustomToolService, get_custom_tool_service
from src.utils.ssrf import UnsafeUrlError


@pytest.mark.parametrize("url", ["https://example.com/api", "http://localhost:8080/api"])
async def test_tool_server_valid_url(url):
    server = ToolServer(url=url)
    assert server.url == url


async def test_tool_server_invalid_url_scheme():
    with pytest.raises(ValueError, match="URL must start with http"):
        ToolServer(url="ftp://example.com/api")


async def test_tool_server_default_values():
    server = ToolServer(url="https://example.com/api")
    assert server.timeout_seconds == 10.0
    assert server.headers == {}


async def test_compute_signature_is_deterministic():
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    payload = {"tool_name": "test", "arguments": {"key": "value"}}
    sig1 = custom_tool_service.compute_signature(payload)
    sig2 = custom_tool_service.compute_signature(payload)
    assert sig1 == sig2


async def test_compute_signature_format():
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    payload = {"test": "data"}
    signature = custom_tool_service.compute_signature(payload)
    assert signature.startswith("sha256=")
    assert len(signature) == 7 + 64


async def test_compute_signature_different_payloads():
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    sig1 = custom_tool_service.compute_signature({"a": 1})
    sig2 = custom_tool_service.compute_signature({"a": 2})
    assert sig1 != sig2


@pytest.mark.parametrize(
    "tool_dict,has_server",
    [
        (
            {
                "type": "function",
                "function": {"name": "get_weather", "description": "Get weather"},
                "server": {"url": "https://api.example.com/weather"},
            },
            True,
        ),
        (
            {"type": "function", "function": {"name": "get_weather", "description": "Get weather"}},
            False,
        ),
        (
            {"invalid": "data"},
            False,
        ),
    ],
    ids=["with_server", "without_server", "invalid"],
)
async def test_parse_tool_definition(tool_dict, has_server):
    tool = CustomToolService.parse_tool_definition(tool_dict)
    if has_server:
        assert tool is not None
        assert tool.function.name == "get_weather"
        assert tool.server.url == "https://api.example.com/weather"
    else:
        assert tool is None


@pytest.mark.parametrize(
    "search_name,expected_url",
    [
        ("tool_a", "https://a.example.com"),
        ("tool_b", "https://b.example.com"),
        ("tool_c", None),
    ],
    ids=["find_first", "find_second", "not_found"],
)
async def test_find_tool_config(search_name, expected_url):
    tools = [
        {
            "type": "function",
            "function": {"name": "tool_a", "description": "A"},
            "server": {"url": "https://a.example.com"},
        },
        {
            "type": "function",
            "function": {"name": "tool_b", "description": "B"},
            "server": {"url": "https://b.example.com"},
        },
    ]
    tool = CustomToolService.find_tool_config(search_name, tools)
    if expected_url:
        assert tool is not None
        assert tool.server.url == expected_url
    else:
        assert tool is None


async def test_find_tool_config_without_server():
    tools = [{"type": "function", "function": {"name": "tool_a", "description": "A"}}]
    tool = CustomToolService.find_tool_config("tool_a", tools)
    assert tool is None


async def test_execute_success(test_client, patch_httpx_for_testing):
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    await test_client.post("/testing/tools/get_weather/configure", json={"result": {"weather": "sunny", "temp": 25}})

    server = ToolServer(url="http://test/api/testing/tools/get_weather", timeout_seconds=5.0)

    result = await custom_tool_service.execute(
        tool_name="get_weather",
        tool_call_id="call-123",
        arguments={"city": "Berlin"},
        server=server,
        call_id=str(uuid4()),
    )

    assert result.success is True
    assert result.status_code == 200
    assert "sunny" in result.output

    log_response = await test_client.get("/testing/tools/requests")
    requests = log_response.json()
    assert len(requests) == 1
    assert requests[0]["tool_name"] == "get_weather"
    assert requests[0]["body"]["arguments"] == {"city": "Berlin"}


async def test_execute_with_error_response(test_client, patch_httpx_for_testing):
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    await test_client.post("/testing/tools/get_weather/configure", json={"error": "City not found"})

    server = ToolServer(url="http://test/api/testing/tools/get_weather", timeout_seconds=5.0)

    result = await custom_tool_service.execute(
        tool_name="get_weather",
        tool_call_id="call-456",
        arguments={"city": "Atlantis"},
        server=server,
        call_id=str(uuid4()),
    )

    assert result.success is False
    assert result.error == "City not found"


async def test_execute_default_echo_response(test_client, patch_httpx_for_testing):
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    server = ToolServer(url="http://test/api/testing/tools/echo_tool", timeout_seconds=5.0)

    result = await custom_tool_service.execute(
        tool_name="echo_tool",
        tool_call_id="call-echo",
        arguments={"message": "hello"},
        server=server,
        call_id=str(uuid4()),
    )

    assert result.success is True
    output = orjson.loads(result.output)
    assert output["status"] == "success"
    assert output["received_arguments"] == {"message": "hello"}


async def test_execute_slow_endpoint_completes(test_client, patch_httpx_for_testing):
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    server = ToolServer(url="http://test/api/testing/tools/slow_tool/slow?delay=0.1", timeout_seconds=5.0)

    result = await custom_tool_service.execute(
        tool_name="slow_tool",
        tool_call_id="call-slow",
        arguments={},
        server=server,
        call_id=str(uuid4()),
    )

    assert result.success is True
    assert result.latency_ms >= 100


async def test_execute_error_status_code(test_client, patch_httpx_for_testing):
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    server = ToolServer(url="http://test/api/testing/tools/error_tool/error?status_code=400", timeout_seconds=5.0)

    result = await custom_tool_service.execute(
        tool_name="error_tool",
        tool_call_id="call-error",
        arguments={},
        server=server,
        call_id=str(uuid4()),
    )

    assert result.success is False
    assert result.status_code == 400


async def test_execute_includes_signature_header(test_client, patch_httpx_for_testing):
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    server = ToolServer(url="http://test/api/testing/tools/sig_tool", timeout_seconds=5.0)

    await custom_tool_service.execute(
        tool_name="sig_tool",
        tool_call_id="call-sig",
        arguments={"test": "data"},
        server=server,
        call_id=str(uuid4()),
    )

    log_response = await test_client.get("/testing/tools/requests")
    requests = log_response.json()
    assert len(requests) == 1
    assert "x-tool-signature" in requests[0]["headers"]
    assert requests[0]["headers"]["x-tool-signature"].startswith("sha256=")


async def test_execute_payload_structure(test_client, patch_httpx_for_testing):
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    server = ToolServer(url="http://test/api/testing/tools/payload_tool", timeout_seconds=5.0)
    call_id = str(uuid4())

    await custom_tool_service.execute(
        tool_name="payload_tool",
        tool_call_id="tc-payload",
        arguments={"key": "value"},
        server=server,
        call_id=call_id,
    )

    log_response = await test_client.get("/testing/tools/requests")
    requests = log_response.json()
    payload = requests[0]["body"]

    assert payload["call_id"] == call_id
    assert payload["tool_call_id"] == "tc-payload"
    assert payload["tool_name"] == "payload_tool"
    assert payload["arguments"] == {"key": "value"}
    assert "timestamp" in payload


async def test_execute_with_custom_headers(test_client, patch_httpx_for_testing):
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    server = ToolServer(
        url="http://test/api/testing/tools/header_tool",
        timeout_seconds=5.0,
        headers={"X-Custom": "test-value", "Authorization": "Bearer token"},
    )

    await custom_tool_service.execute(
        tool_name="header_tool",
        tool_call_id="call-headers",
        arguments={},
        server=server,
        call_id=str(uuid4()),
    )

    log_response = await test_client.get("/testing/tools/requests")
    requests = log_response.json()
    headers = requests[0]["headers"]

    assert headers["x-custom"] == "test-value"
    assert headers["authorization"] == "Bearer token"


async def test_execute_server_error_5xx_triggers_retry(test_client, patch_httpx_for_testing):
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    server = ToolServer(url="http://test/api/testing/tools/error_tool/error?status_code=500", timeout_seconds=5.0)

    result = await custom_tool_service.execute(
        tool_name="error_tool",
        tool_call_id="call-500",
        arguments={},
        server=server,
        call_id=str(uuid4()),
    )

    # 5xx errors should fail (after retries).
    assert result.success is False
    assert result.status_code == 500


async def test_execute_non_json_response(test_client, patch_httpx_for_testing):
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    # Configure the tool to return plain text.
    await test_client.post("/testing/tools/text_tool/configure", json={"result": "Plain text response"})

    server = ToolServer(url="http://test/api/testing/tools/text_tool", timeout_seconds=5.0)

    result = await custom_tool_service.execute(
        tool_name="text_tool",
        tool_call_id="call-text",
        arguments={},
        server=server,
        call_id=str(uuid4()),
    )

    # Non-JSON responses should still succeed.
    assert result.success is True
    assert "text response" in result.output.lower()


async def test_execute_timeout():
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    # Use a short timeout to trigger timeout exception (minimum is 1 second).
    server = ToolServer(url="https://httpbin.org/delay/5", timeout_seconds=1.0)

    result = await custom_tool_service.execute(
        tool_name="slow_tool",
        tool_call_id="call-timeout",
        arguments={},
        server=server,
        call_id=str(uuid4()),
    )

    assert result.success is False
    assert result.error is not None


async def test_execute_connection_error():
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    # Use an invalid port that will cause connection error.
    server = ToolServer(url="http://127.0.0.1:1/invalid", timeout_seconds=2.0)

    result = await custom_tool_service.execute(
        tool_name="unreachable_tool",
        tool_call_id="call-error",
        arguments={},
        server=server,
        call_id=str(uuid4()),
    )

    assert result.success is False
    assert result.error is not None


async def test_get_():
    service = get_custom_tool_service()
    assert isinstance(service, CustomToolService)
    assert service.secret_key is not None


async def test_execute_retry_exhaustion():
    custom_tool_service = CustomToolService(secret_key="test-secret-key")
    server = ToolServer(url="http://example.com/tool", timeout_seconds=2.0)

    with (
        patch("src.services.custom_tool.assert_safe_url", lambda url: None),
        patch("httpx.AsyncClient") as mock_client_class,
    ):
        mock_response = AsyncMock()
        mock_response.status_code = 500

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = None
        mock_client_class.return_value = mock_client

        result = await custom_tool_service.execute(
            tool_name="failing_tool",
            tool_call_id="call-retry",
            arguments={},
            server=server,
            call_id=str(uuid4()),
        )

    # Should fail after max retries.
    assert result.success is False
    assert result.attempts >= 2  # at least initial + 1 retry


async def test_execute_blocks_unsafe_url():
    service = CustomToolService(secret_key="test-secret-key")
    server = ToolServer(url="https://internal.example.com/hook")
    with patch("src.services.custom_tool.assert_safe_url", side_effect=UnsafeUrlError("blocked")):
        result = await service.execute(
            tool_name="evil_tool",
            tool_call_id="call-ssrf",
            arguments={},
            server=server,
            call_id=str(uuid4()),
        )
    assert result.success is False
    assert result.attempts == 0
    assert "not allowed" in result.output.lower()

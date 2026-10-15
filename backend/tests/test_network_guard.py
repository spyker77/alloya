import asyncio

import grpc
import pytest

from src.ai.agents.specialty_agent import derive_specialty, specialty_agent
from src.ai.models import SPECIALTY_MODEL
from src.infrastructure.yandex import build_yandex_agent_model
from tests._network_guard import NetworkEgressRefused, grpc_target_hosts


async def test_a_provider_call_the_code_swallows_is_still_refused_and_reported(_block_network_egress):
    with specialty_agent.override(model=build_yandex_agent_model(SPECIALTY_MODEL)):
        specialty = await derive_specialty("Ты — администратор салона.")

    assert specialty is None
    assert list(dict.fromkeys(_block_network_egress)) == ["ai.api.cloud.yandex.net (DNS lookup)"]
    _block_network_egress.clear()


async def test_loopback_and_the_compose_services_stay_reachable(_block_network_egress):
    server = await asyncio.start_server(lambda reader, writer: writer.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        for host, service_port in (("127.0.0.1", port), ("localhost", port), ("valkey-test", 6379)):
            _, writer = await asyncio.open_connection(host, service_port)
            writer.close()
            await writer.wait_closed()
    finally:
        server.close()
        await server.wait_closed()

    assert _block_network_egress == []


async def test_a_grpc_channel_to_the_internet_is_refused_before_it_dials(_block_network_egress):
    local = grpc.aio.insecure_channel("127.0.0.1:1")
    await local.close()

    with pytest.raises(NetworkEgressRefused):
        grpc.aio.secure_channel("tts.api.cloud.yandex.net:443", grpc.ssl_channel_credentials())

    assert _block_network_egress == ["tts.api.cloud.yandex.net:443 (gRPC channel)"]
    _block_network_egress.clear()


def test_grpc_targets_name_the_hosts_they_dial():
    targets = (
        "tts.api.cloud.yandex.net:443",
        "dns:///stt.api.cloud.yandex.net:443",
        "dns:tts.api.cloud.yandex.net:443",
        "ipv4:127.0.0.1:50051,10.0.0.7:50051",
        "ipv6:[::1]:50051",
        "[::1]:50051",
        "unix:/tmp/speechkit.sock",
    )

    assert [grpc_target_hosts(target) for target in targets] == [
        ["tts.api.cloud.yandex.net"],
        ["stt.api.cloud.yandex.net"],
        ["tts.api.cloud.yandex.net"],
        ["127.0.0.1", "10.0.0.7"],
        ["::1"],
        ["::1"],
        [],
    ]

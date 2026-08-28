import socket

import httpx2
import pytest

from src.utils.ssrf import SafeResolvingTransport, UnsafeUrlError, assert_safe_url


def _addrinfo(ip: str):
    if ":" in ip:
        return [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443, 0, 0))]
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))]


def test_rejects_http():
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("http://example.com/mcp")


@pytest.mark.parametrize(
    "resolved_ip",
    ["10.0.0.5", "127.0.0.1", "169.254.169.254", "100.64.0.1", "224.0.0.1", "::ffff:127.0.0.1", "::1"],
    ids=["private", "loopback", "cloud metadata", "CGNAT", "multicast", "IPv4-mapped loopback", "IPv6 loopback"],
)
def test_rejects_a_host_that_resolves_off_the_public_internet(monkeypatch, resolved_ip):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo(resolved_ip))
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://probe.example.com/mcp")


def test_allows_public(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("8.8.8.8"))
    assert_safe_url("https://api.example.com/hook")  # no raise


def test_rejects_unresolvable(monkeypatch):
    def _boom(*a, **k):
        raise socket.gaierror("nope")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://nx.example.com/mcp")


def test_allows_public_ipv6(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("2606:4700::1111"))
    assert assert_safe_url("https://v6.example.com/mcp") == ("2606:4700::1111",)


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@mcp.example.com/mcp",
        "https://token@mcp.example.com/mcp",
    ],
)
def test_rejects_credentials_in_the_url(monkeypatch, url):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("8.8.8.8"))
    with pytest.raises(UnsafeUrlError, match="credentials"):
        assert_safe_url(url)


def test_returns_the_vetted_addresses(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("8.8.8.8"))
    assert assert_safe_url("https://api.example.com/hook") == ("8.8.8.8",)


def test_every_resolved_address_must_pass(monkeypatch):
    both = _addrinfo("8.8.8.8") + _addrinfo("10.0.0.5")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: both)
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://split.example.com/mcp")


class _Captured(httpx2.AsyncHTTPTransport):
    def __init__(self):
        super().__init__()
        self.seen: httpx2.Request | None = None

    async def handle_async_request(self, request):
        self.seen = request
        return httpx2.Response(200, request=request)


class _PinnedProbe(SafeResolvingTransport, _Captured):
    pass


async def _send(url: str) -> httpx2.Request:
    transport = _PinnedProbe()
    async with httpx2.AsyncClient(transport=transport) as client:
        await client.get(url)
    assert transport.seen is not None
    return transport.seen


async def test_connects_to_the_vetted_address_and_keeps_the_name(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("93.184.216.34"))

    request = await _send("https://portal.example.com/rest/1/abc/x.json")

    assert request.url.host == "93.184.216.34"
    assert request.headers["Host"] == "portal.example.com"
    assert request.extensions["sni_hostname"] == "portal.example.com"
    assert request.url.path == "/rest/1/abc/x.json"


async def test_a_second_lookup_cannot_move_the_connection_inward(monkeypatch):
    answers = iter([_addrinfo("93.184.216.34"), _addrinfo("169.254.169.254")])
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: next(answers))

    request = await _send("https://rebind.example.com/x")

    assert request.url.host == "93.184.216.34"


async def test_refuses_a_host_that_resolves_inward(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("10.0.0.5"))

    with pytest.raises(UnsafeUrlError):
        await _send("https://internal.example.com/x")


async def test_keeps_a_non_default_port_on_both_the_name_and_the_address(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("93.184.216.34"))

    request = await _send("https://portal.example.com:8443/x")

    assert request.url.host == "93.184.216.34"
    assert request.url.port == 8443
    assert request.headers["Host"] == "portal.example.com:8443"

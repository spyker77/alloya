import socket

import pytest

from src.utils.ssrf import UnsafeUrlError, assert_safe_url


def _addrinfo(ip: str):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))]


def test_rejects_http():
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("http://example.com/mcp")


def test_rejects_private_ip(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("10.0.0.5"))
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://internal.example.com/mcp")


def test_rejects_loopback(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("127.0.0.1"))
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://localhost.example.com/mcp")


def test_rejects_cloud_metadata(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("169.254.169.254"))
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://metadata.example.com/")


def test_allows_public(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("8.8.8.8"))
    assert_safe_url("https://api.example.com/hook")  # no raise


def test_rejects_unresolvable(monkeypatch):
    def _boom(*a, **k):
        raise socket.gaierror("nope")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://nx.example.com/mcp")


def _addrinfo6(ip: str):
    return [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443, 0, 0))]


def test_rejects_cgnat(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("100.64.0.1"))
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://cgnat.example.com/mcp")


def test_rejects_multicast(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo("224.0.0.1"))
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://mcast.example.com/mcp")


def test_rejects_ipv4_mapped_loopback(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo6("::ffff:127.0.0.1"))
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://mapped.example.com/mcp")


def test_rejects_ipv6_loopback(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo6("::1"))
    with pytest.raises(UnsafeUrlError):
        assert_safe_url("https://v6local.example.com/mcp")


def test_allows_public_ipv6(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _addrinfo6("2606:4700::1111"))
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

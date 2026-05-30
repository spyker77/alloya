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

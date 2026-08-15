import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

import httpx2


class UnsafeUrlError(Exception):
    pass


def _is_reachable_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return ip.is_global and not ip.is_multicast


def assert_safe_url(url: str) -> tuple[str, ...]:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise UnsafeUrlError("URL must use https")
    if parsed.username or parsed.password:
        raise UnsafeUrlError("URL must not embed credentials")
    host = parsed.hostname
    if not host:
        raise UnsafeUrlError("URL has no host")
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise UnsafeUrlError(f"cannot resolve host: {e}") from e

    resolved: list[str] = []
    for info in infos:
        address = info[4][0]
        ip = ipaddress.ip_address(address)
        effective = getattr(ip, "ipv4_mapped", None) or ip
        if not _is_reachable_public(effective):
            raise UnsafeUrlError("URL resolves to a non-public address")
        resolved.append(address)
    if not resolved:
        raise UnsafeUrlError("cannot resolve host")
    return tuple(resolved)


class SafeResolvingTransport(httpx2.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        hostname = request.url.host
        if not hostname:
            raise UnsafeUrlError("URL has no host")

        addresses = await asyncio.to_thread(assert_safe_url, str(request.url))

        request.extensions["sni_hostname"] = hostname
        request.url = request.url.copy_with(host=addresses[0])
        return await super().handle_async_request(request)

import ipaddress
import socket
from urllib.parse import urlparse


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

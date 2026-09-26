import errno
import ipaddress
import socket
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

COMPOSE_SERVICES = ("db-test", "valkey-test", "storage-test")
GRPC_CHANNEL_FACTORIES = ("secure_channel", "insecure_channel")
GRPC_LOCAL_SCHEMES = ("unix:", "unix-abstract:")
GRPC_ADDRESS_SCHEMES = ("ipv4:", "ipv6:")


class NetworkEgressRefused(ConnectionRefusedError):
    pass


class NetworkLookupRefused(socket.gaierror):
    pass


def ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def grpc_target_hosts(target: str) -> list[str]:
    if target.startswith(GRPC_LOCAL_SCHEMES):
        return []
    if target.startswith(GRPC_ADDRESS_SCHEMES):
        addresses = target.split(":", 1)[1].split(",")
    elif "://" in target:
        addresses = [target.split("://", 1)[1].split("/", 1)[-1]]
    else:
        addresses = [target.removeprefix("dns:")]
    return [urlsplit(f"//{address}").hostname or address for address in addresses]


class EgressGuard:
    def __init__(self) -> None:
        self.installed = False
        self.local_names: frozenset[str] = frozenset()
        self.local_addresses: frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address] = frozenset()
        self.refused: list[str] | None = None

    def install(self) -> None:
        if self.installed:
            return
        self.local_names = frozenset({"localhost", socket.gethostname().lower(), *COMPOSE_SERVICES})
        self.local_addresses = frozenset(
            ip_literal(info[4][0]) for name in COMPOSE_SERVICES for info in socket.getaddrinfo(name, None)
        )
        sys.addaudithook(self.audit)
        self.installed = True

    @contextmanager
    def refusing(self) -> Iterator[list[str]]:
        self.refused = []
        try:
            yield self.refused
        finally:
            self.refused = None

    def audit(self, event: str, args: tuple) -> None:
        if self.refused is None or not event.startswith("socket."):
            return
        if event == "socket.connect" or (event in ("socket.sendto", "socket.sendmsg") and args[1] is not None):
            self.check_address(args[1])
        elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
            self.check_lookup(args[0])

    def is_local(self, host: str) -> bool:
        address = ip_literal(host)
        if address is None:
            name = host.rstrip(".").lower()
            return name in self.local_names or name.endswith(".localhost")
        return address.is_loopback or address.is_unspecified or address in self.local_addresses

    def check_address(self, address) -> None:
        if not (isinstance(address, tuple) and len(address) >= 2 and isinstance(address[0], str | bytes)):
            return
        host = address[0].decode() if isinstance(address[0], bytes) else address[0]
        if not self.is_local(host):
            self.refuse(f"{host}:{address[1]}", NetworkEgressRefused(errno.ECONNREFUSED, "test network guard"))

    def check_lookup(self, host) -> None:
        if host is None:
            return
        name = host.decode() if isinstance(host, bytes) else str(host)
        if ip_literal(name) is None and not self.is_local(name):
            self.refuse(f"{name} (DNS lookup)", NetworkLookupRefused(socket.EAI_NONAME, "test network guard"))

    def check_grpc_target(self, target: str) -> None:
        if self.refused is not None and not all(map(self.is_local, grpc_target_hosts(target))):
            self.refuse(f"{target} (gRPC channel)", NetworkEgressRefused(errno.ECONNREFUSED, "test network guard"))

    def refuse(self, destination: str, error: OSError) -> None:
        self.refused.append(destination)
        raise error

    def guarded_channel_factory(self, factory: Callable) -> Callable:
        def channel(target, *args, **kwargs):
            self.check_grpc_target(target)
            return factory(target, *args, **kwargs)

        return channel


EGRESS = EgressGuard()

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import certifi
import orjson
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

VENDOR_HOST = "e2e.retailcrm.ru"
TLS_PORT = 443  # the client derives the port from https://, so the fake has to serve the real one
INTROSPECTION_PORT = 9104  # plain HTTP, off the vendor's own hostname: what the test reads the truth from
CREATE_ORDER_PATH = "/api/v5/orders/create"
CUSTOMERS_PATH = "/api/v5/customers"
KNOWN_CUSTOMER_ID = 5150
KNOWN_CUSTOMER_FIRST_NAME = "Иван"
RECEIVED_PATH = "/e2e/received"
CERT_NAME = "vendor.pem"
KEY_NAME = "vendor-key.pem"
TRUST_NAME = "trust.pem"
HANG_FIRST_NAME = "Молчун"
HANG_SECONDS = 60.0


@dataclass(frozen=True)
class VendorTls:
    cert_path: str
    key_path: str
    trust_path: str


def mint_self_signed(directory: str, hostname: str) -> VendorTls:
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert_path = target / CERT_NAME
    key_path = target / KEY_NAME
    trust_path = target / TRUST_NAME
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    cert_path.write_bytes(pem)
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    trust_path.write_bytes(Path(certifi.where()).read_bytes() + pem)
    return VendorTls(str(cert_path), str(key_path), str(trust_path))


class OrderBook:
    def __init__(self) -> None:
        self.orders: list[dict[str, Any]] = []

    def record(self, order: dict[str, Any]) -> int:
        self.orders.append(order)
        return len(self.orders)

    def forget(self) -> None:
        self.orders.clear()


def build_vendor_app(orders: OrderBook) -> Starlette:
    async def create_order(request: Request) -> JSONResponse:
        form = await request.form()
        raw = form.get("order")
        order = orjson.loads(raw) if isinstance(raw, str) else {}
        order_id = orders.record(order)
        if order.get("firstName") == HANG_FIRST_NAME:
            await asyncio.sleep(HANG_SECONDS)
        return JSONResponse({"success": True, "id": order_id})

    async def customers(request: Request) -> JSONResponse:
        needle = request.query_params.get("filter[name]") or ""
        return JSONResponse(
            {
                "success": True,
                "customers": [
                    {
                        "id": KNOWN_CUSTOMER_ID,
                        "firstName": KNOWN_CUSTOMER_FIRST_NAME,
                        "phones": [{"number": needle}],
                    }
                ],
            }
        )

    return Starlette(
        routes=[
            Route(CREATE_ORDER_PATH, create_order, methods=["POST"]),
            Route(CUSTOMERS_PATH, customers, methods=["GET"]),
        ]
    )


def build_introspection_app(orders: OrderBook) -> Starlette:
    async def received(request: Request) -> JSONResponse:
        return JSONResponse({"orders": orders.orders})

    async def forget(request: Request) -> JSONResponse:
        orders.forget()
        return JSONResponse({"orders": orders.orders})

    return Starlette(
        routes=[
            Route(RECEIVED_PATH, received, methods=["GET"]),
            Route(RECEIVED_PATH, forget, methods=["DELETE"]),
        ]
    )


async def serve(host: str, tls_port: int, introspection_port: int, tls_dir: str) -> None:
    tls = mint_self_signed(tls_dir, VENDOR_HOST)
    orders = OrderBook()
    vendor = uvicorn.Server(
        uvicorn.Config(
            build_vendor_app(orders),
            host=host,
            port=tls_port,
            ssl_certfile=tls.cert_path,
            ssl_keyfile=tls.key_path,
            log_level="warning",
        )
    )
    introspection = uvicorn.Server(
        uvicorn.Config(
            build_introspection_app(orders),
            host=host,
            port=introspection_port,
            log_level="warning",
        )
    )
    tls_serving = asyncio.create_task(vendor.serve())
    while not vendor.started:
        await asyncio.sleep(0.05)
    await asyncio.gather(tls_serving, introspection.serve())


if __name__ == "__main__":
    import sys

    tls_port = int(sys.argv[1]) if len(sys.argv) > 1 else TLS_PORT
    introspection_port = int(sys.argv[2]) if len(sys.argv) > 2 else INTROSPECTION_PORT
    tls_dir = sys.argv[3] if len(sys.argv) > 3 else "tests/e2e/stack/tls"
    host = sys.argv[4] if len(sys.argv) > 4 else "0.0.0.0"
    asyncio.run(serve(host, tls_port, introspection_port, tls_dir))

import asyncio
import base64
import hashlib
import hmac
import json
from dataclasses import dataclass, field


@dataclass
class Received:
    path: str
    headers: dict[str, str]
    body: bytes

    def json(self) -> dict:
        return json.loads(self.body)

    def signature_is_valid(self, secret: str) -> bool:
        timestamp = self.headers.get("x-alloya-timestamp", "")
        expected = hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode() + self.body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, self.headers.get("x-alloya-signature", ""))

    def standard_signature_is_valid(self, secret: str) -> bool:
        key = base64.b64decode(secret[len("whsec_") :]) if secret.startswith("whsec_") else secret.encode("utf-8")
        message_id = self.headers.get("webhook-id", "")
        timestamp = self.headers.get("webhook-timestamp", "")
        expected = base64.b64encode(
            hmac.new(key, f"{message_id}.{timestamp}.".encode() + self.body, hashlib.sha256).digest()
        ).decode()
        return any(
            candidate.startswith("v1,") and hmac.compare_digest(candidate[len("v1,") :], expected)
            for candidate in self.headers.get("webhook-signature", "").split(" ")
        )


@dataclass
class Receiver:
    status_codes: list[int] = field(default_factory=list)
    received: list[Received] = field(default_factory=list)
    delay_seconds: float = 0.0
    server: asyncio.AbstractServer | None = None
    port: int = 0

    def next_status(self) -> int:
        if not self.status_codes:
            return 200
        return self.status_codes.pop(0) if len(self.status_codes) > 1 else self.status_codes[0]

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await reader.readline()
            path = request_line.decode().split(" ")[1] if b" " in request_line else "/"
            headers: dict[str, str] = {}
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                name, _, value = line.decode().partition(":")
                headers[name.strip().lower()] = value.strip()
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            self.received.append(Received(path=path, headers=headers, body=body))
            if self.delay_seconds:
                await asyncio.sleep(self.delay_seconds)
            code = self.next_status()
            writer.write(f"HTTP/1.1 {code} X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    async def start(self) -> str:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{self.port}/hook"

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

import asyncio
import base64

import orjson
import pytest

from src.handlers.call_helpers.control_plane import PROVIDER_STALLED_LINE, RECONNECT_BRIDGE_LINE

pytestmark = [pytest.mark.e2e, pytest.mark.webstall]

SILENCE_FRAME = base64.b64encode(b"\x00" * 640).decode()


async def test_a_stalled_provider_on_the_web_leg_never_leaves_the_caller_in_silence(web_call):
    heard: list[str] = []
    async with web_call() as (_workspace_id, ws):

        async def pump() -> None:
            async for raw in ws:
                message = orjson.loads(raw)
                if message.get("type") == "assistant_message" or (
                    message.get("type") == "transcript" and message.get("speaker") == "assistant"
                ):
                    heard.append(message.get("text", ""))

        reader = asyncio.create_task(pump())
        try:
            for _ in range(120):  # keep the leg alive while the recovery ladder runs
                await ws.send(orjson.dumps({"type": "audio", "audio": SILENCE_FRAME}).decode())
                await asyncio.sleep(0.25)
                if any(PROVIDER_STALLED_LINE in t for t in heard):
                    break
        finally:
            reader.cancel()

    assert any(RECONNECT_BRIDGE_LINE in t or PROVIDER_STALLED_LINE in t for t in heard), (
        f"a provider that accepts the turn and answers nothing must be escalated on the WEB leg exactly as "
        f"on telephony — this leg had no real-stack coverage at all. heard: {heard}"
    )

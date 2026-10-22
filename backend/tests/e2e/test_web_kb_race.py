import asyncio
import contextlib
import time

import orjson
import pytest

from tests.e2e.caller import CALLER_SPEECH_MS, WEB_SAMPLE_RATE, caller_speech_pcm, send_web_audio, send_web_silence
from tests.e2e.seed import seed_web_kb_caller

pytestmark = [pytest.mark.e2e, pytest.mark.kbrace]

ANSWER_WITHIN_SECONDS = 2.0
LISTEN_SECONDS = 12.0


async def test_native_generation_answers_from_prefetched_knowledge_before_the_dead_air_budget(
    web_call,
    provider_shape,
    provider_status,
):
    await provider_shape(script="сколько стоит окрашивание в один тон")
    pcm = caller_speech_pcm(CALLER_SPEECH_MS, WEB_SAMPLE_RATE)
    events: list[tuple[float, str, dict]] = []
    answered = asyncio.Event()
    async with web_call(seed_web_kb_caller) as (_workspace_id, ws):

        async def pump() -> None:
            async for raw in ws:
                message = orjson.loads(raw)
                kind = message.get("type")
                if kind == "audio":
                    events.append((time.monotonic(), "injected" if message.get("injected") else "native", message))
                elif kind == "transcript":
                    events.append((time.monotonic(), f"said_by_{message.get('speaker')}", message))
                if (
                    kind == "transcript"
                    and message.get("speaker") == "assistant"
                    and "4000" in message.get("text", "")
                    and message.get("interrupted") is False
                ):
                    answered.set()

        reader = asyncio.create_task(pump())
        try:
            await send_web_audio(ws, pcm)
            await send_web_silence(ws, LISTEN_SECONDS, answered)
            await asyncio.sleep(0.5)
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader

    kinds = [k for _, k, _ in events]
    assert "said_by_user" in kinds
    asked_at = next(t for t, k, _ in events if k == "said_by_user")
    timeline = [(round(t - asked_at, 3), kind, m.get("sequence"), m.get("text")) for t, kind, m in events]
    answers = [
        message
        for t, kind, message in events
        if t >= asked_at
        and kind == "said_by_assistant"
        and "4000" in message.get("text", "")
        and message.get("interrupted") is False
    ]
    assert answers, timeline
    sequence = answers[0]["sequence"]
    answer_started = next(
        t for t, kind, message in events if kind == "said_by_assistant" and message.get("sequence") == sequence
    )
    native = [t for t, kind, _ in events if kind == "native" and asked_at <= t <= answer_started]
    assert native, timeline
    assert answer_started - asked_at < ANSWER_WITHIN_SECONDS, timeline
    status = await provider_status()
    evidence = [
        orjson.loads(item["content"])
        for request in status["requests"]
        for item in request.get("messages", [])
        if item.get("role") == "user" and "Результат поиска платформы" in item.get("content", "")
    ]
    assert any(item["source"] == "Результат поиска платформы" and "4000" in item["result"] for item in evidence), status

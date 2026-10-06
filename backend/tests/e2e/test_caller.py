import asyncio
import base64
from types import SimpleNamespace

import orjson
import pytest

from tests.e2e import caller


def _web_transport(monkeypatch, until: asyncio.Event, stop_after: int | None):
    clock = SimpleNamespace(now=0.0)
    sent, delays = [], []

    async def send(raw):
        assert len(sent) == len(delays), "every frame must yield before the next send"
        sent.append((clock.now, orjson.loads(raw)))
        if stop_after is not None and len(sent) == stop_after:
            until.set()

    async def sleep(seconds):
        delays.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(caller, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(caller, "asyncio", SimpleNamespace(sleep=sleep))
    return SimpleNamespace(send=send), sent, delays


async def test_web_audio_preserves_exact_pcm_partial_frames_and_twenty_ms_pacing(monkeypatch):
    for pcm in (b"", bytes(range(256)) * 8 + b"\x03\x12"):
        ws, sent, delays = _web_transport(monkeypatch, asyncio.Event(), None)
        await caller.send_web_audio(ws, pcm)
        expected = [pcm[start : start + 960] for start in range(0, len(pcm), 960)]
        assert [at for at, _ in sent] == pytest.approx([index * 0.02 for index in range(len(expected))])
        assert [frame for _, frame in sent] == [
            {"type": "audio", "audio": base64.b64encode(frame).decode()} for frame in expected
        ]
        assert delays == [0.02] * len(expected)


@pytest.mark.parametrize("stop_after,seconds,count", [(0, 1.0, 0), (2, 1.0, 2), (None, 0.055, 3)])
async def test_web_silence_stops_on_the_event_or_deadline(monkeypatch, stop_after, seconds, count):
    until = asyncio.Event()
    if stop_after == 0:
        until.set()
    ws, sent, delays = _web_transport(monkeypatch, until, stop_after)
    await caller.send_web_silence(ws, seconds, until)
    assert len(sent) == count
    assert [at for at, _ in sent] == pytest.approx([index * 0.02 for index in range(count)])
    assert [frame for _, frame in sent] == [
        {"type": "audio", "audio": base64.b64encode(b"\x00" * 960).decode()}
    ] * count
    assert delays == [0.02] * count

import asyncio
import base64
import contextlib
import sys
from pathlib import Path

import orjson
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from eval_voice import _synth, _to_pcm24

from src.ai.models import DEFAULT_REALTIME_MODEL, DEFAULT_TRANSCRIPTION_MODEL
from src.config import CONFIG

URL = f"wss://ai.api.cloud.yandex.net/v1/realtime?model=gpt://{CONFIG.YANDEX_FOLDER_ID}/{DEFAULT_REALTIME_MODEL}/latest"
HEADERS = {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"}
RATE = 24000
FRAME_BYTES = int(RATE * 2 * 0.04)
VAD = {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300, "silence_duration_ms": 500}

END_CALL_TOOL = {
    "type": "function",
    "name": "end_call",
    "description": "Заверши разговор, когда собеседник попрощался или сказал, что вопросов больше нет.",
    "parameters": {"type": "object", "properties": {}},
}
GOODBYE = "Спасибо большое, это всё, что я хотел узнать. До свидания!"
LONG = "Расскажите, пожалуйста, максимально подробно обо всех возможностях вашего сервиса, ничего не упуская."
FAREWELL = "Скажи короткое тёплое прощание и больше ничего."
END_SILENT = "Ты — ассистент. Когда собеседник прощается, СРАЗУ молча вызови инструмент end_call — ничего не произнося."
SPEAK_GOODBYE = (  # mirrors production VOICE_EXIT_RULES
    "Ты — ассистент сервиса аллоя. Когда помощь больше не нужна, сам тепло попрощайся одной короткой фразой вслух "
    "(например: «Спасибо за обращение, всего доброго!»); после прощания заверши разговор инструментом end_call."
)


def _verdict(holds: bool) -> str:
    return "OK — assumption holds" if holds else "⚠ CHANGED — revisit the realtime code that relies on this"


def _session(instructions: str, tools: list[dict]) -> dict:
    return {
        "type": "session.update",
        "session": {
            "output_modalities": ["audio"],
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": RATE},
                    "turn_detection": VAD,
                    "transcription": {"model": DEFAULT_TRANSCRIPTION_MODEL},
                },
                "output": {"format": {"type": "audio/pcm", "rate": RATE}, "voice": "marina"},
            },
            "instructions": instructions,
            "tools": tools,
        },
    }


async def _stream(ws, pcm: bytes) -> None:
    for i in range(0, len(pcm), FRAME_BYTES):
        chunk = base64.b64encode(pcm[i : i + FRAME_BYTES]).decode()
        await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": chunk}).decode())
        await asyncio.sleep(0.04)
    silence = base64.b64encode(b"\x00" * FRAME_BYTES).decode()  # trailing silence → server VAD ends the turn
    for _ in range(30):
        await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": silence}).decode())
        await asyncio.sleep(0.04)


async def _await_function_call(ws, name: str, timeout: float = 15) -> str | None:
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(timeout):
            async for raw in ws:
                m = orjson.loads(raw)
                if m.get("type") == "response.done":
                    for item in (m.get("response") or {}).get("output", []):
                        if item.get("type") == "function_call" and item.get("name") == name:
                            return item.get("call_id")
    return None


async def _end_call_then_farewell(send_tool_output: bool) -> tuple[bool, str | None]:
    # Drive the model to call end_call, then (optionally) settle the tool output, then ask for a farewell response.
    audio = False
    error = None
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(_session(END_SILENT, [END_CALL_TOOL])).decode())
        await asyncio.sleep(0.4)
        await _stream(ws, _to_pcm24(_synth(GOODBYE)))
        call_id = await _await_function_call(ws, "end_call")
        if call_id is None:
            return False, "model did not emit end_call (rerun)"
        if send_tool_output:
            item = {"type": "function_call_output", "call_id": call_id, "output": '{"status":"call_ended"}'}
            await ws.send(orjson.dumps({"type": "conversation.item.create", "item": item}).decode())
        await ws.send(orjson.dumps({"type": "response.create", "response": {"instructions": FAREWELL}}).decode())
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(12):
                async for raw in ws:
                    m = orjson.loads(raw)
                    t = m.get("type", "")
                    if t == "error":
                        error = (m.get("error") or {}).get("message")
                        break
                    if t in ("response.output_audio.delta", "response.audio.delta"):
                        audio = True
                    if t == "response.done" and audio:
                        break
    return audio, error


async def check_truncate_does_not_stop_audio() -> None:
    # ASSUME: conversation.item.truncate does NOT stop generation → barge-in drops the interrupted response by
    # item_id until the next one (web_call._truncate_active_response + the discard gate).
    item_id = None
    before = after = 0
    truncated = False
    error = None
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(_session("Ты — ассистент. Отвечай развёрнуто и долго.", [])).decode())
        await asyncio.sleep(0.4)
        await _stream(ws, _to_pcm24(_synth(LONG)))
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(20):
                async for raw in ws:
                    m = orjson.loads(raw)
                    t = m.get("type", "")
                    if t in ("response.output_audio.delta", "response.audio.delta"):
                        item_id = m.get("item_id") or item_id
                        if not truncated:
                            before += 1
                            if before >= 10 and item_id:  # mid-response → fire a barge-in truncate
                                trunc = {
                                    "type": "conversation.item.truncate",
                                    "item_id": item_id,
                                    "content_index": 0,
                                    "audio_end_ms": 200,
                                }
                                await ws.send(orjson.dumps(trunc).decode())
                                truncated = True
                        else:
                            after += 1
                            if after > 60:
                                break
                    elif t == "error":
                        error = (m.get("error") or {}).get("message")
                    elif t == "response.done" and truncated:
                        break
    print("\n▶ truncate does NOT stop the assistant's audio")
    print(f"    OBSERVED: {after} audio.delta after truncate (before={before}), error={error or '—'}")
    print(f"    {_verdict(after > 5)}")


async def check_no_audio_after_end_call() -> None:
    # ASSUME: Yandex produces NO audio after end_call (even with the tool output settled) → the goodbye must be a
    # normal model reply BEFORE ending (VOICE_EXIT_RULES Option A), not a system farewell turn.
    audio, error = await _end_call_then_farewell(send_tool_output=True)
    print("\n▶ no audio after end_call")
    print(f"    OBSERVED: farewell audio after end_call = {'YES' if audio else 'no'}, error={error or '—'}")
    print(f"    {_verdict(not audio)}")


async def check_tool_result_required_before_response() -> None:
    # ASSUME: after a function_call, a response.create is rejected until function_call_output is sent
    # (WAITING_FOR_TOOL_RESULT) → tool handling settles the output first.
    _, error = await _end_call_then_farewell(send_tool_output=False)
    rejected = bool(error) and "WAITING_FOR_TOOL_RESULT" in (error or "")
    print("\n▶ tool result required before a new response")
    print(f"    OBSERVED: error after response.create without tool output = {error or '—'}")
    print(f"    {_verdict(rejected)}")


async def check_model_speaks_goodbye() -> None:
    # ASSUME: prompted per VOICE_EXIT_RULES, the model speaks a goodbye (Option A); it will NOT end_call same-turn.
    deltas = 0
    end_call_seen = False
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(_session(SPEAK_GOODBYE, [END_CALL_TOOL])).decode())
        await asyncio.sleep(0.4)
        await _stream(ws, _to_pcm24(_synth(GOODBYE)))
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(15):
                async for raw in ws:
                    m = orjson.loads(raw)
                    t = m.get("type", "")
                    if t in ("response.output_audio.delta", "response.audio.delta"):
                        deltas += 1
                    if t == "response.done":
                        for item in (m.get("response") or {}).get("output", []):
                            if item.get("type") == "function_call" and item.get("name") == "end_call":
                                end_call_seen = True
                        break
    print("\n▶ model speaks a goodbye when told to (Option A)")
    print(
        f"    OBSERVED: goodbye audio = {'YES' if deltas else 'no'} ({deltas} deltas), end_call same-turn = {'YES' if end_call_seen else 'no'}"
    )
    print(f"    {_verdict(deltas > 0)}")


CAPTURE_SYSTEM = "Ты — ассистент сервиса аллоя. Отвечай кратко, одним-двумя предложениями."
CAPTURE_QUESTION = "Здравствуйте! Подскажите, какие у вас есть тарифы?"
CAPTURE_INTERRUPT = "Подождите, стоп!"  # barge-in mid-reply
MAX_AUDIO_DELTAS = 20  # cap per-item so the fixture stays small but replayable; the real total is recorded


async def capture_session(outfile: str, bargein: bool) -> None:
    # Record a REAL Yandex session to a JSON tape so test_realtime_replay.py can replay actual event shapes (not
    # just hand-authored ones) through the handler loop. Captures audio deltas, transcription, item_ids, response.done
    # — and, with bargein, the speech_started + the item's tail that keeps streaming past it.
    events: list[dict] = []
    audio_total = 0
    interrupted = not bargein
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(_session(CAPTURE_SYSTEM, [END_CALL_TOOL])).decode())
        await asyncio.sleep(0.4)
        await _stream(ws, _to_pcm24(_synth(CAPTURE_QUESTION)))
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(40):
                async for raw in ws:
                    m = orjson.loads(raw)
                    t = m.get("type", "")
                    if t in ("response.audio.delta", "response.output_audio.delta"):
                        audio_total += 1
                        if not interrupted and audio_total >= 8:  # mid-reply → inject the barge-in
                            interrupted = True
                            await _stream(ws, _to_pcm24(_synth(CAPTURE_INTERRUPT)))
                        if audio_total > MAX_AUDIO_DELTAS:
                            continue  # keep a replayable prefix; skip the rest of the audio bytes
                        if m.get("delta"):  # trim to a valid ~3 ms PCM prefix — replay tests shape, not audio fidelity
                            raw = base64.b64decode(m["delta"])
                            m = {**m, "delta": base64.b64encode(raw[:160]).decode(), "audio_bytes_original": len(raw)}
                    events.append(m)
                    if t == "response.done" and interrupted:
                        break
    payload = {"scenario": "bargein" if bargein else "clean", "audio_delta_total": audio_total, "events": events}
    Path(outfile).write_bytes(orjson.dumps(payload, option=orjson.OPT_INDENT_2))
    kinds = sorted({e.get("type", "") for e in events})
    print(f"captured {len(events)} events ({audio_total} audio deltas total) → {outfile}")
    print(f"event kinds: {kinds}")


async def main() -> None:
    print("Yandex realtime conformance — assumptions our handlers depend on")
    print("=" * 64)
    await check_truncate_does_not_stop_audio()
    await check_no_audio_after_end_call()
    await check_tool_result_required_before_response()
    await check_model_speaks_goodbye()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "capture":
        asyncio.run(capture_session(sys.argv[2], bargein="--bargein" in sys.argv))
    else:
        asyncio.run(main())

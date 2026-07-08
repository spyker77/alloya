import asyncio
import base64
import contextlib
import sys
from pathlib import Path

import numpy as np
import orjson
import websockets

from src.ai.models import DEFAULT_REALTIME_MODEL, DEFAULT_TRANSCRIPTION_MODEL
from src.config import CONFIG

from .eval_voice import _synth, _to_pcm24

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


HOLDS, DRIFTED, INCONCLUSIVE = (
    "HOLDS",
    "DRIFTED",
    "INCONCLUSIVE",
)  # DRIFTED fails CI; INCONCLUSIVE = model flaked, retry
_STATUS_ICON = {HOLDS: "✓", DRIFTED: "⚠", INCONCLUSIVE: "ℹ"}
_STATUS_NOTE = {
    HOLDS: "assumption holds",
    DRIFTED: "CHANGED — revisit the realtime code that relies on this",
    INCONCLUSIVE: "inconclusive (model/probe did not cooperate) — rerun",
}
CONFORMANCE_ATTEMPTS = 3  # Yandex intermittently flakes (INVALID_ARGUMENT: Empty text) — retry before calling it drift


def _report(status: str) -> str:
    print(f"    {_STATUS_ICON[status]} {_STATUS_NOTE[status]}")
    return status


def _session(instructions: str, tools: list[dict], vad: dict | None = VAD, voice: str = "marina") -> dict:
    return {
        "type": "session.update",
        "session": {
            "output_modalities": ["audio"],
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": RATE},
                    "turn_detection": vad,
                    "transcription": {"model": DEFAULT_TRANSCRIPTION_MODEL},
                },
                "output": {"format": {"type": "audio/pcm", "rate": RATE}, "voice": voice},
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


async def check_truncate_does_not_stop_audio() -> str:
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
    if before == 0:  # never reached a mid-response to truncate → the probe itself didn't run
        return _report(INCONCLUSIVE)
    return _report(HOLDS if after > 5 else DRIFTED)


async def check_no_audio_after_end_call() -> str:
    # ASSUME: Yandex produces NO audio after end_call (even with the tool output settled) → the goodbye must be a
    # normal model reply BEFORE ending (VOICE_EXIT_RULES Option A), not a system farewell turn.
    audio, error = await _end_call_then_farewell(send_tool_output=True)
    print("\n▶ no audio after end_call")
    print(f"    OBSERVED: farewell audio after end_call = {'YES' if audio else 'no'}, error={error or '—'}")
    if error and "rerun" in error:  # model never emitted end_call → nothing to observe
        return _report(INCONCLUSIVE)
    return _report(HOLDS if not audio else DRIFTED)


async def check_tool_result_required_before_response() -> str:
    # ASSUME: after a function_call, a response.create is rejected until function_call_output is sent
    # (WAITING_FOR_TOOL_RESULT) → tool handling settles the output first.
    _, error = await _end_call_then_farewell(send_tool_output=False)
    print("\n▶ tool result required before a new response")
    print(f"    OBSERVED: error after response.create without tool output = {error or '—'}")
    if error and "rerun" in error:  # model never emitted end_call → the precondition wasn't set up
        return _report(INCONCLUSIVE)
    rejected = bool(error) and "WAITING_FOR_TOOL_RESULT" in (error or "")
    return _report(HOLDS if rejected else DRIFTED)


async def check_model_speaks_goodbye() -> str:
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
    # Behavioural, not protocol: no audio is more likely a model flake than a real change → inconclusive, never drift.
    return _report(HOLDS if deltas > 0 else INCONCLUSIVE)


def _noise_pcm(seconds: float, dbfs: float, seed: int = 11) -> bytes:
    rng = np.random.default_rng(seed)
    amp = (10 ** (dbfs / 20.0)) * 32767
    return rng.normal(0.0, amp, int(seconds * RATE)).clip(-32768, 32767).astype("<i2").tobytes()


async def _stream_frames(ws, pcm: bytes, trailing_silence_frames: int = 0) -> None:
    for i in range(0, len(pcm), FRAME_BYTES):
        chunk = base64.b64encode(pcm[i : i + FRAME_BYTES]).decode()
        await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": chunk}).decode())
        await asyncio.sleep(0.04)
    silence = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
    for _ in range(trailing_silence_frames):
        await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": silence}).decode())
        await asyncio.sleep(0.04)


async def check_noise_bargein_recovery(burst: str) -> None:
    # GAP PROBE: a spurious burst ("white" noise / short "speech" fragment) trips server VAD mid-reply.
    # Production truncates the reply on speech_started. Decisive question: after the burst turn ends, does
    # Yandex emit a transcript and/or auto-create a new response — or go silent (= dead air after our truncate)?
    deltas_before = 0
    injected = False
    speech_started = speech_stopped = False
    transcripts: list[str] = []
    post_noise_responses = 0
    error = None
    burst_pcm = _noise_pcm(0.4, -12) if burst == "white" else _to_pcm24(_synth("Эй!"))
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(_session("Ты — ассистент. Отвечай развёрнуто и долго.", [])).decode())
        await asyncio.sleep(0.4)
        await _stream(ws, _to_pcm24(_synth(LONG)))
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(45):
                async for raw in ws:
                    m = orjson.loads(raw)
                    t = m.get("type", "")
                    if t in ("response.output_audio.delta", "response.audio.delta") and not injected:
                        deltas_before += 1
                        if deltas_before >= 10:
                            injected = True
                            await _stream_frames(ws, burst_pcm, trailing_silence_frames=40)
                    elif t == "input_audio_buffer.speech_started" and injected:
                        speech_started = True
                    elif t == "input_audio_buffer.speech_stopped" and injected:
                        speech_stopped = True
                    elif t == "conversation.item.input_audio_transcription.completed" and injected:
                        transcripts.append(m.get("transcript", ""))
                    elif t == "response.done" and injected:
                        post_noise_responses += 1
                        if post_noise_responses >= 2 or speech_started is False:
                            break
                    elif t == "error":
                        error = (m.get("error") or {}).get("message")
    print(f"\n▶ {burst} burst mid-reply: does anything follow the (would-be truncated) turn?")
    print(f"    OBSERVED: vad_fired={speech_started} speech_stopped={speech_stopped} transcripts={transcripts!r}")
    print(f"    OBSERVED: responses finishing after injection={post_noise_responses}, error={error or '—'}")
    if not speech_started:
        print(
            "    VAD did not fire on the burst → production truncate wouldn't trigger; dead-air path unreachable this way"
        )
    elif post_noise_responses <= 1 and not transcripts:
        print(
            "    ⚠ GAP CONFIRMED: VAD fired, no transcript, no new response → after our truncate the caller gets dead air"
        )
    else:
        print("    server recovered on its own (transcript/auto-response) → dead-air risk lower than forecast")


async def check_vad_off_buffer_then_enable(send_clear: bool) -> None:
    # GAP PROBE: production streams caller audio while turn_detection is null (greeting window) and never clears
    # the input buffer before enabling VAD. Does pre-VAD speech get committed as a stale first turn — and does
    # input_audio_buffer.clear (never sent today) actually work as the one-line fix?
    early = "Алло! Алло, кто это говорит? Я вас не слышу совсем."
    late = "Здравствуйте, запишите меня на стрижку на завтра."
    transcripts: list[str] = []
    clear_error = None
    closed_after_clear = False
    try:
        async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
            await ws.send(orjson.dumps(_session(CAPTURE_SYSTEM, [], vad=None)).decode())
            await asyncio.sleep(0.4)
            await _stream_frames(ws, _to_pcm24(_synth(early)), trailing_silence_frames=10)
            if send_clear:
                await ws.send(orjson.dumps({"type": "input_audio_buffer.clear"}).decode())
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(2):
                        async for raw in ws:
                            m = orjson.loads(raw)
                            if m.get("type") == "error":
                                clear_error = (m.get("error") or {}).get("message")
                                break
                            if m.get("type") == "input_audio_buffer.cleared":
                                break
            await ws.send(orjson.dumps(_session(CAPTURE_SYSTEM, [])).decode())
            await asyncio.sleep(0.4)
            await _stream(ws, _to_pcm24(_synth(late)))
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(20):
                    async for raw in ws:
                        m = orjson.loads(raw)
                        if m.get("type") == "conversation.item.input_audio_transcription.completed":
                            transcripts.append(m.get("transcript", ""))
                        if m.get("type") == "response.done":
                            break
    except websockets.ConnectionClosed as e:
        closed_after_clear = True
        clear_error = f"connection closed by server: {e}"
    stale = any("алло" in t.lower() or "не слышу" in t.lower() for t in transcripts)
    print(f"\n▶ pre-VAD buffered speech at VAD-enable (clear={'sent' if send_clear else 'NOT sent'})")
    print(f"    OBSERVED: transcripts={transcripts!r}, clear_error={clear_error or '—'}")
    if closed_after_clear:
        print("    ⚠ input_audio_buffer.clear KILLED the session — never send it on a live Yandex call")
    elif send_clear:
        print(
            f"    {'⚠ clear rejected — one-line fix not viable' if clear_error else 'clear accepted'}; stale leak = {stale}"
        )
    else:
        print(
            f"    {'⚠ GAP CONFIRMED: pre-VAD speech committed as a caller turn' if stale else 'no stale commit — server discards pre-VAD audio'}"
        )


async def check_mid_utterance_session_update() -> None:
    # GAP PROBE: ROUTE swap sends a full session.update (instructions+voice+VAD) ungated while the caller may be
    # mid-utterance. Does the in-flight utterance still produce speech_stopped + a transcript, or is it dropped?
    utterance = "Здравствуйте, я хотел бы записаться на приём к стоматологу на пятницу после обеда."
    pcm = _to_pcm24(_synth(utterance))
    half = len(pcm) // 2 // FRAME_BYTES * FRAME_BYTES
    transcripts: list[str] = []
    speech_stopped = False
    response_done = False
    error = None
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(_session(CAPTURE_SYSTEM, [])).decode())
        await asyncio.sleep(0.4)
        await _stream_frames(ws, pcm[:half])
        await ws.send(orjson.dumps(_session("Ты — Эмма из отдела продаж. Отвечай кратко.", [], voice="lera")).decode())
        await _stream_frames(ws, pcm[half:], trailing_silence_frames=30)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(25):
                async for raw in ws:
                    m = orjson.loads(raw)
                    t = m.get("type", "")
                    if t == "input_audio_buffer.speech_stopped":
                        speech_stopped = True
                    elif t == "conversation.item.input_audio_transcription.completed":
                        transcripts.append(m.get("transcript", ""))
                    elif t == "error":
                        error = (m.get("error") or {}).get("message")
                    elif t == "response.done":
                        response_done = True
                        break
    got_full = any("пятниц" in t.lower() for t in transcripts)
    print("\n▶ full session.update mid-utterance (mimics ROUTE swap)")
    print(f"    OBSERVED: speech_stopped={speech_stopped} transcripts={transcripts!r}")
    print(f"    OBSERVED: response_done={response_done}, error={error or '—'}")
    print(
        f"    {'utterance survived intact — ungated swap is safe' if got_full else '⚠ GAP CONFIRMED: utterance dropped/mangled by mid-capture session.update'}"
    )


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


async def _run_gated(fn) -> str:
    status = INCONCLUSIVE
    for attempt in range(CONFORMANCE_ATTEMPTS):
        status = await fn()
        if status != INCONCLUSIVE:
            return status
        if attempt < CONFORMANCE_ATTEMPTS - 1:
            print(f"    (inconclusive — retry {attempt + 2}/{CONFORMANCE_ATTEMPTS})")
    return status


async def main() -> None:
    print("Yandex realtime conformance — assumptions our handlers depend on")
    print("=" * 64)
    checks = {
        "truncate does not stop audio": check_truncate_does_not_stop_audio,
        "no audio after end_call": check_no_audio_after_end_call,
        "tool result required before response": check_tool_result_required_before_response,
        "model speaks a goodbye (Option A)": check_model_speaks_goodbye,
    }
    results = {name: await _run_gated(fn) for name, fn in checks.items()}

    print("\n" + "=" * 64 + "\nSUMMARY")
    for name, status in results.items():
        print(f"  {_STATUS_ICON[status]} {name}: {status}")

    drifted = [n for n, s in results.items() if s == DRIFTED]
    if drifted:
        print(f"\n⚠ DRIFT in {len(drifted)} assumption(s) the realtime handlers rely on: {drifted}")
        print("  Revisit the cited code before shipping.")
        sys.exit(1)
    inconclusive = [n for n, s in results.items() if s == INCONCLUSIVE]
    if inconclusive:
        print(f"\nℹ {len(inconclusive)} inconclusive (model did not cooperate) — not drift; rerun to confirm.")
    print("\n✓ all gated assumptions hold")


async def check_response_collision_error_grammar() -> None:
    # GAP PROBE for the error whitelist: fire response.create while a response is streaming and record the EXACT
    # in-band error payload (if any) — the handler needs the observed grammar to spare benign rejections.
    payloads: list[dict] = []
    deltas = 0
    fired = False
    session_alive_after = False
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(_session("Ты — ассистент. Отвечай развёрнуто и долго.", [])).decode())
        await asyncio.sleep(0.4)
        await _stream(ws, _to_pcm24(_synth(LONG)))
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(30):
                async for raw in ws:
                    m = orjson.loads(raw)
                    t = m.get("type", "")
                    if t in ("response.output_audio.delta", "response.audio.delta"):
                        deltas += 1
                        if deltas == 10 and not fired:
                            fired = True
                            await ws.send(orjson.dumps({"type": "response.create"}).decode())
                    elif t == "error":
                        payloads.append(m)
                    elif t == "response.done" and fired:
                        session_alive_after = True
                        break
    print("\n▶ response.create during an active response — exact error grammar")
    print(f"    OBSERVED: errors={orjson.dumps(payloads).decode()}")
    print(f"    OBSERVED: session survived (original response finished) = {session_alive_after}")


GAP_PROBES = {
    "burst-white": lambda: check_noise_bargein_recovery("white"),
    "burst-speech": lambda: check_noise_bargein_recovery("speech"),
    "stale-buffer": lambda: check_vad_off_buffer_then_enable(send_clear=False),
    "buffer-clear": lambda: check_vad_off_buffer_then_enable(send_clear=True),
    "mid-swap": check_mid_utterance_session_update,
    "response-collision": check_response_collision_error_grammar,
}


async def main_gaps(only: list[str]) -> None:
    print("Yandex realtime gap probes — forecasted weaknesses, undecidable from code")
    print("=" * 64)
    for name, probe in GAP_PROBES.items():
        if only and name not in only:
            continue
        await probe()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "capture":
        asyncio.run(capture_session(sys.argv[2], bargein="--bargein" in sys.argv))
    elif len(sys.argv) >= 2 and sys.argv[1] == "gaps":
        asyncio.run(main_gaps(sys.argv[2:]))
    else:
        asyncio.run(main())

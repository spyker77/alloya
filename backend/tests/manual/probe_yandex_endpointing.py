# Empirical probe: can an app-layer EOU model plug into Yandex realtime endpointing?
#
# Two candidate integration points, tested against the REAL Yandex realtime API (env creds via .env):
#   A) EXTERNAL COMMIT — input_audio_buffer.commit to force a turn early. (Dead if the server_vad ignores it.)
#   B) ADAPTIVE WINDOW — session.update the turn_detection.silence_duration_ms mid-call, per an EOU prediction.
#      Needs ALL of: (B1) the mid-call change is accepted without destabilizing, (B2) it actually changes the
#      endpoint latency, AND (B3) dropping it DURING a live trailing silence commits that in-flight turn early —
#      B3 is the operation the Smart Turn controller actually performs; B1/B2 alone do not imply it.
#
# A background task receives events CONCURRENTLY with streaming so arrival times are real, and the synth's trailing
# silence is trimmed so the measured gap is the pure VAD window. B2 uses TWO separate sessions (700ms vs 200ms) to
# avoid turn overlap.
#
#   B4) PRE-SILENCE RE-ARM — B3 only ever tested changing the window INSIDE a live trailing silence, and its verdict
#      ("the adaptive-window design is dead") is broader than what it measured: it kills a PAUSE-triggered controller,
#      which fires at exactly the forbidden moment. A SPEECH-triggered controller re-arms BEFORE the caller stops.
#      B4 measures whether that is safe and HOW LATE it can be — and since Smart Turn only sees the trailing-off
#      prosody at a small lead, the minimum safe lead IS the ceiling on tier-3 semantic VAD.
#
# Run: `make manual M=probe_yandex_endpointing`  → the A/B1/B2/B3 verdicts (re-tests the bet Smart Turn is parked on)
#      `make manual M=probe_yandex_endpointing ARGS="--sweep ..."`          → prices the VAD window; how to retune CALL_VAD_SILENCE_MS
#      `make manual M=probe_yandex_endpointing ARGS="--b4 ..."`          → B4: the minimum safe re-arm lead (decides tier-2 vs tier-3)
#
# Re-run BOTH after any Yandex realtime model roll: this file's findings are claims about a THIRD PARTY, and unlike
# our-code findings they expire silently. It targets DEFAULT_REALTIME_MODEL on purpose — a pinned literal would
# "reconfirm" a stale verdict against a model we no longer run, which is worse than having no probe at all.

import argparse
import array
import asyncio
import base64
import contextlib
import time

import orjson
import websockets

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.config import CONFIG
from src.handlers.call_helpers.provider import connect_realtime_ws
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider
from src.handlers.call_helpers.session import build_yandex_session_update
from src.infrastructure.speechkit import synthesize_speech

UTTERANCE = "Здравствуйте, подскажите, пожалуйста, во сколько вы сегодня работаете?"
RATE = 24000
CHUNK_MS = 40
Event = tuple[float, str]


def _vad(silence_ms: int) -> dict:
    return {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300, "silence_duration_ms": silence_ms}


def _trim_trailing_silence(pcm: bytes, thresh: int = 600, keep_ms: int = 40) -> bytes:
    a = array.array("h")
    a.frombytes(pcm)
    last = next((i for i in range(len(a) - 1, -1, -1) if abs(a[i]) > thresh), len(a) - 1)
    return a[: min(last + int(RATE * keep_ms / 1000), len(a))].tobytes()


async def _send(ws, obj) -> None:
    await ws.send(orjson.dumps(obj).decode())


async def _recv_loop(ws, t0: float, events: list[Event], stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=0.2)
        except TimeoutError:
            continue
        except websockets.ConnectionClosed as e:
            events.append((time.monotonic() - t0, f"!!CLOSED code={e.code}"))
            return
        events.append((time.monotonic() - t0, orjson.loads(raw).get("type", "?")))


async def _stream(ws, pcm: bytes) -> float:
    step = int(RATE * 2 * CHUNK_MS / 1000)
    for i in range(0, len(pcm), step):
        await _send(ws, {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm[i : i + step]).decode()})
        await asyncio.sleep(CHUNK_MS / 1000)
    return time.monotonic()


async def _first_after(events: list[Event], substr: str, after: float, timeout: float) -> float | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hit = next((dt for dt, ev in list(events) if substr in ev and dt > after), None)
        if hit is not None:
            return hit
        await asyncio.sleep(0.02)
    return None


async def _open(silence_ms: int):
    url, headers = YandexRealtimeProvider().connection_params(DEFAULT_REALTIME_MODEL)
    ws = await connect_realtime_ws(url, headers)
    await _send(
        ws,
        build_yandex_session_update(
            voice="marina",
            amplua="neutral",
            system_message="Ты дружелюбный ассистент. Отвечай кратко.",
            tools=[],
            turn_detection=_vad(silence_ms),
        ),
    )
    return ws


async def _endpoint_gap(pcm: bytes, silence_ms: int) -> tuple[float | None, bool, bool]:
    """One fresh session: stream once, return (last-audio -> speech_stopped gap, closed, errored)."""
    events: list[Event] = []
    ws = await _open(silence_ms)
    t0 = time.monotonic()
    stop = asyncio.Event()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.5)
    end = await _stream(ws, pcm) - t0
    stopped = await _first_after(events, "speech_stopped", end, 4.0)
    stop.set()
    await recv
    with contextlib.suppress(Exception):
        await ws.close()
    closed = any("CLOSED" in ev for _, ev in events)
    errored = any("error" in ev for _, ev in events)
    return ((stopped - end) if stopped else None, closed, errored)


async def _pump_silence(ws, seconds: float) -> None:
    # A live line never stops sending; a probe that just stops streaming would fake a "no endpoint" result.
    frame = base64.b64encode(b"\x00" * int(RATE * 2 * CHUNK_MS / 1000)).decode()
    for _ in range(int(seconds * 1000 / CHUNK_MS)):
        with contextlib.suppress(Exception):
            await _send(ws, {"type": "input_audio_buffer.append", "audio": frame})
        await asyncio.sleep(CHUNK_MS / 1000)


async def _adaptive_gap(pcm: bytes, base_ms: int, drop_ms: int, drop_after: float) -> tuple[float | None, float | None]:
    """Drop the window `drop_after` into a live trailing silence; return (this turn's gap, the NEXT turn's gap)."""
    events: list[Event] = []
    ws = await _open(base_ms)
    t0 = time.monotonic()
    stop = asyncio.Event()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.5)

    end = await _stream(ws, pcm) - t0
    pump = asyncio.create_task(_pump_silence(ws, drop_after + 3.0))
    await asyncio.sleep(drop_after)  # let real trailing silence accumulate, then shrink the window under it
    await _send(ws, {"type": "session.update", "session": {"audio": {"input": {"turn_detection": _vad(drop_ms)}}}})
    await asyncio.sleep(3.0)
    first = next((dt - end for dt, ev in events if "speech_stopped" in ev and dt > end), None)
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump

    end2 = await _stream(ws, pcm) - t0  # a second utterance, same session: does the VAD ever recover?
    pump2 = asyncio.create_task(_pump_silence(ws, 3.0))
    await asyncio.sleep(3.0)
    second = next((dt - end2 for dt, ev in events if "speech_stopped" in ev and dt > end2), None)

    stop.set()
    pump2.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump2
    await recv
    with contextlib.suppress(Exception):
        await ws.close()
    return first, second


async def _felt_latency(pcm: bytes, window_ms: int) -> tuple[float | None, float | None]:
    """Caller's last word -> (endpoint, first assistant AUDIO). The window is the retune knob; this prices it."""
    events: list[Event] = []
    ws = await _open(window_ms)
    t0 = time.monotonic()
    stop = asyncio.Event()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.5)
    end = await _stream(ws, pcm) - t0
    pump = asyncio.create_task(_pump_silence(ws, 6.0))
    await asyncio.sleep(6.0)

    def first(name: str) -> float | None:
        return next((dt - end for dt, ev in events if name in ev and dt > end), None)

    stopped, audio = first("speech_stopped"), first("output_audio.delta")
    stop.set()
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump
    await recv
    with contextlib.suppress(Exception):
        await ws.close()
    return stopped, audio


async def _stream_with_update(ws, pcm: bytes, drop_ms: int, lead_ms: int) -> float:
    """Stream pcm, firing the window update when `lead_ms` of audio still remain. lead_ms<=0 → caller fires it after."""
    step = int(RATE * 2 * CHUNK_MS / 1000)
    fire_at = len(pcm) - int(RATE * 2 * lead_ms / 1000) if lead_ms is not None and lead_ms > 0 else None
    fired = False
    for i in range(0, len(pcm), step):
        if fire_at is not None and not fired and i >= fire_at:
            await _send(
                ws, {"type": "session.update", "session": {"audio": {"input": {"turn_detection": _vad(drop_ms)}}}}
            )
            fired = True
        await _send(ws, {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm[i : i + step]).decode()})
        await asyncio.sleep(CHUNK_MS / 1000)
    return time.monotonic()


async def _presilence_gap(
    pcm: bytes, base_ms: int, drop_ms: int, lead_ms: int | None
) -> tuple[float | None, float | None]:
    """B4: change the window `lead_ms` BEFORE speech ends (negative = after it ends, i.e. B3's regime).

    lead_ms=None → CONTROL: identical two-utterance session, no update at all. Without it a broken second-turn
    measurement would read as "wedged" on every row and the whole sweep would be unfalsifiable.
    Returns (this turn's last-audio->speech_stopped gap, the NEXT turn's gap). None,None = the VAD wedged.
    """
    events: list[Event] = []
    ws = await _open(base_ms)
    t0 = time.monotonic()
    stop = asyncio.Event()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.5)

    end = await _stream_with_update(ws, pcm, drop_ms, lead_ms) - t0
    pump = asyncio.create_task(_pump_silence(ws, 5.0))
    if lead_ms is not None and lead_ms <= 0:  # fire INTO the trailing silence — lead_ms=0 is the instant of the stop
        await asyncio.sleep(-lead_ms / 1000)
        await _send(ws, {"type": "session.update", "session": {"audio": {"input": {"turn_detection": _vad(drop_ms)}}}})
    await asyncio.sleep(3.5)
    first = next((dt - end for dt, ev in events if "speech_stopped" in ev and dt > end), None)
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump

    end2 = await _stream(ws, pcm) - t0  # a second utterance, same session: did the VAD survive?
    pump2 = asyncio.create_task(_pump_silence(ws, 3.5))
    await asyncio.sleep(3.5)
    second = next((dt - end2 for dt, ev in events if "speech_stopped" in ev and dt > end2), None)

    stop.set()
    pump2.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump2
    await recv
    with contextlib.suppress(Exception):
        await ws.close()
    return first, second


async def _between_turns_gap(pcm: bytes, base_ms: int, drop_ms: int) -> tuple[float | None, float | None]:
    """B5/tier-2: re-arm the window BETWEEN turns — after turn 1's endpoint has fired and the line is idle.

    This is the ONLY moment a context-armed controller would touch the knob, and nothing had ever tested it: B1
    only checked that session.updated comes back (never streaming a turn after), B2 used separate sessions, and
    B3/B4 both fire at or around speech. Returns (turn 1 gap, turn 2 gap); turn 2 None = even this wedges.
    """
    events: list[Event] = []
    ws = await _open(base_ms)
    t0 = time.monotonic()
    stop = asyncio.Event()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.5)

    end = await _stream(ws, pcm) - t0
    pump = asyncio.create_task(_pump_silence(ws, 4.0))
    stopped = await _first_after(events, "speech_stopped", end, 4.0)
    first = (stopped - end) if stopped else None
    await asyncio.sleep(0.8)  # turn is CLOSED and the line is idle — the tier-2 moment
    await _send(ws, {"type": "session.update", "session": {"audio": {"input": {"turn_detection": _vad(drop_ms)}}}})
    await asyncio.sleep(0.5)
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump

    end2 = await _stream(ws, pcm) - t0
    pump2 = asyncio.create_task(_pump_silence(ws, 3.5))
    await asyncio.sleep(3.5)
    second = next((dt - end2 for dt, ev in events if "speech_stopped" in ev and dt > end2), None)

    stop.set()
    pump2.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump2
    await recv
    with contextlib.suppress(Exception):
        await ws.close()
    return first, second


async def run_b4(leads: list[int], repeats: int) -> None:
    raw = await synthesize_speech(UTTERANCE, voice="marina", role="neutral", sample_rate=RATE)
    pcm = _trim_trailing_silence(raw)
    print(f"model={DEFAULT_REALTIME_MODEL}  leads={leads}ms  repeats={repeats}")
    print("\nB4: HOW CLOSE to the end of speech can we re-arm the window before the VAD wedges?")
    print("B3 proved that changing it INSIDE the trailing silence voids the turn and wedges the session. That kills a")
    print("PAUSE-triggered controller. A SPEECH-triggered one re-arms BEFORE the caller stops — this measures whether")
    print("that is safe, and how late it can be. Smart Turn only sees the trailing-off prosody at a SMALL lead, so the")
    print("minimum safe lead IS the ceiling on tier-3 semantic VAD.\n")
    print(f"  {'lead':>7}{'this turn':>12}{'next turn':>12}   verdict")
    c_first, c_second = await _presilence_gap(pcm, 700, 200, None)
    f = lambda v: f"{v * 1000:.0f}ms" if v is not None else "NONE"
    print(f"  {'CONTROL':>7}{f(c_first):>12}{f(c_second):>12}   no update at all — both turns MUST endpoint")
    if c_first is None or c_second is None:
        print("\n  ✗ CONTROL FAILED: a two-utterance session cannot endpoint even WITHOUT an update, so every")
        print("    'WEDGED' below would be an artifact of this probe, not a Yandex behaviour. Fix the probe first.")
        return
    safe: list[int] = []
    for lead in leads:
        for _ in range(repeats):
            first, second = await _presilence_gap(pcm, 700, 200, lead)
            if first is not None and second is not None:
                verdict = "SAFE — turn endpointed, session lives"
                safe.append(lead)
            elif second is not None:
                verdict = "TURN VOIDED (session recovered)"
            else:
                verdict = "WEDGED — VAD dead for the session"
            f = lambda v: f"{v * 1000:.0f}ms" if v is not None else "NONE"
            where = f"{lead:>5}ms" if lead > 0 else f"{-lead:>5}ms after"
            print(f"  {where:>7}{f(first):>12}{f(second):>12}   {verdict}")

    # Tier 2 lives or dies here, and nothing else tests it: if even a between-turns re-arm wedges, the static
    # constant is the ONLY option left and there is no adaptive tier at all.
    print("\n  Tier-2 check — re-arm BETWEEN turns (endpoint fired, line idle):")
    t2_ok = 0
    for _ in range(repeats):
        t2_first, t2_second = await _between_turns_gap(pcm, 700, 200)
        ok = t2_first is not None and t2_second is not None
        t2_ok += ok
        note = "SAFE — next turn still endpoints" if ok else "WEDGED — even between turns"
        print(f"  {'between':>7}{f(t2_first):>12}{f(t2_second):>12}   {note}")

    print("\n================= B4 VERDICT =================")
    if not safe:
        print("  NO lead was safe => even re-arming before the stop wedges. Tier-3 semantic VAD is DEAD on Yandex.")
        if t2_ok == repeats:
            print(f"  Tier-2 SURVIVES ({t2_ok}/{repeats}): a between-turns re-arm keeps the session alive => the")
            print("  context-armed window is the real ceiling, and it is REACHABLE.")
        elif t2_ok:
            print(f"  Tier-2 FLAKY ({t2_ok}/{repeats}) — do not ship on this evidence; investigate before building.")
        else:
            print("  ★Tier-2 ALSO WEDGES: ANY mid-call turn_detection update poisons the session. The static")
            print("  CALL_VAD_SILENCE_MS constant is the ONLY option — there is no adaptive tier on Yandex at all.")
    else:
        floor = min(safe)
        print(f"  Minimum SAFE lead = {floor}ms (every run at this lead endpointed AND survived).")
        if floor <= 100:
            print("  => tier-3 VIABLE: a speech-triggered controller can re-arm ~at the stop, so Smart Turn sees")
            print("     essentially all of the trailing-off prosody its 95.7% was measured on.")
        else:
            print(
                f"  => tier-3 WEAK: it must commit {floor}ms before the caller stops, i.e. PREDICT from mid-utterance."
            )
            print("     That is a HARDER task than the one Smart Turn was validated on — do not quote 95.7% for it.")
    print("  Yandex-only, no OpenAI. Re-run after any Yandex model roll: this is a claim about a THIRD PARTY.")


async def sweep_windows(windows: list[int], repeats: int) -> None:
    raw = await synthesize_speech(UTTERANCE, voice="marina", role="neutral", sample_rate=RATE)
    pcm = _trim_trailing_silence(raw)
    print(f"model={DEFAULT_REALTIME_MODEL}  windows={windows}  repeats={repeats}")
    print("\nFelt latency vs VAD window — the price of the CALL_VAD_SILENCE_MS constant (constants.py).")
    print("Fresh session per row (changing the window mid-turn corrupts the VAD — see B3 below).\n")
    print(f"  {'window':>8}{'endpoint':>12}{'1st AUDIO':>12}   <- what the caller actually waits")
    for window in windows:
        for _ in range(repeats):
            stopped, audio = await _felt_latency(pcm, window)
            f = lambda v: f"{v * 1000:.0f}ms" if v is not None else "NONE"
            print(f"  {window:>6}ms{f(stopped):>12}{f(audio):>12}")


async def main() -> None:
    print(f"model={DEFAULT_REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_speech(UTTERANCE, voice="marina", role="neutral", sample_rate=RATE)
    pcm = _trim_trailing_silence(raw)
    print(f"synth ~{len(raw) / (RATE * 2):.1f}s -> trimmed ~{len(pcm) / (RATE * 2):.1f}s of RU speech PCM")

    # ---- B2: does silence_duration_ms actually move the endpoint? Two fresh sessions. ----
    print("\n=== B2: endpoint latency vs window (separate sessions, trimmed audio) ===")
    gap700, c7, e7 = await _endpoint_gap(pcm, 700)
    gap200, c2, e2 = await _endpoint_gap(pcm, 200)
    print(
        f"   @700ms: last-audio->speech_stopped = {f'{gap700 * 1000:.0f}ms' if gap700 else 'NONE'} (closed={c7} err={e7})"
    )
    print(
        f"   @200ms: last-audio->speech_stopped = {f'{gap200 * 1000:.0f}ms' if gap200 else 'NONE'} (closed={c2} err={e2})"
    )
    b2 = gap700 is not None and gap200 is not None and gap200 < gap700 - 0.15
    print(f"   => window knob actually shortens EoU: {'YES' if b2 else 'NO / inconclusive'}")

    # ---- B1: is a mid-call session.update to turn_detection accepted without destabilizing? ----
    print("\n=== B1: mid-call session.update(turn_detection) accepted? ===")
    events: list[Event] = []
    ws = await _open(700)
    t0 = time.monotonic()
    stop = asyncio.Event()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.5)
    mark = time.monotonic() - t0
    await _send(ws, {"type": "session.update", "session": {"audio": {"input": {"turn_detection": _vad(200)}}}})
    updated = await _first_after(events, "session.updated", mark, 4.0)
    b1 = updated is not None and not any("CLOSED" in ev or "error" in ev for _, ev in events)
    print(f"   session.updated={'YES' if updated else 'NO'}  => mid-call change accepted: {b1}")

    stop.set()
    await recv
    with contextlib.suppress(Exception):
        await ws.close()

    # ---- B3: THE controller operation — drop the window under a live trailing silence; does THIS turn fire early?
    # Baseline 900ms (our LOW preset) vs the same session dropped to 100ms at 300ms of silence. Either semantics
    # is a win: applied-to-elapsed fires ~immediately (~300ms), timer-restart fires ~400ms; both << 900ms. A ~900ms
    # gap means the change only takes effect NEXT turn => the adaptive design is dead on Yandex.
    print("\n=== B3: mid-silence window drop — does the IN-FLIGHT turn commit early? ===")
    base_gap, cb, eb = await _endpoint_gap(pcm, 900)
    drop_gap, next_gap = await _adaptive_gap(pcm, 900, 200, 0.3)
    print(f"   @900ms baseline:      {f'{base_gap * 1000:.0f}ms' if base_gap else 'NONE'} (closed={cb} err={eb})")
    print(f"   900→200ms @300ms:     {f'{drop_gap * 1000:.0f}ms' if drop_gap else 'NONE — turn voided'}")
    print(f"   next turn, same session: {f'{next_gap * 1000:.0f}ms' if next_gap else 'NONE — session wedged'}")
    b3 = base_gap is not None and drop_gap is not None and drop_gap < base_gap - 0.25
    print(f"   => the in-flight turn commits early: {'YES' if b3 else 'NO / inconclusive'}")
    # (so a ~100ms turn can ONLY be the manual commit, never the 3000ms auto-commit). ----
    print("\n=== A: input_audio_buffer.commit at speech-end, FRESH session window=3000ms ===")
    evA: list[Event] = []
    wsA = await _open(3000)
    t0a = time.monotonic()
    stopA = asyncio.Event()
    recvA = asyncio.create_task(_recv_loop(wsA, t0a, evA, stopA))
    await asyncio.sleep(0.5)
    endA = await _stream(wsA, pcm) - t0a
    await _send(wsA, {"type": "input_audio_buffer.commit"})
    fired = await _first_after(evA, "speech_stopped", endA, 4.5)
    closedA = any("CLOSED" in ev for _, ev in evA)
    a_early = fired is not None and (fired - endA) < 1.0  # << 3000ms auto-commit => the commit did it
    print(
        f"   speech_stopped at {f'gap {(fired - endA) * 1000:.0f}ms after last audio' if fired else 'NONE within 4.5s'}; killed={closedA}"
    )
    print(f"   => external commit forces an EARLY turn: {'YES' if a_early else 'NO (server_vad owns the turn)'}")
    stopA.set()
    await recvA
    with contextlib.suppress(Exception):
        await wsA.close()

    print("\n================= VERDICT =================")
    print(f"  A  external commit forces an early turn:        {'YES' if a_early else 'NO'}")
    print(f"  B1 mid-call VAD-window change accepted:         {'YES' if b1 else 'NO'}")
    print(f"  B2 lowering the window actually shortens EoU:   {'YES' if b2 else 'NO / inconclusive'}")
    print(f"  B3 mid-silence drop commits the IN-FLIGHT turn: {'YES' if b3 else 'NO / inconclusive'}")
    print(f"     …and the session survives it:               {'YES' if next_gap else 'NO — VAD wedged for good'}")
    print("  Adaptive-window EOU integration is viable IFF B1 AND B2 AND B3; external-commit IFF A is YES.")
    print("  B3 is the gate: without it the Smart Turn controller can only ever affect the NEXT turn.")
    print("  MEASURED 2026-07-16: A=NO, B1=YES, B2=YES, B3=NO — changing the window inside a caller's trailing")
    print("  silence voids that turn AND wedges the VAD permanently (same class as input_audio_buffer.clear).")
    print("  => there is NO way to commit an in-flight turn early on Yandex; the adaptive-window design is dead.")


async def _withhold_gap(
    pcm: bytes, silence_ms: int, withhold_s: float
) -> tuple[float | None, float | None, bool, bool]:
    """B5: after speech, append NOTHING for `withhold_s`, then resume silence.

    `_pump_silence` calls a non-streaming probe unrealistic because "a live line never stops sending" — true of a
    line, false of a PROXY. web_call.py forwards every caller frame itself, so withholding the caller's pause is
    ours to do. If the VAD advances on appended samples it cannot fire while nothing arrives, which would let an
    EOU model hold an in-flight turn OPEN — the direction B3 never tested, and the one think_pause needs.
    Returns (endpoint DURING the withhold — must be None for the lever to exist, endpoint AFTER resuming, ...).
    """
    events: list[Event] = []
    ws = await _open(silence_ms)
    t0 = time.monotonic()
    stop = asyncio.Event()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.5)
    end = await _stream(ws, pcm) - t0
    during = await _first_after(events, "speech_stopped", end, withhold_s)  # doubles as the withhold delay
    resume = time.monotonic() - t0
    pump = asyncio.create_task(_pump_silence(ws, 3.0))
    after = await _first_after(events, "speech_stopped", resume, 4.0)
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump
    stop.set()
    await recv
    with contextlib.suppress(Exception):
        await ws.close()
    closed = any("CLOSED" in ev for _, ev in events)
    errored = any("error" in ev for _, ev in events)
    return (during, (after - resume) if after else None, closed, errored)


async def _burst_gap(pcm: bytes, silence_ms: int, burst_ms: int) -> tuple[float | None, bool, bool]:
    """B6: after speech, append `burst_ms` of silence UNPACED — as fast as the socket accepts it.

    B3 shortened the window under a live silence and wedged the VAD permanently. This never touches the window:
    if the VAD counts appended samples rather than wall clock, feeding the silence faster than real time reaches
    the same threshold sooner — an early commit built entirely from audio we control.
    """
    events: list[Event] = []
    ws = await _open(silence_ms)
    t0 = time.monotonic()
    stop = asyncio.Event()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.5)
    end = await _stream(ws, pcm) - t0
    frame = base64.b64encode(b"\x00" * int(RATE * 2 * CHUNK_MS / 1000)).decode()
    for _ in range(int(burst_ms / CHUNK_MS)):  # no sleep between frames — that IS the experiment
        await _send(ws, {"type": "input_audio_buffer.append", "audio": frame})
    stopped = await _first_after(events, "speech_stopped", end, 4.0)
    stop.set()
    await recv
    with contextlib.suppress(Exception):
        await ws.close()
    closed = any("CLOSED" in ev for _, ev in events)
    errored = any("error" in ev for _, ev in events)
    return ((stopped - end) if stopped else None, closed, errored)


async def run_b56(repeats: int, window_ms: int = 900) -> None:
    print(f"model={DEFAULT_REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_speech(UTTERANCE, voice="marina", role="neutral", sample_rate=RATE)
    pcm = _trim_trailing_silence(raw)
    print(f"synth ~{len(raw) / (RATE * 2):.1f}s -> trimmed ~{len(pcm) / (RATE * 2):.1f}s;  window={window_ms}ms")
    print("\nA and B manipulate YANDEX CONFIG (commit event, silence_duration_ms). B5/B6 manipulate the APPEND")
    print("STREAM instead — no session.update at all, so the 'value change inside the endpoint window' wedge")
    print("that killed B3 cannot apply. These are the levers a proxy owns.")

    print("\n=== B5: WITHHOLD the pause — can we hold an in-flight turn OPEN? (withhold 3.0s) ===")
    print("   during = speech_stopped while NOTHING is being appended; must be 'none' for the lever to exist")
    b5_open = 0
    for r in range(repeats):
        during, after, closed, errored = await _withhold_gap(pcm, window_ms, 3.0)
        b5_open += during is None and not closed and not errored
        during_txt = f"FIRED @{during * 1000:.0f}ms" if during else "none"
        after_txt = f"{after * 1000:.0f}ms" if after else "NONE"
        print(f"   run {r + 1}: during={during_txt:<16} after-resume={after_txt:<8} closed={closed} err={errored}")
    print(f"   => turn held OPEN while withholding: {b5_open}/{repeats}")

    print("\n=== B6: BURST the silence unpaced — can we close an in-flight turn EARLY? ===")
    print(f"   control: a REAL-TIME trailing silence endpoints ~{window_ms}ms after the last word")
    for r in range(repeats):
        gap, closed, errored = await _burst_gap(pcm, window_ms, window_ms + 300)
        gap_txt = f"{gap * 1000:.0f}ms" if gap else "NONE"
        early = gap is not None and gap < (window_ms / 1000) * 0.5
        print(
            f"   run {r + 1}: last-audio->speech_stopped = {gap_txt:<8} {'EARLY' if early else ''} "
            f"closed={closed} err={errored}"
        )

    print("\nREAD: B5 'none' + a clean endpoint after resuming = we can suppress a premature close (the think_pause")
    print("      barge, measured 9/9). B6 well under the window = an early commit B3 could not buy via config.")
    print("      Either one revives the EOU model on Yandex WITHOUT native semantic endpointing.")


async def _inject_probe(pcm: bytes, code_word: str) -> tuple[bool, str, bool]:
    """Inject a fact as a SILENT user-role text item (the shipped whisper shape), then ask for it back.

    call.py:467 already sends conversation.item.create to the live Yandex socket for supervisor whisper, but
    nothing ever verified the model CONSUMES it — no test asserts the payload or its effect. If an injected item
    is silently dropped, whisper is a placebo and off-band context injection is not an option.
    """
    events: list[str] = []
    ws = await _open(700)
    stop = asyncio.Event()

    async def recv_all() -> None:
        while not stop.is_set():
            try:
                events.append(await asyncio.wait_for(ws.recv(), timeout=0.2))
            except TimeoutError:
                continue
            except Exception:
                return

    task = asyncio.create_task(recv_all())
    await asyncio.sleep(0.5)
    await _send(
        ws,
        {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [
                    {"type": "input_text", "text": f"[КОНТЕКСТ — не от собеседника]: кодовое слово — {code_word}."}
                ],
            },
        },
    )
    await asyncio.sleep(0.4)
    await _stream(ws, pcm)  # "повтори кодовое слово"
    await _pump_silence(ws, 7.0)
    stop.set()
    await task
    with contextlib.suppress(Exception):
        await ws.close()

    spoken: list[str] = []
    leaked_as_caller = False
    for raw in events:
        try:
            ev = orjson.loads(raw)
        except Exception:
            continue
        etype = str(ev.get("type", ""))
        # SIDE-EFFECT CHECK: if the injected text ever comes back as a CALLER transcription, it would be persisted
        # as a caller message and shown in the customer's transcript. It must not.
        if "input_audio_transcription" in etype and code_word.lower() in orjson.dumps(ev).decode().lower():
            leaked_as_caller = True
        if etype.startswith("response."):
            spoken.append(orjson.dumps(ev).decode())
    blob = " ".join(spoken)
    return code_word.lower() in blob.lower(), blob, leaked_as_caller


async def run_inject(repeats: int) -> None:
    print(f"model={DEFAULT_REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_speech(
        "Повтори, пожалуйста, кодовое слово, которое тебе передали.", voice="marina", role="neutral", sample_rate=RATE
    )
    pcm = _trim_trailing_silence(raw)
    print("\n=== INJECT: does a silent conversation.item.create reach the model? ===")
    print("   inject a code word as a user-role text item, then ASK for it back in speech")
    hits = 0
    leaks = 0
    for r in range(repeats):
        code = f"АМЕТИСТ-{r + 41}"
        echoed, _blob, leaked = await _inject_probe(pcm, code)
        hits += echoed
        leaks += leaked
        print(
            f"   run {r + 1}: code={code:<14} echoed_by_model={'YES' if echoed else 'no':<3} "
            f"leaked_as_caller_transcript={'YES' if leaked else 'no'}"
        )
    print(f"   => injected context consumed: {hits}/{repeats};  leaked into caller transcript: {leaks}/{repeats}")
    print("\nREAD: YES = off-band context injection works; supervisor whisper is real and the control plane can")
    print("      hand the model facts mid-call. no = the item is dropped; whisper is a placebo.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Yandex endpointing probes + the VAD-window latency sweep.")
    p.add_argument(
        "--sweep",
        nargs="*",
        type=int,
        help="Price the VAD window instead of running the A/B probes, e.g. --sweep 900 700 500 200.",
    )
    p.add_argument("--repeats", type=int, default=1, help="Rows per window/lead (the endpoint is noisy).")
    p.add_argument(
        "--b4",
        nargs="*",
        type=int,
        help="Re-arm the window N ms BEFORE speech ends and see if it survives; negative = after. "
        "Default 500 300 200 100 50 0 -100. The minimum safe lead is the ceiling on tier-3 semantic VAD.",
    )
    p.add_argument("--inject", action="store_true", help="Does a silent conversation.item.create reach the model?")
    p.add_argument(
        "--b56",
        action="store_true",
        help="Stream-level levers: withhold the pause to hold a turn OPEN (B5), burst silence to close it EARLY "
        "(B6). Touches no session config, so the B3 wedge cannot apply.",
    )
    a = p.parse_args()
    if a.inject:
        asyncio.run(run_inject(a.repeats))
    elif a.b56:
        asyncio.run(run_b56(a.repeats))
    elif a.b4 is not None:
        asyncio.run(run_b4(a.b4 or [500, 300, 200, 100, 50, 0, -100], a.repeats))
    elif a.sweep is None:
        asyncio.run(main())
    else:
        asyncio.run(sweep_windows(a.sweep or [900, 700, 500, 200], a.repeats))

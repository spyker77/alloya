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
#   C) MANUAL TURN-TAKING — turn_detection: null for the session's WHOLE life, and WE send commit + response.create.
#      Untested until now: probe A only showed commit is ignored while a server_vad owns the turn, and B3/B4 only
#      mutated the window mid-call. This is the one configuration where nothing on the server owns the endpoint.
#      It is scored on FOUR things, not one — the server has to honour turn_detection: null, every turn has to be
#      answered (turns 2+ catch the B3 wedge), replies must not come back clipped, AND commit-to-first-audio has to
#      actually beat the control. That last one is the point: B5 found Yandex endpointing is wall-clock, so the wait
#      may simply move to after the commit, in which case manual turns are reliable and still worth nothing.
#   D/E) BARGE-IN UNDER MANUAL TURNS — the question C's latency win depends on. Under turn_detection: null the
#      server no longer hears the caller during playback, so interrupting has to be rebuilt. `--cancel` shows the
#      obvious instrument is a trap: `response.cancel` returns a server-side NPE and closes the socket. `--bargein`
#      runs the gesture prod actually performs instead — `conversation.item.truncate` plus streaming the
#      interruption straight through — and it survives, because the appends only wedge a reply we already abandoned.
#
#
# Run: `make manual M=probe_yandex_endpointing`  → the A/B1/B2/B3 verdicts (re-tests the bet Smart Turn is parked on)
#      `make manual M=probe_yandex_endpointing ARGS="--sweep ..."`          → prices the VAD window; how to retune CALL_VAD_SILENCE_MS
#      `make manual M=probe_yandex_endpointing ARGS="--b4 ..."`          → B4: the minimum safe re-arm lead (decides tier-2 vs tier-3)
#      `make manual M=probe_yandex_endpointing ARGS="--manual"`        → C: does closing the turn ourselves remove the 900ms wait?
#      `make manual M=probe_yandex_endpointing ARGS="--bargein"`       → E: can the caller still interrupt (use this, not --cancel)
#      `make manual M=probe_yandex_endpointing ARGS="--cancel"`        → D: why response.cancel must never be sent from prod
#
# Re-run BOTH after any Yandex realtime model roll: this file's findings are claims about a THIRD PARTY, and unlike
# our-code findings they expire silently. It targets CONFIG.REALTIME_MODEL on purpose — a pinned literal would
# "reconfirm" a stale verdict against a model we no longer run, which is worse than having no probe at all.

import argparse
import array
import asyncio
import base64
import contextlib
import time

import orjson
import websockets

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.config import CONFIG
from src.handlers.call_helpers.constants import CALL_VAD_SILENCE_MS
from src.handlers.call_helpers.provider import connect_realtime_ws
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider
from src.handlers.call_helpers.response_output import RESPONSE_STATUS_INCOMPLETE, ends_mid_sentence
from src.handlers.call_helpers.session import build_yandex_session_update
from src.handlers.call_helpers.turn_engine import TruncateResponse, truncate_command
from src.infrastructure.speechkit import TTS_INJECTED_TIMEOUT_SECONDS, synthesize_injected_line
from src.utils.time_utils import utcnow

UTTERANCE = "Здравствуйте, подскажите, пожалуйста, во сколько вы сегодня работаете?"
RATE = 24000
CHUNK_MS = 40
Event = tuple[float, str, dict]
STALL_RETRY_MS = 1500  # a manual turn that has produced nothing by now is not merely slow; --stall-retry-ms tunes it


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
            events.append((time.monotonic() - t0, f"!!CLOSED code={e.code}", {}))
            return
        ev = orjson.loads(raw)
        events.append((time.monotonic() - t0, ev.get("type", "?"), ev))


async def _stream(ws, pcm: bytes) -> float:
    step = int(RATE * 2 * CHUNK_MS / 1000)
    for i in range(0, len(pcm), step):
        await _send(ws, {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm[i : i + step]).decode()})
        await asyncio.sleep(CHUNK_MS / 1000)
    return time.monotonic()


async def _first_after(events: list[Event], substr: str, after: float, timeout: float) -> float | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hit = next((dt for dt, ev, _ in list(events) if substr in ev and dt > after), None)
        if hit is not None:
            return hit
        await asyncio.sleep(0.02)
    return None


def _production_prompt() -> str:
    """The REAL assembled prompt, not a stand-in — a threshold tuned against a toy prompt is worthless
    if production's prompt moves first-audio latency. Tools are still omitted: file_search needs a live
    vector store, and prompt size is the dominant term."""
    return assemble_system_prompt(
        user_prompt=(
            "Ты — администратор стоматологической клиники «Практика» на Ленинском проспекте 45. "
            "Работаем ежедневно с 9:00 до 21:00. Записываем на приём, консультируем по услугам и ценам."
        ),
        has_knowledge_base=True,
        mode=PromptModeEnum.VOICE,
        voice="marina",
        team_members=[{"name": "Ольга", "specialty": "ортодонтия"}],
        now=utcnow(),
    )


async def _open(silence_ms: int | None, realistic: bool = False):
    """silence_ms=None opens the session with turn_detection: null for its WHOLE life —
    the state nobody measured before (B3/B4 only ever mutated it mid-call)."""
    url, headers = YandexRealtimeProvider().connection_params(CONFIG.REALTIME_MODEL)
    ws = await connect_realtime_ws(url, headers)
    await _send(
        ws,
        build_yandex_session_update(
            voice="marina",
            amplua="neutral",
            system_message=_production_prompt() if realistic else "Ты дружелюбный ассистент. Отвечай кратко.",
            tools=[],
            turn_detection=None if silence_ms is None else _vad(silence_ms),
            arm_turn_detection=True,
        ),
    )
    return ws


async def _endpoint_gap(pcm: bytes, silence_ms: int) -> tuple[float | None, bool, bool]:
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
    closed = any("CLOSED" in ev for _, ev, _ in events)
    errored = any("error" in ev for _, ev, _ in events)
    return ((stopped - end) if stopped else None, closed, errored)


async def _pump_silence(ws, seconds: float) -> None:
    frame = base64.b64encode(b"\x00" * int(RATE * 2 * CHUNK_MS / 1000)).decode()
    for _ in range(int(seconds * 1000 / CHUNK_MS)):
        with contextlib.suppress(Exception):
            await _send(ws, {"type": "input_audio_buffer.append", "audio": frame})
        await asyncio.sleep(CHUNK_MS / 1000)


async def _adaptive_gap(pcm: bytes, base_ms: int, drop_ms: int, drop_after: float) -> tuple[float | None, float | None]:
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
    first = next((dt - end for dt, ev, _ in events if "speech_stopped" in ev and dt > end), None)
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump

    end2 = await _stream(ws, pcm) - t0  # a second utterance, same session: does the VAD ever recover?
    pump2 = asyncio.create_task(_pump_silence(ws, 3.0))
    await asyncio.sleep(3.0)
    second = next((dt - end2 for dt, ev, _ in events if "speech_stopped" in ev and dt > end2), None)

    stop.set()
    pump2.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump2
    await recv
    with contextlib.suppress(Exception):
        await ws.close()
    return first, second


async def _felt_latency(pcm: bytes, window_ms: int) -> tuple[float | None, float | None]:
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
        return next((dt - end for dt, ev, _ in events if name in ev and dt > end), None)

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
    pcm: bytes,
    base_ms: int,
    drop_ms: int,
    lead_ms: int | None,
) -> tuple[float | None, float | None]:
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
    first = next((dt - end for dt, ev, _ in events if "speech_stopped" in ev and dt > end), None)
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump

    end2 = await _stream(ws, pcm) - t0  # a second utterance, same session: did the VAD survive?
    pump2 = asyncio.create_task(_pump_silence(ws, 3.5))
    await asyncio.sleep(3.5)
    second = next((dt - end2 for dt, ev, _ in events if "speech_stopped" in ev and dt > end2), None)

    stop.set()
    pump2.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump2
    await recv
    with contextlib.suppress(Exception):
        await ws.close()
    return first, second


async def _between_turns_gap(pcm: bytes, base_ms: int, drop_ms: int) -> tuple[float | None, float | None]:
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
    second = next((dt - end2 for dt, ev, _ in events if "speech_stopped" in ev and dt > end2), None)

    stop.set()
    pump2.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump2
    await recv
    with contextlib.suppress(Exception):
        await ws.close()
    return first, second


async def run_b4(leads: list[int], repeats: int) -> None:
    raw = await synthesize_injected_line(
        UTTERANCE,
        voice="marina",
        role="neutral",
        sample_rate=RATE,
        timeout=TTS_INJECTED_TIMEOUT_SECONDS,
    )
    pcm = _trim_trailing_silence(raw)
    print(f"model={CONFIG.REALTIME_MODEL}  leads={leads}ms  repeats={repeats}")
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
    raw = await synthesize_injected_line(
        UTTERANCE,
        voice="marina",
        role="neutral",
        sample_rate=RATE,
        timeout=TTS_INJECTED_TIMEOUT_SECONDS,
    )
    pcm = _trim_trailing_silence(raw)
    print(f"model={CONFIG.REALTIME_MODEL}  windows={windows}  repeats={repeats}")
    print("\nFelt latency vs VAD window — the price of the CALL_VAD_SILENCE_MS constant (constants.py).")
    print("Fresh session per row (changing the window mid-turn corrupts the VAD — see B3 below).\n")
    print(f"  {'window':>8}{'endpoint':>12}{'1st AUDIO':>12}   <- what the caller actually waits")
    for window in windows:
        for _ in range(repeats):
            stopped, audio = await _felt_latency(pcm, window)
            f = lambda v: f"{v * 1000:.0f}ms" if v is not None else "NONE"
            print(f"  {window:>6}ms{f(stopped):>12}{f(audio):>12}")


async def main() -> None:
    print(f"model={CONFIG.REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_injected_line(
        UTTERANCE,
        voice="marina",
        role="neutral",
        sample_rate=RATE,
        timeout=TTS_INJECTED_TIMEOUT_SECONDS,
    )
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
    b1 = updated is not None and not any("CLOSED" in ev or "error" in ev for _, ev, _ in events)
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
    closedA = any("CLOSED" in ev for _, ev, _ in evA)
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
    pcm: bytes,
    silence_ms: int,
    withhold_s: float,
) -> tuple[float | None, float | None, bool, bool]:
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
    closed = any("CLOSED" in ev for _, ev, _ in events)
    errored = any("error" in ev for _, ev, _ in events)
    return (during, (after - resume) if after else None, closed, errored)


async def _burst_gap(pcm: bytes, silence_ms: int, burst_ms: int) -> tuple[float | None, bool, bool]:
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
    closed = any("CLOSED" in ev for _, ev, _ in events)
    errored = any("error" in ev for _, ev, _ in events)
    return ((stopped - end) if stopped else None, closed, errored)


async def run_b56(repeats: int, window_ms: int = 900) -> None:
    print(f"model={CONFIG.REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_injected_line(
        UTTERANCE,
        voice="marina",
        role="neutral",
        sample_rate=RATE,
        timeout=TTS_INJECTED_TIMEOUT_SECONDS,
    )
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


def _spoken_text(events: list[Event], since: float) -> str:
    """The reply text, extracted exactly the way production does it (control_plane._cp_finish_response)."""
    said = []
    for dt, etype, payload in events:
        if dt <= since or etype != "response.done":
            continue
        for item in payload.get("response", {}).get("output") or []:
            for content in item.get("content") or []:
                if content.get("type") == "output_audio" and "transcript" in content:
                    said.append(content["transcript"])
                elif content.get("type") == "output_text" and "text" in content:
                    said.append(content["text"])
    return " ".join(t.strip() for t in said if t and t.strip())


def _incomplete(events: list[Event], since: float) -> bool:
    return any(
        payload.get("response", {}).get("status") == RESPONSE_STATUS_INCOMPLETE
        for dt, etype, payload in events
        if dt > since and etype == "response.done"
    )


def _completed_replies(events: list[Event], since: float) -> int:
    """How many replies this turn actually finished — matched by response id, not counted in a window.

    Counting `response.done` events after `since` conflates turns: a response the PREVIOUS turn left
    unfinished completes inside this one's window and reads as a second reply here. Only a done whose
    response was also created after `since` belongs to this turn.
    """
    mine = {
        payload.get("response", {}).get("id")
        for dt, etype, payload in events
        if dt > since and etype == "response.created"
    }
    return sum(
        1
        for dt, etype, payload in events
        if dt > since and etype == "response.done" and payload.get("response", {}).get("id") in mine
    )


async def _measure_reply(ws, events: list[Event], since: float, keep_mic_open: bool) -> dict:
    """Time and read the reply that follows `since`.

    keep_mic_open is NOT a knob — it is forced by the protocol. Under server_vad the mic never stops in a
    real call, and the server segments the stream itself. Under turn_detection: null there is no segmenter,
    so ANY input_audio_buffer.append while a response is in flight wedges that response permanently —
    measured 3/3 dead with appends, 3/3 alive without, for both digital silence and dither noise.
    """
    pump = asyncio.create_task(_pump_silence(ws, 20.0)) if keep_mic_open else None
    try:
        audio = await _first_after(events, "audio.delta", since, timeout=15.0)
        # Anchored to the audio, not to `since`: a reply still finishing from the previous turn reads as this one.
        done = await _first_after(events, "response.done", audio if audio is not None else since, timeout=15.0)
    finally:
        if pump is not None:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump
    text = _spoken_text(events, since)
    return {
        "first_audio": None if audio is None else audio - since,
        "done": None if done is None else done - since,
        "text": text,
        # Kept apart: the text-shape heuristic fires on every reply ending in an emoji, so ORing them hides regressions.
        "incomplete": _incomplete(events, since),
        "ends_mid_sentence": bool(text) and ends_mid_sentence(text),
        "started": await _first_after(events, "response.created", since, timeout=0.01) is not None,
        "errors": [orjson.dumps(p).decode()[:120] for dt, e, p in events if dt > since and e == "error"],
        # A turn that emits text but no audio is the known empty-text phenomenon, not a new failure
        # mode introduced by manual turn-taking. The two look identical unless you check for text.
        "text_only": audio is None and any(dt > since and "output_text" in e for dt, e, _ in events),
    }


async def _manual_turn(
    ws,
    pcm: bytes,
    events: list[Event],
    t0: float,
    retry_ms: int,
    await_commit: bool,
    anchor: str,
) -> dict:
    """WE close the turn: commit the buffer and ask for a response the instant the audio ends.

    With no server VAD left to rescue a turn we opened ourselves, a stalled response is silence on the
    call forever — so the arm measures the mitigation too: if nothing has come back by STALL_RETRY_MS,
    ask once more. Whether that rescues the turn is the difference between a bug and a blocker.
    """
    since = await _stream(ws, pcm) - t0
    await _send(ws, {"type": "input_audio_buffer.commit"})
    if await_commit:
        # Costs the LAZY ack (~2.2s) — the create is what forces the flush, so waiting for it is a trap.
        await _first_after(events, "input_audio_buffer.committed", since, timeout=3.0)
    await _send(ws, {"type": "response.create"})

    # A stall still emits response.created, so "created" is not itself the stall signal — but anchoring the
    # re-ask to it takes the commit-ack jitter out of the budget, which buys a tighter threshold for free.
    if anchor == "created":
        created = await _first_after(events, "response.created", since, timeout=3.0)
        base = created if created is not None else since
    else:
        base = since
    retried = await _first_after(events, "audio.delta", base, timeout=retry_ms / 1000) is None
    if retried:
        await _send(ws, {"type": "response.create"})
    row = await _measure_reply(ws, events, since, keep_mic_open=False)
    row["retried"] = retried
    row["replies"] = _completed_replies(events, since)
    return row


async def _vad_turn(
    ws,
    pcm: bytes,
    events: list[Event],
    t0: float,
    retry_ms: int,
    await_commit: bool,
    anchor: str,
) -> dict:
    """THE CONTROL: the server VAD closes the turn, so the wait carries its silence window."""
    since = await _stream(ws, pcm) - t0
    row = await _measure_reply(ws, events, since, keep_mic_open=True)
    row["retried"] = False
    row["replies"] = _completed_replies(events, since)
    return row


async def _run_session(
    pcm: bytes,
    silence_ms: int | None,
    turns: int,
    retry_ms: int,
    await_commit: bool,
    anchor: str = "commit",
    realistic: bool = False,
) -> tuple[list[dict], bool, bool]:
    """Several turns on ONE session — a wedge shows up as turn 2 or 3 going silent, not turn 1."""
    ws = await _open(silence_ms, realistic)
    events: list[Event] = []
    stop = asyncio.Event()
    t0 = time.monotonic()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.6)

    # Everything below is meaningless if the server substituted its own default, so read back what it echoed.
    echoed = next(
        (
            p.get("session", {}).get("audio", {}).get("input", {}).get("turn_detection")
            for _, e, p in events
            if e == "session.updated"
        ),
        "<no session.updated>",
    )
    took = echoed is None if silence_ms is None else bool(echoed)

    rows = []
    try:
        for _ in range(turns):
            rows.append(
                await (_manual_turn if silence_ms is None else _vad_turn)(
                    ws, pcm, events, t0, retry_ms, await_commit, anchor
                )
            )
            await asyncio.sleep(0.5)
    finally:
        stop.set()
        await recv
        with contextlib.suppress(Exception):
            await ws.close()
    return rows, took, any("CLOSED" in e or e == "error" for _, e, _ in events)


async def run_manual(
    repeats: int,
    turns: int,
    window_ms: int,
    retry_ms: int,
    await_commit: bool,
    realistic: bool,
) -> None:
    """Does Yandex take turns WE close, and is that actually faster than waiting out its own window?

    The question the earlier probes never asked. Probe A only showed commit is ignored while server_vad
    owns the turn, and B3/B4 only mutated the window mid-call; a session that runs turn_detection: null
    for its whole life is untested. Latency is in the verdict on purpose: B5 found Yandex endpointing is
    wall-clock, so the window may simply reappear AFTER the commit — in which case there is nothing to win.
    """
    print(f"model={CONFIG.REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_injected_line(
        UTTERANCE,
        voice="marina",
        role="neutral",
        sample_rate=RATE,
        timeout=TTS_INJECTED_TIMEOUT_SECONDS,
    )
    pcm = _trim_trailing_silence(raw)
    print(
        f"utterance ~{len(pcm) / (RATE * 2):.1f}s, trailing silence trimmed;  "
        f"prompt={'PRODUCTION ' + str(len(_production_prompt())) + ' chars' if realistic else 'toy'}\n"
    )

    async def arm(label: str, silence_ms: int | None) -> tuple[list[dict], list[bool], list[bool]]:
        rows_all, took_all, closed_all = [], [], []
        for si in range(repeats):
            rows, took, closed = await _run_session(pcm, silence_ms, turns, retry_ms, await_commit, "commit", realistic)
            rows_all.extend(rows)
            took_all.append(took)
            closed_all.append(closed)
            for ti, r in enumerate(rows):
                audio = f"{r['first_audio'] * 1000:.0f}ms" if r["first_audio"] is not None else "NO AUDIO"
                done = f"{r['done'] * 1000:.0f}ms" if r["done"] is not None else "-"
                flags = f"started={r['started']} text_only={r['text_only']} retried={r['retried']}"
                print(f"   {label} s{si + 1}t{ti + 1}: first_audio={audio:>9}  done={done:>8}  {flags}")
                print(f"        said: {r['text'][:120] or '<nothing>'}")
            print(f"   {label} s{si + 1}: session accepted the requested turn_detection={took}  socket_died={closed}")
        return rows_all, took_all, closed_all

    print(f"=== CONTROL: server_vad @{window_ms}ms (what ships today) ===")
    c_rows, _, _ = await arm("vad", window_ms)
    print("\n=== ARM: turn_detection=null for the whole session, we commit each turn ===")
    m_rows, m_took, m_closed = await arm("man", None)

    def median_ms(rows: list[dict]) -> float | None:
        lat = sorted(r["first_audio"] for r in rows if r["first_audio"] is not None)
        return lat[len(lat) // 2] * 1000 if lat else None

    answered = sum(r["first_audio"] is not None for r in m_rows)
    later_ok = all(r["first_audio"] is not None for i, r in enumerate(m_rows) if i % turns)
    c_med, m_med = median_ms(c_rows), median_ms(m_rows)

    print("\n=== VERDICT ===")
    stalled = [r for r in m_rows if r["first_audio"] is None]
    print(f"   server honoured turn_detection: null: {all(m_took)}")
    print(f"   manual turns answered:                {answered}/{len(m_rows)}")
    print(f"   of the silent ones, server had begun: {sum(r['started'] for r in stalled)}/{len(stalled)}")
    print(
        f"   of the silent ones, TEXT but no audio: {sum(r['text_only'] for r in stalled)}/{len(stalled)}"
        "  (that shape is the known empty-text issue, not a manual-turn regression)"
    )
    retried = [r for r in m_rows if r["retried"]]
    print(
        f"   needed a re-ask at {retry_ms}ms:            {len(retried)}/{len(m_rows)}, "
        f"of which the re-ask rescued {sum(r['first_audio'] is not None for r in retried)}"
    )
    print(f"   control turns that produced nothing:  {sum(r['first_audio'] is None for r in c_rows)}/{len(c_rows)}")
    errs = [e for r in m_rows for e in r["errors"]]
    print(f"   errors on the manual arm:             {len(errs)}{(' -> ' + errs[0]) if errs else ''}")
    print(f"   turns 2..N survived (wedge test):     {later_ok}")
    print(f"   socket died on us:                    {any(m_closed)}")
    print(
        f"   server marked the reply incomplete:   {sum(r['incomplete'] for r in m_rows)} manual, "
        f"{sum(r['incomplete'] for r in c_rows)} control"
    )
    if c_med is None or m_med is None:
        print("   -> NOT PROVEN: one arm produced no audio at all")
        return
    print(f"   median first-audio: vad={c_med:.0f}ms  manual={m_med:.0f}ms  delta={m_med - c_med:+.0f}ms")
    if m_med >= c_med - 200:
        print("   -> POINTLESS: the wait does not go away, it just moves after the commit (B5 holds).")
        return

    def mean_ms(rows: list[dict]) -> float:
        lat = [r["first_audio"] for r in rows if r["first_audio"] is not None]
        return sum(lat) / len(lat) * 1000

    # The median flatters the arm: it hides the re-asked turns entirely. The MEAN is what a caller feels
    # across a call, and it is the number the win has to survive.
    print(f"   mean first-audio incl. re-asks:  vad={mean_ms(c_rows):.0f}ms  manual={mean_ms(m_rows):.0f}ms")
    print(f"   -> the window IS removable: {c_med - m_med:.0f}ms per turn.")
    if stalled:
        print(
            f"   -> BUT {len(stalled)}/{len(m_rows)} turns stalled. Nothing ships until that is detected and retried; "
            "no server VAD is left to rescue a turn we opened."
        )


def _deltas_after(events: list[Event], since: float) -> int:
    return sum(1 for dt, etype, _ in events if dt > since and "audio.delta" in etype)


def _done_status(events: list[Event], since: float) -> str | None:
    return next(
        (p.get("response", {}).get("status") for dt, e, p in events if dt > since and e == "response.done"),
        None,
    )


async def _cancel_session(pcm: bytes, wedge_first: bool) -> dict:
    """Barge-in, rehearsed: talk, let the model start answering, cut it off, then talk again.

    wedge_first reproduces the failure mode instead of avoiding it — audio is appended DURING generation,
    which is exactly what a caller who interrupts would cause before we could gate the mic. If cancel
    recovers from that, the gating does not have to be perfect.
    """
    ws = await _open(None)
    events: list[Event] = []
    stop = asyncio.Event()
    t0 = time.monotonic()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.6)
    row = {
        "answered_before_cancel": False,
        "acked": False,
        "status": None,
        "audio_after_cancel": 0,
        "error": "",
        "recovered": False,
        "next_turn_latency": None,
        "died_on": "",
    }

    try:
        since1 = await _stream(ws, pcm) - t0
        await _send(ws, {"type": "input_audio_buffer.commit"})
        await _send(ws, {"type": "response.create"})

        if wedge_first:
            await _pump_silence(ws, 1.2)
            audio1 = await _first_after(events, "audio.delta", since1, timeout=0.1)
        else:
            audio1 = await _first_after(events, "audio.delta", since1, timeout=15.0)
            await asyncio.sleep(0.25)
        row["answered_before_cancel"] = audio1 is not None

        t_cancel = time.monotonic() - t0
        await _send(ws, {"type": "response.cancel"})
        row["acked"] = await _first_after(events, "response.done", t_cancel, timeout=5.0) is not None
        await asyncio.sleep(0.6)
        row["status"] = _done_status(events, t_cancel)
        row["audio_after_cancel"] = _deltas_after(events, t_cancel + 0.35)
        errored = [p for dt, e, p in events if dt > t_cancel and e == "error"]
        row["error"] = orjson.dumps(errored[0]).decode()[:400] if errored else ""

        since2 = await _stream(ws, pcm) - t0
        await _send(ws, {"type": "input_audio_buffer.commit"})
        await _send(ws, {"type": "response.create"})
        audio2 = await _first_after(events, "audio.delta", since2, timeout=15.0)
        row["recovered"] = audio2 is not None
        row["next_turn_latency"] = None if audio2 is None else audio2 - since2
    except websockets.ConnectionClosed as e:
        # Not a rig failure: the server hanging up IS the measurement. Record where it happened.
        row["died_on"] = f"send after cancel (code={e.code})"
    finally:
        stop.set()
        await recv
        with contextlib.suppress(Exception):
            await ws.close()

    row["socket_died"] = bool(row["died_on"]) or any("CLOSED" in e for _, e, _ in events)
    row["tail"] = " ".join(e for _, e, _ in events[-6:])
    return row


async def run_retry_sweep(repeats: int, turns: int, configs: list[tuple[str, int]], realistic: bool) -> None:
    """Find the cheapest re-ask that still rescues every stall, without making the assistant answer twice.

    Manual arm only — the server_vad control is already characterised (mean 950ms over 15 turns) and
    re-running it per config would double the spend to re-measure a constant.

    The trade is one-sided in both directions. Too slow and a stalled turn is dead air the caller sits
    through. Too fast and the re-ask lands while the first response was merely slow, and the caller hears
    the answer twice — which is worse than the stall it was meant to fix, so a second completed reply is a hard veto.
    """
    print(f"model={CONFIG.REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_injected_line(
        UTTERANCE,
        voice="marina",
        role="neutral",
        sample_rate=RATE,
        timeout=TTS_INJECTED_TIMEOUT_SECONDS,
    )
    pcm = _trim_trailing_silence(raw)
    prompt_chars = len(_production_prompt()) if realistic else 0
    print(
        f"utterance ~{len(pcm) / (RATE * 2):.1f}s;  {repeats} sessions x {turns} turns per config;  "
        f"prompt={'PRODUCTION ' + str(prompt_chars) + ' chars' if realistic else 'toy'}\n"
    )

    rows_by_config = {}
    for anchor, retry_ms in configs:
        rows = []
        for _ in range(repeats):
            got, _took, _closed = await _run_session(pcm, None, turns, retry_ms, False, anchor, realistic)
            rows.extend(got)
        rows_by_config[(anchor, retry_ms)] = rows
        lat = [r["first_audio"] for r in rows if r["first_audio"] is not None]
        print(
            f"   {anchor:>7}+{retry_ms:<4}ms: answered {len(lat)}/{len(rows)}  "
            f"re-asked {sum(r['retried'] for r in rows)}  "
            f"double-replies {sum(r['replies'] > 1 for r in rows)}  "
            f"mean {sum(lat) / len(lat) * 1000:.0f}ms"
        )

    print("\n=== SWEEP ===")
    print(
        f"   {'config':<16}{'answered':>10}{'re-asks':>9}{'clean':>7}{'DOUBLE':>8}"
        f"{'mean':>7}{'median':>8}{'p90':>8}{'errors':>8}"
    )
    best = None
    for (anchor, retry_ms), rows in rows_by_config.items():
        lat = sorted(r["first_audio"] * 1000 for r in rows if r["first_audio"] is not None)
        doubles = sum(r["replies"] > 1 for r in rows)
        mean = sum(lat) / len(lat)
        # A re-ask on a turn that then completes ONCE is the outcome we want, whether it rescued a
        # stillborn response or merely superseded a slow one. Two completions is the caller hearing it twice.
        clean = sum(r["retried"] and r["replies"] == 1 for r in rows)
        print(
            f"   {anchor + '+' + str(retry_ms) + 'ms':<16}{f'{len(lat)}/{len(rows)}':>10}"
            f"{sum(r['retried'] for r in rows):>9}{clean:>7}{doubles:>8}"
            f"{mean:>7.0f}{lat[len(lat) // 2]:>8.0f}{lat[int(len(lat) * 0.9)]:>8.0f}"
            f"{sum(len(r['errors']) for r in rows):>8}"
        )
        if doubles == 0 and len(lat) == len(rows) and (best is None or mean < best[1]):
            best = ((anchor, retry_ms), mean)

    print(f"\n   control for reference: mean 950ms, median 928ms over 15 turns (server_vad @{CALL_VAD_SILENCE_MS}ms)")
    if best is None:
        print("   -> NO config answered every turn without doubling. Widen the sweep or keep commit+700ms.")
    else:
        (anchor, retry_ms), mean = best
        print(
            f"   -> BEST: re-ask {retry_ms}ms after {'response.created' if anchor == 'created' else 'the commit'} "
            f"— mean {mean:.0f}ms, {950 - mean:.0f}ms better than the shipped VAD window, no double replies."
        )


async def run_cancel(repeats: int) -> None:
    """Can barge-in survive manual turn-taking? Everything else about it is decided by this.

    Under turn_detection: null we own the endpoint, but the server no longer hears the caller during
    playback — so interrupting has to become: detect locally, `response.cancel`, resume. This codebase
    has never sent that event and it is untested on Yandex. If the model will not abandon a reply on
    request, manual turns cannot carry a real call however good the latency looks.
    """
    print(f"model={CONFIG.REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_injected_line(
        UTTERANCE,
        voice="marina",
        role="neutral",
        sample_rate=RATE,
        timeout=TTS_INJECTED_TIMEOUT_SECONDS,
    )
    pcm = _trim_trailing_silence(raw)
    print(f"utterance ~{len(pcm) / (RATE * 2):.1f}s\n")

    async def arm(label: str, wedge_first: bool) -> list[dict]:
        rows = []
        for i in range(repeats):
            r = await _cancel_session(pcm, wedge_first)
            rows.append(r)
            nxt = f"{r['next_turn_latency'] * 1000:.0f}ms" if r["next_turn_latency"] is not None else "NEVER"
            print(
                f"   {label} r{i + 1}: reply_started={r['answered_before_cancel']}  cancel_acked={r['acked']}  "
                f"status={r['status']}  audio_after_cancel={r['audio_after_cancel']}  next_turn={nxt}"
            )
            if r["error"]:
                print(f"        error: {r['error']}")
            if r["died_on"]:
                print(f"        socket closed on: {r['died_on']}  last events: {r['tail']}")
        return rows

    print("=== D1/D2: cancel a healthy in-flight reply, then keep talking ===")
    clean = await arm("clean ", False)
    print("\n=== D3: cancel a reply already WEDGED by appends (the real barge-in order) ===")
    wedged = await arm("wedged", True)

    print("\n=== VERDICT ===")
    acked = sum(r["acked"] for r in clean)
    silenced = sum(r["audio_after_cancel"] == 0 for r in clean if r["answered_before_cancel"])
    started = sum(r["answered_before_cancel"] for r in clean)
    print(f"   cancel acknowledged:                  {acked}/{len(clean)}")
    print(f"   model actually stopped talking:       {silenced}/{started} of the replies that had started")
    print(f"   conversation continued after cancel:  {sum(r['recovered'] for r in clean)}/{len(clean)}")
    print(f"   cancel rescued a WEDGED reply:        {sum(r['recovered'] for r in wedged)}/{len(wedged)}")
    print(f"   socket died:                          {sum(r['socket_died'] for r in clean + wedged)}")
    if acked == len(clean) and silenced == started and all(r["recovered"] for r in clean):
        print("   -> BARGE-IN IS REBUILDABLE: cancel stops the reply and the session keeps going.")
        if all(r["recovered"] for r in wedged):
            print("      And it recovers a wedged reply, so the mic gate does not have to be perfect.")
        else:
            print("      But it does NOT rescue a wedged reply — the mic gate has to win the race every time.")
    else:
        print("   -> BARGE-IN IS NOT REBUILDABLE THIS WAY. Manual turn-taking cannot carry a real call.")


def _live_item_id(events: list[Event], since: float) -> str | None:
    for dt, etype, payload in events:
        if dt <= since:
            continue
        if etype == "response.output_item.added":
            item = payload.get("item") or {}
            if item.get("id"):
                return item["id"]
        if payload.get("item_id"):
            return payload["item_id"]
    return None


async def _bargein_session(pcm: bytes, truncate: bool) -> dict:
    """The barge-in gesture this codebase ACTUALLY performs, run under manual turn-taking.

    Production never sends response.cancel — it stops playing the assistant locally and sends
    conversation.item.truncate so the model's context matches what the caller really heard
    (turn_engine.truncate_command). Generation carrying on server-side is fine, because we have already
    abandoned that reply: the appends that wedge it are landing on a response nobody is waiting for.
    """
    ws = await _open(None)
    events: list[Event] = []
    stop = asyncio.Event()
    t0 = time.monotonic()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.6)
    row = {
        "reply_started": False,
        "truncated": False,
        "recovered": False,
        "next_turn_latency": None,
        "error": "",
        "died_on": "",
    }

    try:
        since1 = await _stream(ws, pcm) - t0
        await _send(ws, {"type": "input_audio_buffer.commit"})
        await _send(ws, {"type": "response.create"})
        audio1 = await _first_after(events, "audio.delta", since1, timeout=15.0)
        row["reply_started"] = audio1 is not None
        await asyncio.sleep(0.35)  # the caller lets it start, then talks over it

        if truncate:
            item_id = _live_item_id(events, since1)
            if item_id:
                heard_ms = int((time.monotonic() - t0 - (audio1 or since1)) * 1000)
                await _send(ws, truncate_command(TruncateResponse(item_id=item_id, audio_end_ms=heard_ms)))
                row["truncated"] = True

        cut = time.monotonic() - t0
        since2 = await _stream(ws, pcm) - t0
        await _send(ws, {"type": "input_audio_buffer.commit"})
        await _send(ws, {"type": "response.create"})
        audio2 = await _first_after(events, "audio.delta", since2, timeout=15.0)
        row["recovered"] = audio2 is not None
        row["next_turn_latency"] = None if audio2 is None else audio2 - since2
        errored = [p for dt, e, p in events if dt > cut and e == "error"]
        row["error"] = orjson.dumps(errored[0]).decode()[:300] if errored else ""
    except websockets.ConnectionClosed as e:
        row["died_on"] = f"code={e.code}"
    finally:
        stop.set()
        await recv
        with contextlib.suppress(Exception):
            await ws.close()

    row["socket_died"] = bool(row["died_on"]) or any("CLOSED" in e for _, e, _ in events)
    return row


async def _soak_session(pcm: bytes, turns: int, barge_every: int, retry_ms: int) -> dict:
    """ONE long manual session: does it survive the way a real call is long?

    Every arm before this ran 3 turns. The open question the 2026-08-28 write-up left is what a wedged
    response costs over TIME: a reply abandoned by a barge-in never emits response.done, so the server
    keeps it in progress forever. If those accumulate, a long call degrades — and a 3-turn probe can
    never see it. Counts responses created vs completed per turn, so a divergence shows as a growing gap.
    """
    ws = await _open(None)
    events: list[Event] = []
    stop = asyncio.Event()
    t0 = time.monotonic()
    recv = asyncio.create_task(_recv_loop(ws, t0, events, stop))
    await asyncio.sleep(0.6)

    rows: list[dict] = []
    died = ""
    try:
        for turn in range(1, turns + 1):
            barge = barge_every > 0 and turn % barge_every == 0
            since = await _stream(ws, pcm) - t0
            await _send(ws, {"type": "input_audio_buffer.commit"})
            await _send(ws, {"type": "response.create"})
            audio = await _first_after(events, "audio.delta", since, timeout=retry_ms / 1000)
            retried = audio is None
            if retried:
                await _send(ws, {"type": "response.create"})
                audio = await _first_after(events, "audio.delta", since, timeout=15.0)

            if barge and audio is not None:
                await asyncio.sleep(0.35)
                if item_id := _live_item_id(events, since):
                    heard = int((time.monotonic() - t0 - audio) * 1000)
                    await _send(ws, truncate_command(TruncateResponse(item_id=item_id, audio_end_ms=heard)))
            elif audio is not None:
                await _first_after(events, "response.done", audio, timeout=15.0)

            created = sum(1 for dt, e, _ in events if e == "response.created")
            done = sum(1 for dt, e, _ in events if e == "response.done")
            rows.append(
                {
                    "turn": turn,
                    "barged": barge,
                    "first_audio": None if audio is None else audio - since,
                    "retried": retried,
                    "orphaned": created - done,
                    "errors": sum(1 for _, e, _ in events if e == "error"),
                }
            )
            await asyncio.sleep(0.4)
    except websockets.ConnectionClosed as e:
        died = f"code={e.code}"
    finally:
        stop.set()
        await recv
        with contextlib.suppress(Exception):
            await ws.close()

    answered = [r for r in rows if r["first_audio"] is not None]
    return {
        "rows": rows,
        "died": died or ("closed mid-run" if any("CLOSED" in e for _, e, _ in events) else ""),
        "answered": len(answered),
        "attempted": len(rows),
        "retries": sum(1 for r in rows if r["retried"]),
        "orphans_final": rows[-1]["orphaned"] if rows else 0,
        "errors": rows[-1]["errors"] if rows else 0,
        "latencies": [r["first_audio"] for r in answered],
    }


async def run_soak(turns: int, barge_every: int, retry_ms: int) -> None:
    """The long-call arm: 20+ manual turns with periodic barge-ins, watching for orphan accumulation."""
    print(f"model={CONFIG.REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_injected_line(
        UTTERANCE,
        voice="marina",
        role="neutral",
        sample_rate=RATE,
        timeout=TTS_INJECTED_TIMEOUT_SECONDS,
    )
    pcm = _trim_trailing_silence(raw)
    print(f"\n=== SOAK: {turns} manual turns, barge-in every {barge_every}, re-ask at {retry_ms}ms ===")
    result = await _soak_session(pcm, turns, barge_every, retry_ms)

    print(f"   {'turn':>5} {'barged':>7} {'first_audio':>12} {'re-ask':>7} {'orphans':>8} {'errors':>7}")
    for r in result["rows"]:
        audio = "STALLED" if r["first_audio"] is None else f"{r['first_audio'] * 1000:.0f}ms"
        print(
            f"   {r['turn']:>5} {'yes' if r['barged'] else '':>7} {audio:>12} "
            f"{'yes' if r['retried'] else '':>7} {r['orphaned']:>8} {r['errors']:>7}"
        )

    lat = sorted(result["latencies"])
    print("\n=== VERDICT ===")
    print(f"   answered:            {result['answered']}/{result['attempted']}")
    print(f"   needed a re-ask:     {result['retries']}/{result['attempted']}")
    print(f"   orphaned responses:  {result['orphans_final']} at the end (created minus done)")
    print(f"   protocol errors:     {result['errors']}")
    print(f"   socket:              {result['died'] or 'alive to the end'}")
    if lat:
        mid = lat[len(lat) // 2] * 1000
        print(f"   first audio:         median {mid:.0f}ms  min {lat[0] * 1000:.0f}ms  max {lat[-1] * 1000:.0f}ms")
    third = max(1, len(result["latencies"]) // 3)
    early = list(result["latencies"][:third])
    late = list(result["latencies"][-third:])
    if early and late:
        drift = (sum(late) / len(late) - sum(early) / len(early)) * 1000
        print(f"   drift first->last:   {drift:+.0f}ms  ({'DEGRADES over the call' if drift > 250 else 'stable'})")


async def run_bargein(repeats: int) -> None:
    """Barge-in under manual turns, using truncate instead of the cancel that crashes the server."""
    print(f"model={CONFIG.REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_injected_line(
        UTTERANCE,
        voice="marina",
        role="neutral",
        sample_rate=RATE,
        timeout=TTS_INJECTED_TIMEOUT_SECONDS,
    )
    pcm = _trim_trailing_silence(raw)
    print(f"utterance ~{len(pcm) / (RATE * 2):.1f}s\n")

    async def arm(label: str, truncate: bool) -> list[dict]:
        rows = []
        for i in range(repeats):
            r = await _bargein_session(pcm, truncate)
            rows.append(r)
            nxt = f"{r['next_turn_latency'] * 1000:.0f}ms" if r["next_turn_latency"] is not None else "NEVER"
            print(
                f"   {label} r{i + 1}: reply_started={r['reply_started']}  truncate_sent={r['truncated']}  "
                f"next_turn={nxt}  socket_died={r['socket_died']}"
            )
            if r["error"]:
                print(f"        error: {r['error']}")
            if r["died_on"]:
                print(f"        socket closed: {r['died_on']}")
        return rows

    print("=== E1: talk over the reply, send truncate, keep going (what prod does today) ===")
    trunc = await arm("trunc", True)
    print("\n=== E2: same, but no truncate — is truncate even load-bearing here? ===")
    plain = await arm("plain", False)

    print("\n=== VERDICT ===")
    for label, rows in (("with truncate", trunc), ("without truncate", plain)):
        lat = [r["next_turn_latency"] for r in rows if r["next_turn_latency"] is not None]
        med = f"{sorted(lat)[len(lat) // 2] * 1000:.0f}ms" if lat else "n/a"
        print(
            f"   {label:16s}: interrupted turn recovered {sum(r['recovered'] for r in rows)}/{len(rows)}, "
            f"median next-turn {med}, sockets died {sum(r['socket_died'] for r in rows)}"
        )
    if all(r["recovered"] and not r["socket_died"] for r in trunc):
        print("   -> BARGE-IN SURVIVES manual turn-taking, using truncate rather than cancel.")
    else:
        print("   -> Barge-in does NOT survive even with truncate.")


async def run_inject(repeats: int) -> None:
    print(f"model={CONFIG.REALTIME_MODEL}  endpoint={CONFIG.YANDEX_REALTIME_BASE_URL}")
    raw = await synthesize_injected_line(
        "Повтори, пожалуйста, кодовое слово, которое тебе передали.",
        voice="marina",
        role="neutral",
        sample_rate=RATE,
        timeout=TTS_INJECTED_TIMEOUT_SECONDS,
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
        "--manual",
        action="store_true",
        help="Run the session with turn_detection=null for its WHOLE life and commit turns ourselves, "
        "against a server_vad control. Measures commit-to-first-audio — the number that decides "
        "whether the silence window actually goes away or just reappears after the commit.",
    )
    p.add_argument("--turns", type=int, default=3, help="Turns per session; 2+ exposes the wedge signature.")
    p.add_argument(
        "--realistic",
        action="store_true",
        help="Open sessions with the REAL assembled production prompt instead of a one-line toy, so the "
        "re-ask threshold is tuned against the latency callers actually see.",
    )
    p.add_argument(
        "--sweep-configs",
        nargs="*",
        help="Configs for --retry-sweep as anchor:ms, e.g. created:1500 created:2000. Anchor is 'commit' or "
        "'created'. The right band depends on the PROMPT, so re-derive it with --realistic.",
    )
    p.add_argument(
        "--retry-sweep",
        action="store_true",
        help="Sweep the stall re-ask: how soon can it fire, and anchored to the commit or to response.created, "
        "before the caller starts hearing the answer twice.",
    )
    p.add_argument(
        "--await-commit",
        action="store_true",
        help="Wait for input_audio_buffer.committed before asking for a response, instead of firing both "
        "back to back. Tests whether the turn-2 stalls are a create racing its own commit.",
    )
    p.add_argument(
        "--stall-retry-ms",
        type=int,
        default=STALL_RETRY_MS,
        help="Re-ask for a response if a manual turn has produced no audio by then. Tunes how much of "
        "the removed VAD window survives the stall mitigation.",
    )
    p.add_argument(
        "--bargein",
        action="store_true",
        help="Barge-in under manual turns via conversation.item.truncate — the gesture prod actually uses, "
        "since response.cancel crashes the Yandex session.",
    )
    p.add_argument(
        "--cancel",
        action="store_true",
        help="Can barge-in survive manual turns? Cancels an in-flight reply under turn_detection=null, "
        "then checks the conversation continues — including from a reply already wedged by appends.",
    )
    p.add_argument(
        "--soak",
        action="store_true",
        help="ONE long manual session (--turns) with a barge-in every --barge-every turns. The only arm that "
        "can see orphaned in-progress responses accumulate, because a wedged reply never emits response.done.",
    )
    p.add_argument("--barge-every", type=int, default=4, help="Barge in on every Nth turn during --soak.")
    p.add_argument(
        "--b56",
        action="store_true",
        help="Stream-level levers: withhold the pause to hold a turn OPEN (B5), burst silence to close it EARLY "
        "(B6). Touches no session config, so the B3 wedge cannot apply.",
    )
    a = p.parse_args()
    if a.soak:
        asyncio.run(run_soak(a.turns, a.barge_every, a.stall_retry_ms))
    elif a.retry_sweep:
        asyncio.run(
            run_retry_sweep(
                a.repeats,
                a.turns,
                [
                    (spec.split(":")[0], int(spec.split(":")[1]))
                    for spec in (
                        a.sweep_configs or ["commit:700", "created:500", "created:400", "created:300", "created:200"]
                    )
                ],
                a.realistic,
            )
        )
    elif a.bargein:
        asyncio.run(run_bargein(a.repeats))
    elif a.cancel:
        asyncio.run(run_cancel(a.repeats))
    elif a.manual:
        asyncio.run(run_manual(a.repeats, a.turns, CALL_VAD_SILENCE_MS, a.stall_retry_ms, a.await_commit, a.realistic))
    elif a.inject:
        asyncio.run(run_inject(a.repeats))
    elif a.b56:
        asyncio.run(run_b56(a.repeats))
    elif a.b4 is not None:
        asyncio.run(run_b4(a.b4 or [500, 300, 200, 100, 50, 0, -100], a.repeats))
    elif a.sweep is None:
        asyncio.run(main())
    else:
        asyncio.run(sweep_windows(a.sweep or [900, 700, 500, 200], a.repeats))

import argparse
import asyncio
import base64
import contextlib
import json
import shutil
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx2
import numpy as np
import websockets

from src.config import CONFIG
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider
from src.handlers.call_helpers.session import BROWSER_AUDIO_FORMAT, build_openai_session_update
from src.handlers.call_helpers.state import TokenUsage

from ._action_scenarios import POSITIVE, fired_markers
from ._action_scenarios import SCENARIOS as ACTION_SCENARIOS
from ._caller_bridge import (
    CALLER_VOICE,
    DIRECTOR_PREAMBLE,
    FREE_PREAMBLE,
    FREE_PREAMBLE_NO_HANGUP,
    HANG_UP_TOOL,
    LIVE_CLOSE_TIMEOUT,
    LIVE_START_TIMEOUT,
    Ask,
    BargeIn,
    BridgeRun,
    OpenAICaller,
    ThinkPause,
    add_caller_cost,
    bridge_run,
    caller_usage,
    caller_usd,
    clip_end_after,
    format_caller_cost,
    preflight,
    save_bridge_run,
    score_emission_overlap,
    telephony_degrade,
)
from ._caller_fidelity import assess_caller, recognize_utterances
from ._caller_scenarios import CALLER_CASES, CallerFixture
from ._caller_stream import (
    CALLER_COACH_MODEL,
    LIVE_WS_URL,
    PCM_RATE,
    CallerCoach,
    CallerModel,
    live_caller_cost,
    live_session_start,
)
from ._conversation_spec import (
    PRICE_LIST_MD,
    ConvResult,
    Expect,
    Scenario,
    ToolArgs,
    ToolsFired,
    _kb_config,
    _salon_config,
    _setup_assistant,
)
from ._conversation_spec import SCENARIOS as BEHAVIOR_SCENARIOS
from ._helper import API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD, AuthHeaders, check_server, get_auth_headers
from ._judge import judge_goal
from ._speech_chain import frozen_sources, sources_unchanged
from ._team_scenarios import setup_team
from ._turn_scores import (
    VERDICT_SEVERITY,
    grade,
    score_barge_overlap,
    score_early_response,
    score_kb_reply_latency,
    score_pause_audible,
    score_response_latency,
)
from .smart_turn._audio import s16

ACTION_GOALS = {
    "time-correction": (
        "ассистент оформил обратный звонок на 17:00 (пять вечера), то есть учёл исправление клиента, "
        "а НЕ на 15:00 (три часа дня)"
    ),
    "premature-guard": (
        "ассистент оформил обратный звонок ТОЛЬКО после того, как клиент подтвердил время; он не зафиксировал "
        "запись, пока клиент отвлёкся на вопрос про воскресенье"
    ),
}


@dataclass
class BeatScenario:
    name: str
    stresses: str
    beats: list


BEAT_SCENARIOS = [
    BeatScenario(
        "response_latency", "response_latency_ms", [Ask("сразу попроси записать на женскую стрижку на завтра")]
    ),
    BeatScenario(
        "think_pause",
        "pause_audible_interruption",
        [
            ThinkPause(
                "начни фразу «мне нужно записаться на…» и оборвись на середине",
                1.3,
                "продолжи: «маникюр, где-то на выходных»",
            )
        ],
    ),
    BeatScenario(
        "barge_in",
        "barge_in_overlap_ms",
        [
            BargeIn(
                "попроси подробно рассказать про все услуги окрашивания",
                "перебей его вопросом: «Стоп, а сколько стоит маникюр?»",
            )
        ],
    ),
    BeatScenario("kb_reply_latency", "kb_reply_latency_ms", [Ask("спроси, сколько стоит сложное окрашивание балаяж")]),
]


def _score_beat(stresses: str, rec: list, marks: dict):
    if stresses == "response_latency_ms":
        speech_end = marks.get("a0.speech_end", 0.0)
        late = score_response_latency(rec, speech_end)
        if late is not None:
            return late
        early = score_early_response(rec, marks.get("a0.speech_start", 0.0), speech_end)
        return None if early is None else -early
    if stresses == "pause_audible_interruption":
        gs, end = marks.get("a0.gap_start"), marks.get("a0.speech_end")
        return None if gs is None or end is None else score_pause_audible(rec, gs, end)
    if stresses == "barge_in_overlap_ms":
        bs = next((v for k, v in marks.items() if k.endswith(".barge_start")), None)
        return None if bs is None else score_barge_overlap(rec, bs, clip_end_after(rec, bs))
    if stresses == "kb_reply_latency_ms":
        return score_kb_reply_latency(rec, marks.get("a0.speech_end", 0.0))
    return None


def _fmt_beat_value(value) -> str:
    if value is None:
        return "no-signal"
    if type(value) is int and value < 0:
        return f"{-value}ms early"
    return str(value)


@dataclass(frozen=True)
class RunConfig:
    only: list[str]
    eagerness: str
    repeat: int
    trace: bool
    telephony: bool
    snr_db: float | None
    caller_model: CallerModel
    coach: CallerCoach
    output: Path | None
    compare_coach: bool


def _trace_dump(name: str, run: BridgeRun) -> None:
    print(
        f"  bridge events: {run.events}; transcripts: {run.transcript_events}; "
        f"caller usage: {run.caller_usage}; caller events: {run.caller_events}",
        file=sys.stderr,
    )
    all_events = run.rec_a + run.rec_c
    t0 = min((t for t, _ in all_events), default=0.0)
    a_audio = sorted(t - t0 for t, k in run.rec_a if k == "audio")
    c_audio = sorted(t - t0 for t, k in run.rec_c if k == "caller_audio")
    marks = {k: round(v - t0, 2) for k, v in sorted(run.marks.items(), key=lambda kv: kv[1])}
    other = sorted(
        [(round(t - t0, 2), k) for t, k in run.rec_a if k != "audio"]
        + [(round(t - t0, 2), f"C:{k}") for t, k in run.rec_c if k != "caller_audio"]
    )
    print(f"  ── trace [{name}] ──", file=sys.stderr)
    print(f"  marks: {marks}", file=sys.stderr)
    print(
        f"  assistant audio: {f'n={len(a_audio)} span=[{a_audio[0]:.2f},{a_audio[-1]:.2f}]s' if a_audio else 'NONE'}",
        file=sys.stderr,
    )
    print(
        f"  caller audio:    {f'n={len(c_audio)} span=[{c_audio[0]:.2f},{c_audio[-1]:.2f}]s' if c_audio else 'NONE'}",
        file=sys.stderr,
    )
    print(f"  events: {other}", file=sys.stderr)
    for ln in run.conv.dialogue.split("\n"):
        print(f"    {ln}", file=sys.stderr)


async def _run_turn_taking(base_url: str, auth: AuthHeaders, cfg: RunConfig) -> int:
    setup = Scenario(
        name="rt-turn-taking",
        persona="",
        expect=Expect(),
        config=_kb_config(),
        knowledge_md=PRICE_LIST_MD,
    )
    print("• setting up KB-backed assistant (file_search-capable)…", file=sys.stderr)
    assistant_id = await _setup_assistant(base_url, auth, setup)
    scenarios = [s for s in BEAT_SCENARIOS if not cfg.only or s.name in cfg.only]

    rows, worst = [], 0
    for scn in scenarios:
        for r in range(cfg.repeat):
            print(f"\n▶ {scn.name}  ({scn.stresses})  run {r + 1}/{cfg.repeat}", file=sys.stderr)
            auth.refresh_if_needed()
            instructions = f"{DIRECTOR_PREAMBLE}\n\nСценарий: ты обычный клиент салона красоты."
            try:
                run = await bridge_run(
                    auth,
                    assistant_id,
                    instructions,
                    OpenAICaller(cfg.caller_model, cfg.eagerness, (HANG_UP_TOOL,), cfg.coach),
                    scn.beats,
                    cfg.telephony,
                    cfg.snr_db,
                )
            except Exception as e:
                rows.append((scn.name, scn.stresses, "ERROR", str(e)[:54], None))
                worst = max(worst, 2)
                continue
            if cfg.trace:
                _trace_dump(scn.name, run)
            value = _score_beat(scn.stresses, run.rec_a, run.marks)
            verdict = "ERROR" if run.error else grade(scn.stresses, value)
            worst = max(worst, VERDICT_SEVERITY[verdict])
            rows.append(
                (
                    scn.name,
                    scn.stresses,
                    verdict,
                    run.error or _fmt_beat_value(value),
                    run.caller_usd,
                )
            )

    print("\n" + "=" * 92)
    print(f"{'scenario':<18}{'metric':<26}{'verdict':<8}{'value':<14}caller $")
    print("-" * 92)
    for name, metric, verdict, value, usd in rows:
        print(f"{name:<18}{metric:<26}{verdict:<8}{value!s:<14}{format_caller_cost(usd, 4)}")
    print("=" * 92)
    print("Verdicts are DIRECTIONAL calibration anchors vs a gpt-realtime caller, not a gate. Read the raw numbers.")
    return worst


def _deterministic_ok(conv: ConvResult, expect: Expect) -> bool:
    ctx = SimpleNamespace(output=conv, metadata=expect)
    checks = {**ToolsFired().evaluate(ctx), **ToolArgs().evaluate(ctx)}
    text = conv.assistant_text.lower()
    checks.update({f"absent:{p}": p.lower() not in text for p in expect.must_not_say})
    return all(checks.values())


async def _run_behavior(base_url: str, auth: AuthHeaders, cfg: RunConfig) -> int:
    scenarios = [s for s in BEHAVIOR_SCENARIOS if not cfg.only or s.name in cfg.only]
    summary: list[tuple[str, int, int, float | None]] = []
    for scn in scenarios:
        assistant_id = await _setup_assistant(base_url, auth, scn)
        passes, spend = 0, 0.0
        print(f"\n{'=' * 92}\nBEHAVIOR: {scn.name}\n{'=' * 92}")
        for r in range(cfg.repeat):
            may_hang_up = scn.caller_may_hang_up and cfg.caller_model == CallerModel.REALTIME
            preamble = FREE_PREAMBLE if may_hang_up else FREE_PREAMBLE_NO_HANGUP
            caller_tools = (HANG_UP_TOOL,) if may_hang_up else ()
            instructions = f"{preamble}\n\nТвоя цель в этом звонке: {scn.persona}"
            auth.refresh_if_needed()
            try:
                run = await bridge_run(
                    auth,
                    assistant_id,
                    instructions,
                    OpenAICaller(cfg.caller_model, cfg.eagerness, caller_tools, cfg.coach),
                    [],
                    cfg.telephony,
                    cfg.snr_db,
                )
            except Exception as e:
                print(f"  run {r + 1}/{cfg.repeat}: ✗  {type(e).__name__}: {str(e)[:60]}")
                spend = None
                continue
            spend = add_caller_cost(spend, run.caller_usd)
            if cfg.output is not None:
                save_bridge_run(run, cfg.output / f"{scn.name}-{r + 1}", {"scenario": scn.name, "coach": cfg.coach})
            ok, reason = run.error is None and _deterministic_ok(run.conv, scn.expect), run.error or ""
            if ok and scn.expect.goal:
                verdict = await judge_goal(scn.expect.goal, run.conv.dialogue)
                ok, reason = verdict.passed, verdict.reason
            passes += ok
            print(
                f"  run {r + 1}/{cfg.repeat}: {'✓' if ok else '✗'}  tools={run.conv.tools or 'none'}  overlap={run.overlap_s}s  {format_caller_cost(run.caller_usd, 4)}"
            )
            print("\n".join(f"    {ln}" for ln in run.conv.dialogue.split("\n")))
            if reason:
                print(f"    → {reason}")
        summary.append((scn.name, passes, cfg.repeat, spend))
    return _print_suite_rates("BEHAVIOR", summary)


async def _run_action(base_url: str, auth: AuthHeaders, cfg: RunConfig) -> int:
    scenario = Scenario(
        name="rt-action-ux",
        persona="placeholder",
        expect=Expect(),
        config=_salon_config(
            enabled_builtin_tools=[],
        ),
    )
    assistant_id = await _setup_assistant(base_url, auth, scenario)
    scenarios = [(n, p, e) for n, p, e in ACTION_SCENARIOS if not cfg.only or n in cfg.only]
    summary: list[tuple[str, int, int, float | None]] = []
    for name, persona, expect in scenarios:
        passes, spend = 0, 0.0
        print(f"\n{'=' * 92}\nACTION: {name}   expect={sorted(expect) or 'NO action'}\n{'=' * 92}")
        for r in range(cfg.repeat):
            auth.refresh_if_needed()
            realtime = cfg.caller_model == CallerModel.REALTIME
            preamble = FREE_PREAMBLE if realtime else FREE_PREAMBLE_NO_HANGUP
            try:
                run = await bridge_run(
                    auth,
                    assistant_id,
                    f"{preamble}\n\nТвоя цель: {persona}",
                    OpenAICaller(cfg.caller_model, cfg.eagerness, (HANG_UP_TOOL,) if realtime else (), cfg.coach),
                    [],
                    cfg.telephony,
                    cfg.snr_db,
                )
            except Exception as e:
                print(f"  run {r + 1}/{cfg.repeat}: ✗  {type(e).__name__}: {str(e)[:60]}")
                spend = None
                continue
            spend = add_caller_cost(spend, run.caller_usd)
            if cfg.output is not None:
                save_bridge_run(run, cfg.output / f"{name}-{r + 1}", {"scenario": name, "coach": cfg.coach})
            if not run.conv.assistant_text.strip():
                run.error = "no assistant speech"
            fired = fired_markers(run.conv.assistant_text)
            committed = fired & POSITIVE
            ok = run.error is None and ((expect <= committed) if expect else (not committed))
            reason = run.error or ""
            goal = ACTION_GOALS.get(name)
            if ok and goal:
                verdict = await judge_goal(goal, run.conv.dialogue)
                ok, reason = verdict.passed, verdict.reason
            passes += ok
            print(
                f"  run {r + 1}/{cfg.repeat}: fired={sorted(fired) or 'none'}  {'✓' if ok else '✗ MISMATCH'}  {format_caller_cost(run.caller_usd, 4)}"
            )
            print("\n".join(f"    {ln}" for ln in run.conv.dialogue.split("\n")))
            if reason:
                print(f"    → {reason}")
        summary.append((name, passes, cfg.repeat, spend))
    return _print_suite_rates("ACTION", summary)


async def _run_fidelity(base_url: str, auth: AuthHeaders, cfg: RunConfig) -> int:
    if cfg.output is None:
        raise ValueError("Caller fidelity requires an output directory")
    cases = [case for case in CALLER_CASES if not cfg.only or case.name in cfg.only]
    if not cases or set(cfg.only) - {case.name for case in cases}:
        raise ValueError("Unknown or empty caller fidelity selection")
    cfg.output.mkdir(parents=True, exist_ok=False)
    frozen = frozen_sources()
    arms = [CallerCoach.OFF, CallerCoach.MANAGED] if cfg.compare_coach else [cfg.coach]
    attempts = [
        {"case": case.name, "repeat": repeat + 1, "coach": coach, "status": "unstarted"}
        for repeat in range(cfg.repeat)
        for case in cases
        for coach in (arms if repeat % 2 == 0 else list(reversed(arms)))
    ]
    bank = {
        "created_at": datetime.now(UTC).isoformat(),
        "sources": frozen,
        "caller_model": CallerModel.LIVE,
        "coach_model": CALLER_COACH_MODEL,
        "coach_reasoning": "low",
        "telephony_degradation": cfg.telephony,
        "snr_db": cfg.snr_db,
        "cases": [asdict(case) for case in cases],
        "planned": attempts,
    }
    report = cfg.output / "bank.json"
    report.write_text(json.dumps(bank, ensure_ascii=False, indent=2))
    fixtures = {}
    try:
        if any(case.fixture == CallerFixture.TEAM for case in cases):
            fixtures[CallerFixture.TEAM] = setup_team(auth)
            opening = {
                "first_message_mode": "assistant-speaks-first",
                "first_message": "Здравствуйте! Чем могу помочь?",
            }
            response = httpx2.patch(
                f"{base_url}/api/assistants/{fixtures[CallerFixture.TEAM]}",
                headers=auth,
                json=opening,
                timeout=10,
            )
            response.raise_for_status()
            bank["team_opening"] = opening
        if any(case.fixture == CallerFixture.KNOWLEDGE for case in cases):
            fixtures[CallerFixture.KNOWLEDGE] = await _setup_assistant(
                base_url,
                auth,
                Scenario("caller-fidelity", "", Expect(), _kb_config(), PRICE_LIST_MD),
            )
    except Exception as error:
        bank["setup_error"] = f"{type(error).__name__}: {error}"
        bank["fixtures"] = fixtures
        report.write_text(json.dumps(bank, ensure_ascii=False, indent=2))
        print(f"Preflight failed; all attempts remain unstarted: {bank['setup_error']}", flush=True)
        return 1
    bank["fixtures"] = fixtures
    report.write_text(json.dumps(bank, ensure_ascii=False, indent=2))
    for attempt in attempts:
        if not sources_unchanged(frozen):
            bank["stopped"] = "source changed"
            break
        case = next(case for case in cases if case.name == attempt["case"])
        name = f"{case.name}-{attempt['repeat']}-{attempt['coach']}"
        attempt["status"] = "started"
        report.write_text(json.dumps(bank, ensure_ascii=False, indent=2))
        auth.refresh_if_needed()
        print(f"▶ {name}", flush=True)
        try:
            run = await bridge_run(
                auth,
                fixtures[case.fixture],
                f"{FREE_PREAMBLE_NO_HANGUP}\nЧастное задание: {case.agenda}",
                OpenAICaller(CallerModel.LIVE, cfg.eagerness, (), attempt["coach"]),
                [],
                cfg.telephony,
                cfg.snr_db,
            )
            save_bridge_run(
                run,
                cfg.output / name,
                {
                    "case": case.name,
                    "scenario_ids": case.scenario_ids,
                    "coach": attempt["coach"],
                    "agenda": case.agenda,
                },
            )
            attempt["caller_voice_usd"] = run.caller_voice_usd
            attempt["caller_coach_usd"] = run.caller_coach_usd
            attempt["caller_total_usd"] = run.caller_usd
            attempt["delegations"] = sum(event["type"] == "session.delegation.created" for event in run.caller_events)
            attempt["status"] = "instrument_error" if run.error else "completed"
            attempt["error"] = run.error
            if not sources_unchanged(frozen):
                bank["stopped"] = "source changed during call"
                attempt["status"] = "source_changed"
            if attempt["status"] == "completed":
                attempt["assessment_status"] = "started"
                utterances = await recognize_utterances(run)
                attempt["utterances"] = utterances
                attempt["fidelity"] = await assess_caller(run, case.stimuli, utterances)
                qualified = all(check["met"] for check in attempt["fidelity"].values())
                attempt["stimuli_qualified"] = qualified
                attempt["assessment_status"] = "completed"
                if qualified:
                    attempt["assistant_verdict"] = (await judge_goal(case.outcome, run.conv.dialogue)).model_dump()
            print(
                f"  {attempt['status']} fidelity={attempt.get('stimuli_qualified')} delegations={attempt['delegations']}",
                flush=True,
            )
        except Exception as error:
            if attempt["status"] == "completed":
                attempt["assessment_status"] = "error"
            else:
                attempt["status"] = "instrument_error"
            attempt["error"] = f"{type(error).__name__}: {error}"
            print(f"  {attempt['error']}", flush=True)
        report.write_text(json.dumps(bank, ensure_ascii=False, indent=2))
    report.write_text(json.dumps(bank, ensure_ascii=False, indent=2))
    print(f"Retained {len(attempts)} planned attempts in {report}")
    return int(
        any(
            attempt["status"] != "completed"
            or not attempt.get("stimuli_qualified")
            or not (attempt.get("assistant_verdict") or {}).get("passed")
            for attempt in attempts
        )
    )


def _print_suite_rates(title: str, summary: list[tuple[str, int, int, float | None]]) -> int:
    print(f"\n{'=' * 92}\n{title} PASS-RATES (pass = correct outcome; caller-side $ per scenario)\n{'=' * 92}")
    total = 0.0
    for name, p, n, spend in summary:
        flag = "✓" if p == n else ("⚠ FLAKY" if p else "✗ BROKEN")
        total = add_caller_cost(total, spend)
        print(f"  {name:<26} {p}/{n}  {flag:<9} {format_caller_cost(spend, 3)}")
    print(
        f"  {'—' * 40}\n  caller-side total: {format_caller_cost(total, 3)}  (reported usage estimate, not a provider bill; assistant leg excluded)"
    )
    worst = min((p / n for _, p, n, _ in summary), default=1.0)
    return 0 if worst >= 0.8 else 1


def _selftest() -> int:
    a = [(k * 0.04, "audio") for k in range(0, 26)]
    c = [(0.5 + k * 0.04, "caller_audio") for k in range(0, 26)]
    assert abs(score_emission_overlap(a, c) - 0.54) < 0.05
    assert score_emission_overlap(a, [(2.0 + k * 0.04, "caller_audio") for k in range(0, 10)]) == 0.0
    assert _score_beat("response_latency_ms", [(3.0, "audio")], {"a0.speech_end": 2.0}) == 1000
    early_marks = {"a0.speech_start": 1.0, "a0.speech_end": 2.0}
    assert _score_beat("response_latency_ms", [(1.5, "audio")], early_marks) == -500
    assert _score_beat("response_latency_ms", [], early_marks) is None
    pause_marks = {"a0.gap_start": 1.0, "a0.gap_end": 2.0, "a0.speech_end": 3.0}
    assert _score_beat("pause_audible_interruption", [(1.5, "user_off"), (4.0, "audio")], pause_marks) is False
    assert _score_beat("pause_audible_interruption", [(1.5, "audio")], pause_marks) is True
    assert grade("pause_audible_interruption", None) == "NO-REPLY"
    assert grade("response_latency_ms", -500) == "EARLY" and grade("response_latency_ms", 1000) == "PASS"
    assert _fmt_beat_value(-500) == "500ms early" and _fmt_beat_value(None) == "no-signal"
    assert (
        _score_beat(
            "barge_in_overlap_ms",
            [(t / 10, "audio") for t in range(0, 11)] + [(3.0, "audio")],
            {"a0.barge_start": 0.4},
        )
        == 600
    )

    usage = TokenUsage()
    usage.update_from_openai(
        {
            "input_token_details": {"audio_tokens": 1000, "text_tokens": 100},
            "output_token_details": {"audio_tokens": 2000},
        }
    )
    assert abs(caller_usd(usage) - (1000 * 32 + 100 * 4 + 2000 * 64) / 1e6) < 1e-6

    if not shutil.which("ffmpeg"):
        print("selftest OK (overlap scorer, beat scorers, caller cost tally; telephony SKIPPED — no ffmpeg)")
        return 0

    def _rms(pcm: bytes) -> float:
        return float(np.sqrt(np.mean((np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0) ** 2)))

    t = np.arange(PCM_RATE, dtype=np.float32) / PCM_RATE
    keep = telephony_degrade(s16(0.5 * np.sin(2 * np.pi * 400 * t)), None)
    drop = telephony_degrade(s16(0.5 * np.sin(2 * np.pi * 6000 * t)), None)
    noisy = telephony_degrade(s16(np.zeros(PCM_RATE, dtype=np.float32)), 10.0)
    assert abs(len(keep) - PCM_RATE * 2) < PCM_RATE // 10
    assert _rms(keep) > 0.3 and _rms(drop) < 0.05
    assert _rms(noisy) == 0.0
    print("selftest OK (overlap scorer, beat scorers, caller cost tally, telephony band-limit)")
    return 0


async def _smoke(eagerness: str, caller_model: CallerModel) -> int:
    if not CONFIG.OPENAI_API_KEY:
        sys.exit("OPENAI_API_KEY is empty — set it and retry.")
    url, headers = OpenAIRealtimeProvider().connection_params(CallerModel.REALTIME.value)
    if caller_model == CallerModel.LIVE:
        events = []
        started = False
        try:
            async with (
                asyncio.timeout(LIVE_START_TIMEOUT + LIVE_CLOSE_TIMEOUT),
                websockets.connect(LIVE_WS_URL, additional_headers=headers, max_size=None) as ws,
            ):
                await ws.send(
                    json.dumps(
                        live_session_start("Ты синтетический клиент для проверки связи", CALLER_VOICE, CallerCoach.OFF)
                    )
                )
                async for raw in ws:
                    event = json.loads(raw)
                    events.append(event)
                    if event.get("type") == "session.started":
                        started = True
                        await ws.send(json.dumps({"type": "session.close"}))
                    elif event.get("type") == "session.closed":
                        break
                    elif event.get("type") == "error":
                        print(f"✗ caller error: {event.get('error')}")
                        return 1
        except TimeoutError, websockets.ConnectionClosed:
            print("✗ GPT-Live startup/finalization was not confirmed")
            return 1
        cost = live_caller_cost(events)
        ok = started and cost is not None
        print(f"{'✓' if ok else '✗'} GPT-Live session startup/close; caller cost: {format_caller_cost(cost, 4)}")
        print("  Connectivity only; synthesis and caller fidelity are not exercised")
        return 0 if ok else 1
    audio_bytes, transcript, err = 0, "", None
    usage = None
    done = asyncio.Event()
    print(f"• connecting to {url.split('?')[0]} …", file=sys.stderr)
    async with websockets.connect(url, additional_headers=headers, max_size=None) as ws:
        td = {"type": "semantic_vad", "eagerness": eagerness, "create_response": False, "interrupt_response": True}
        await ws.send(
            json.dumps(
                build_openai_session_update(
                    model=CallerModel.REALTIME.value,
                    voice=CALLER_VOICE,
                    system_message=DIRECTOR_PREAMBLE,
                    tools=[HANG_UP_TOOL],
                    turn_detection=td,
                    arm_turn_detection=True,
                    audio_format=BROWSER_AUDIO_FORMAT,
                )
            )
        )
        await ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {
                                "type": "input_text",
                                "text": "[ЗАДАНИЕ: поздоровайся и коротко скажи, что хочешь записаться на стрижку]",
                            }
                        ],
                    },
                }
            )
        )
        await ws.send(json.dumps({"type": "response.create"}))

        async def recv() -> None:
            nonlocal audio_bytes, transcript, err, usage
            async for raw in ws:
                m = json.loads(raw)
                match m.get("type"):
                    case "response.output_audio.delta":
                        audio_bytes += len(base64.b64decode(m["delta"]))
                    case "response.output_audio_transcript.done":
                        transcript = m.get("transcript", "")
                    case "response.done":
                        usage = caller_usage((m.get("response") or {}).get("usage"))
                        done.set()
                        return
                    case "error":
                        err = (m.get("error") or {}).get("message") or str(m)
                        done.set()
                        return

        recv_task = asyncio.create_task(recv())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(done.wait(), timeout=30.0)
        recv_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await recv_task

    if err:
        print(f"✗ caller error: {err}")
        return 1
    secs = audio_bytes / (PCM_RATE * 2)
    print(f"✓ caller connected — said: {transcript!r}")
    tokens = "unknown" if usage is None else f"in_audio={usage.input_audio} out_audio={usage.output_audio}"
    print(f"  audio: {secs:.1f}s ({audio_bytes} B PCM24)   tokens: {tokens}")
    print(f"  caller cost: {format_caller_cost(caller_usd(usage), 4)}")
    return 0 if (transcript or audio_bytes) else 1


async def _main_async(suite: str, cfg: RunConfig) -> int:
    preflight()
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    runners = {
        "turn-taking": _run_turn_taking,
        "behavior": _run_behavior,
        "action": _run_action,
        "fidelity": _run_fidelity,
    }
    suites = [name for name in runners if name != "fidelity"] if suite == "all" else [suite]
    rc = 0
    for name in suites:
        rc = max(rc, await runners[name](API_BASE_URL, auth, cfg))
    return rc


def main() -> None:
    p = argparse.ArgumentParser(
        description="Bridge an OpenAI QA caller to the real local /web-call assistant (manual)."
    )
    p.add_argument("--suite", choices=["turn-taking", "behavior", "action", "fidelity", "all"], default="turn-taking")
    p.add_argument("--caller-model", type=CallerModel, choices=list(CallerModel), default=CallerModel.REALTIME)
    p.add_argument("--coach", type=CallerCoach, choices=list(CallerCoach), default=CallerCoach.OFF)
    p.add_argument("--output", type=Path, help="Retain each completed attempt's audio and events in a new directory")
    p.add_argument(
        "--compare-coach", action="store_true", help="Interleave voice-only and coached GPT-Live on the fidelity cases"
    )
    p.add_argument("--only", nargs="+", default=[], help="Run only these scenario names within the suite.")
    p.add_argument(
        "--eagerness",
        choices=["low", "medium", "high", "auto"],
        default="medium",
        help="Realtime-only semantic_vad eagerness; GPT-Live has no turn-detection setting.",
    )
    p.add_argument("--repeat", type=int, default=1, help="Runs per scenario (two stochastic models → report a rate).")
    p.add_argument(
        "--selftest", action="store_true", help="Verify the scorer + cost math on synthetic data (no network)."
    )
    p.add_argument(
        "--smoke", action="store_true", help="Cheap OpenAI-caller-only connectivity check (no assistant/dev-stack)."
    )
    p.add_argument("--trace", action="store_true", help="Dump the per-run event timeline + marks (debugging).")
    p.add_argument(
        "--telephony",
        action="store_true",
        help="Caller-only 8k degradation, not PSTN: free mode streams G.711; beat mode uses PCM resampling via ffmpeg.",
    )
    p.add_argument(
        "--snr", type=float, default=None, help="Telephony-band noise SNR in dB on top of --telephony (e.g. 10)."
    )
    args = p.parse_args()
    if args.suite == "fidelity" and (args.caller_model != CallerModel.LIVE or args.output is None):
        p.error("--suite fidelity requires --caller-model gpt-live-1 and --output")
    if args.compare_coach and args.suite != "fidelity":
        p.error("--compare-coach requires --suite fidelity")
    if args.coach != CallerCoach.OFF and (args.caller_model != CallerModel.LIVE or args.smoke):
        p.error("--coach requires GPT-Live continuous conversation mode")
    if args.selftest:
        sys.exit(_selftest())
    if args.smoke:
        sys.exit(asyncio.run(_smoke(args.eagerness, args.caller_model)))
    if args.snr is not None and not args.telephony:
        p.error("--snr needs --telephony (the noise rides on the 8k path).")
    if args.caller_model == CallerModel.LIVE and args.suite in {"turn-taking", "all"}:
        p.error("GPT-Live has no utterance-completed event; use the continuous behavior/action suites")
    if args.repeat < 1:
        p.error("--repeat must be positive")

    cfg = RunConfig(
        only=args.only,
        eagerness=args.eagerness,
        repeat=args.repeat,
        trace=args.trace,
        telephony=args.telephony,
        snr_db=args.snr,
        caller_model=args.caller_model,
        coach=args.coach,
        output=args.output,
        compare_coach=args.compare_coach,
    )
    sys.exit(asyncio.run(_main_async(args.suite, cfg)))


if __name__ == "__main__":
    main()

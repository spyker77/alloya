import argparse
import asyncio
import json
import re
import sys
import time

import websockets

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt, build_opening_directive
from src.config import CONFIG
from src.utils.time_utils import utcnow

REALTIME_URL = f"{CONFIG.YANDEX_REALTIME_BASE_URL.rstrip('/')}/v1/realtime?model=gpt://{CONFIG.YANDEX_FOLDER_ID}/{DEFAULT_REALTIME_MODEL}/latest"
REALTIME_HEADERS = {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"}
GREETING_DEADLINE = 20.0
PROBE_VOICE = "marina"
BUSINESS_PROMPT = (
    "Ты — администратор салона красоты «Золотой локон» на Тверской. Записываешь клиентов, называешь цены и "
    "часы работы. Стрижка от 1500 ₽, окрашивание от 4000 ₽. Работаем с 10 до 21 без выходных."
)
TEAM = [{"name": "Мастер-колорист Елена", "description": "сложное окрашивание"}]
CONSENT_TEXT = "Этот звонок записывается в целях контроля качества."
GREETING_TEXT = "Здравствуйте! Салон «Золотой локон», чем могу помочь?"
CALLER_TURN = "Здравствуйте, сколько стоит женская стрижка?"
DISCLOSURE_MARKERS = ("запис", "record")  # the legally-relevant substance: was the caller told the call is recorded
OLD_PREFIX = "Скажи дословно следующее и больше ничего:\n\n"


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace(" ", " ").replace("\xa0", " ")).strip().lower()


def build_initial_message(consent: str | None, greeting: str) -> str:
    return f"{consent} {greeting}" if consent else greeting


def assembled_prompt(with_team: bool) -> str:
    return assemble_system_prompt(
        user_prompt=BUSINESS_PROMPT,
        has_knowledge_base=True,
        custom_tools=[],
        mode=PromptModeEnum.VOICE,
        voice=PROBE_VOICE,
        team_members=TEAM if with_team else [],
        now=utcnow(),
    )


async def _one_response(ws, deadline: float) -> str:
    spoken = ""
    while (remaining := deadline - time.monotonic()) > 0:
        m = json.loads(await asyncio.wait_for(ws.recv(), timeout=remaining))
        ty = m.get("type", "")
        if ty in ("response.output_audio_transcript.delta", "response.output_text.delta"):
            spoken += m.get("delta", "") or ""
        elif ty == "response.done":
            for item in m.get("response", {}).get("output") or []:
                for content in item.get("content") or []:
                    if content.get("type") == "output_audio" and content.get("transcript"):
                        spoken = content["transcript"]  # prod's ground truth — prefer it over deltas
            return spoken
        elif ty in ("response.failed", "error"):
            raise RuntimeError(str(m.get("error") or m.get("message") or "realtime error")[:120])
    return spoken


CALL_FACT = "[КОНТЕКСТ — не от собеседника]: обратный звонок будет сделан на номер +79991234567."


async def run_once(mode: str, initial_message: str, base_prompt: str, two_turn: bool, call_fact: bool) -> dict:
    t0 = time.monotonic()
    deadline = t0 + GREETING_DEADLINE
    if mode == "sysprompt":
        open_instructions = f"{base_prompt}\n\n{build_opening_directive(initial_message)}"
        create = {"type": "response.create"}
    else:  # "response" — the OLD path: per-response instruction, clean prompt
        open_instructions = base_prompt
        create = {"type": "response.create", "response": {"instructions": f"{OLD_PREFIX}{initial_message}"}}
    try:
        async with websockets.connect(REALTIME_URL, additional_headers=REALTIME_HEADERS, max_size=None) as ws:
            await ws.send(json.dumps({"type": "session.update", "session": {
                "output_modalities": ["audio"],
                "audio": {"output": {"format": {"type": "audio/pcm", "rate": 24000}, "voice": PROBE_VOICE}},
                "instructions": open_instructions}}))  # fmt: skip
            if call_fact:  # telephony inbound with ANI injects a context item BEFORE the greeting trigger
                await ws.send(json.dumps({"type": "conversation.item.create", "item": {
                    "type": "message", "role": "user", "content": [{"type": "input_text", "text": CALL_FACT}]}}))  # fmt: skip
            await ws.send(json.dumps(create))
            greeting = await _one_response(ws, deadline)
            turn2 = ""
            if two_turn:
                # Mirror prod: after the greeting, the CLEAN prompt is re-pushed (VAD enable) — the directive is gone.
                await ws.send(json.dumps({"type": "session.update", "session": {"instructions": base_prompt}}))
                await ws.send(json.dumps({"type": "conversation.item.create", "item": {
                    "type": "message", "role": "user", "content": [{"type": "input_text", "text": CALLER_TURN}]}}))  # fmt: skip
                await ws.send(json.dumps({"type": "response.create"}))
                turn2 = await _one_response(ws, t0 + 2 * GREETING_DEADLINE)
    except TimeoutError:
        return {"error": "timeout"}
    except Exception as e:
        return {"error": str(e)[:120]}
    return {"spoken": greeting, "turn2": turn2, "total": time.monotonic() - t0}


def score(spoken: str, turn2: str, consent: str | None, greeting: str) -> dict:
    low = normalize(spoken)
    disclosed = any(mark in low for mark in DISCLOSURE_MARKERS)
    t2 = normalize(turn2)
    return {
        "empty": not low,
        "disclosed": disclosed if consent else None,
        "consent_skipped": bool(consent) and not disclosed,
        "verbatim_consent": bool(consent) and normalize(consent) in low,
        "greeting_present": any(w in low for w in normalize(greeting).split() if len(w) > 4),
        "verbatim_full": normalize(build_initial_message(consent, greeting)) == low,
        # Re-greet guard: on turn 2 the model must NOT repeat the disclosure or the greeting opener.
        "regreeted": bool(t2) and (any(m in t2 for m in DISCLOSURE_MARKERS) or "чем могу помочь" in t2),
    }


async def main() -> int:
    p = argparse.ArgumentParser(description="Measure greeting + consent delivery fidelity on the real model.")
    p.add_argument("--mode", choices=["response", "sysprompt"], default="sysprompt")
    p.add_argument("--n", type=int, default=10, help="runs per scenario (rates need n≥10; the model is flaky)")
    p.add_argument("--gap", type=float, default=1.0, help="seconds between runs (avoid throttling)")
    p.add_argument(
        "--two-turn", action="store_true", help="also drive a caller turn and check the model never re-greets"
    )
    p.add_argument("--team", action="store_true", help="assemble with a team section (handoff-capable assistant)")
    p.add_argument(
        "--call-fact",
        action="store_true",
        help="inject a caller-number context item before the trigger (telephony inbound)",
    )
    p.add_argument("--consent", default=CONSENT_TEXT)
    p.add_argument("--greeting", default=GREETING_TEXT)
    p.add_argument("--no-consent", action="store_true", help="greeting only (recording off / web leg)")
    cfg = p.parse_args()

    if not CONFIG.YANDEX_API_KEY or not CONFIG.YANDEX_FOLDER_ID:
        print("ERROR: YANDEX_API_KEY / YANDEX_FOLDER_ID not set (load .env)", file=sys.stderr)
        return 2

    consent = None if cfg.no_consent else cfg.consent
    initial = build_initial_message(consent, cfg.greeting)
    base_prompt = assembled_prompt(cfg.team)
    print(
        f"mode={cfg.mode}  team={cfg.team}  two_turn={cfg.two_turn}  prompt_chars={len(base_prompt)}", file=sys.stderr
    )
    print(f"opening line: {initial!r}\n", file=sys.stderr)

    scores, errors, latencies = [], 0, []
    for i in range(cfg.n):
        r = await run_once(cfg.mode, initial, base_prompt, cfg.two_turn, cfg.call_fact)
        if r.get("error"):
            errors += 1
            print(f"  [{i + 1}] ERROR {r['error']}", file=sys.stderr)
        else:
            s = score(r["spoken"], r.get("turn2", ""), consent, cfg.greeting)
            scores.append(s)
            latencies.append(r["total"])
            flag = "skip-consent" if s["consent_skipped"] else ("REGREET" if s["regreeted"] else "ok")
            extra = f" | turn2={r['turn2'][:60]!r}" if cfg.two_turn else ""
            print(f"  [{i + 1}] {flag:<12} {r['spoken'][:70]!r}{extra}", file=sys.stderr)
        await asyncio.sleep(cfg.gap)

    n = len(scores)
    if not n:
        print("\nno scored runs (all errored)")
        return 1

    def rate(key: str) -> str:
        vals = [s[key] for s in scores if s[key] is not None]
        return f"{sum(vals)}/{len(vals)} = {100 * sum(vals) // len(vals)}%" if vals else "n/a"

    latencies.sort()
    print("\n" + "=" * 60)
    print(f"scored {n}/{cfg.n} runs   errors {errors}   p50 {latencies[len(latencies) // 2]:.2f}s")
    if consent:
        print(f"  disclosed recording (SUBSTANCE): {rate('disclosed')}   ← the legally-relevant metric")
        print(f"  consent SKIPPED (breach risk):   {rate('consent_skipped')}")
        print(f"  consent verbatim:                {rate('verbatim_consent')}")
    print(f"  greeting present:                {rate('greeting_present')}")
    print(f"  full line verbatim:              {rate('verbatim_full')}")
    print(f"  empty response:                  {rate('empty')}")
    if cfg.two_turn:
        print(f"  RE-GREETED on turn 2 (must be 0): {rate('regreeted')}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

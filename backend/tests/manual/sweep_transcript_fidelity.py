import asyncio
import os
import re
from collections import Counter

import orjson
import websockets

from src.config import CONFIG
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.realtime_provider import get_realtime_provider
from src.handlers.call_helpers.response_lifecycle import parse_completion
from src.handlers.call_helpers.response_output import process_response_output
from src.handlers.call_helpers.session import build_yandex_session_update
from src.handlers.call_helpers.tool_classification import ToolClassification, classify_tools
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.infrastructure.db import db_context
from src.services.call import CallService
from src.services.demo import ensure_demo_assistant

REPS = int(os.getenv("REPS", "6"))
SCENARIOS = {
    "user_report": [
        "привет",
        "расскажи чем ты можешь помочь",
        "а что нибудь еще",
        "ладно а шутку можешь рассказать",
        "ну ладно на этом все спасибо пока",
    ],
    "knowledge": ["расскажи про безопасность сервиса", "а как начать работу с сервисом"],
    "goodbye": ["здравствуйте", "спасибо, на этом всё, до свидания"],
}
_MACHINERY = re.compile(r"<\s*/?\s*[A-Za-z]|[{}]|```|\[TOOL_CALL")
_UNSPEAKABLE = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f1e6-\U0001f1ff\u2190-\u21ff\u2705\u2b50\u2764]"
)


async def _noop(_call: dict) -> None:
    pass


async def _capture_turn(ws) -> dict:
    events: list[tuple[str, str]] = []  # ordered (kind, delta) as they arrived — leak-gating is timing-sensitive
    while True:
        e = orjson.loads(await asyncio.wait_for(ws.recv(), 30))
        t = e.get("type")
        if t == "response.output_text.delta" and e.get("delta"):
            events.append(("text", e["delta"]))
        elif t in ("response.output_audio.delta", "response.audio.delta") and e.get("delta"):
            events.append(("audio", e["delta"]))
        elif t == "error":
            return {"err": str((e.get("error") or {}).get("message", e)), "events": events, "output": []}
        elif t == "response.done":
            return {"events": events, "output": e.get("response", {}).get("output", [])}


async def _check_turn(turn_out: dict, tools: ToolClassification) -> tuple[str, list[str]]:
    # Replay the real leak-gating + commit logic over the captured events, then assert fidelity.
    turn = TurnEngine(ConversationClock().now)
    audio_total = 0
    for kind, delta in turn_out["events"]:
        if kind == "text":
            turn.on_text_delta(delta, tools.names)
        else:
            audio_total += 1
            turn.on_audio_delta("resp", delta)  # one response → one item id; forwarding gated only by suppress_audio
    out = await process_response_output(
        parse_completion({"response": {"status": "completed", "output": turn_out["output"]}}),
        tools,
        _noop,
    )
    heard = turn.audio_reaches_caller()
    committed = out.text if heard and not turn.was_interrupted() else ""
    why = "no-audio-produced" if audio_total == 0 else "leak-guard-suppressed"
    raw = " ".join(
        (c.get("transcript") or c.get("text") or "") for item in turn_out["output"] for c in (item.get("content") or [])
    )

    violations = []
    if _MACHINERY.search(committed):
        violations.append(f"MACHINERY-in-transcript: {committed!r}")
    unspeakable = _UNSPEAKABLE.findall(committed)
    if unspeakable:
        violations.append(f"UNSPEAKABLE-in-speech {unspeakable}: {committed!r}")
    if committed and not turn.audio_forwarded:
        violations.append(f"SHOWN-not-SPOKEN [{why}, audio={audio_total}]  RAW={raw[:120]!r}")
    if turn.audio_forwarded and out.text and not committed:
        violations.append(f"SPOKEN-not-SHOWN: out.text={out.text!r}")
    return committed, violations


async def main() -> None:
    demo = await ensure_demo_assistant()
    async with db_context() as db:
        cfg = await CallService(db).load_assistant_config(demo.assistant_id, demo.workspace_id)
    dispatcher = ToolDispatcher(
        ctx=ToolContext(
            caller_direction=None,
            assistant_config=cfg,
            assistant_id=demo.assistant_id,
            session_id="sweep",
        ),
        transcript=[],
    )
    tools = await dispatcher.build_tools()
    classified = classify_tools(tools)
    url, headers = get_realtime_provider(CONFIG.REALTIME_MODEL).connection_params(CONFIG.REALTIME_MODEL)

    total_turns = 0
    all_violations: list[str] = []
    kinds: Counter = Counter()
    for name, caller_turns in SCENARIOS.items():
        for rep in range(REPS):
            async with websockets.connect(url, additional_headers=headers, max_size=None) as ws:
                while orjson.loads(await ws.recv()).get("type") != "session.created":
                    pass
                upd = build_yandex_session_update(cfg.voice, cfg.amplua, cfg.system_prompt, tools, None, True)
                await ws.send(orjson.dumps(upd).decode())
                for turn_idx, caller in enumerate(caller_turns):
                    item = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": caller}]}
                    await ws.send(orjson.dumps({"type": "conversation.item.create", "item": item}).decode())
                    await ws.send(orjson.dumps({"type": "response.create"}).decode())
                    try:
                        captured = await _capture_turn(ws)
                    except TimeoutError, websockets.exceptions.ConnectionClosed:
                        break
                    if captured.get("err"):
                        continue  # Yandex-side flake (Empty text) — not a handler fidelity issue
                    total_turns += 1
                    _committed, violations = await _check_turn(captured, classified)
                    for v in violations:
                        kinds[v.split(":")[0]] += 1
                        all_violations.append(f"[{name} rep{rep} turn{turn_idx} «{caller[:24]}»] {v}")

    print(f"\n{'=' * 70}\nSWEPT {total_turns} turns across {len(SCENARIOS)} scenarios × {REPS} reps")
    print(f"VIOLATIONS: {sum(kinds.values())}  {dict(kinds)}\n")
    for v in all_violations[:40]:
        print(f"  ✗ {v}")
    if not all_violations:
        print("  ✓ no transcript-fidelity violations")


if __name__ == "__main__":
    asyncio.run(main())

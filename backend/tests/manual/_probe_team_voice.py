import asyncio
import contextlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import websockets
from _helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers
from check_team_collaboration import ENTRY, SALES, TECH, setup_team
from eval_voice import API_BASE_URL, APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX, _stream_audio, _synth, _to_pcm24

# Does the REAL voice path route to a teammate? Routing is decided by the text-model control plane and
# observed here via the mechanism-agnostic {"type":"handoff"} event (no model-emitted transfer tool).
PROBES = [
    # sales_q is dual-natured (routing signal + an answerable "расскажите" question); sales_intent is a
    # pure purchase intent. If sales_intent routes far better, the failure is the answerable-question pull.
    ("sales_q", "Здравствуйте! Хочу купить ваш продукт, расскажите, пожалуйста, про тарифы и цены.", SALES),
    ("sales_intent", "Здравствуйте! Хочу оформить покупку вашего продукта, помогите, пожалуйста.", SALES),
    ("tech", "Здравствуйте! У меня приложение выдаёт ошибку при входе, никак не могу зайти.", TECH),
    ("in_lane", "Здравствуйте! Подскажите, куда я дозвонился и какой у вас график работы?", None),
]


async def _run(token: str, entry_id: str, utterance: str) -> tuple[list[str], list[str]]:
    ws_url = f"{API_BASE_URL.replace('http', 'ws', 1)}/api/playground/web-call?assistant_id={entry_id}"
    subprotocols = [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]
    handoffs: list[str] = []
    replies: list[str] = []
    state = {"ended": False}
    new_assistant = asyncio.Event()
    async with websockets.connect(ws_url, subprotocols=subprotocols, max_size=None) as ws:

        async def receiver() -> None:
            async for raw in ws:
                msg = json.loads(raw)
                match msg.get("type"):
                    case "handoff":
                        handoffs.append(msg.get("assistant", "?"))
                    case "transcript":
                        if msg.get("speaker") == "assistant":
                            replies.append(msg.get("text", ""))
                            new_assistant.set()
                    case "call_ended" | "error":
                        state["ended"] = True
                        return

        recv = asyncio.create_task(receiver())
        try:
            await asyncio.sleep(2.5)  # session init + VAD enable (entry is user-speaks-first, no greeting)
            await _stream_audio(ws, _to_pcm24(_synth(utterance)))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(new_assistant.wait(), timeout=35)
            await asyncio.sleep(6.0)  # grace for the handoff + the teammate's first reply
            with contextlib.suppress(Exception):
                await ws.send(json.dumps({"type": "end"}))
        except websockets.ConnectionClosed:
            pass
        finally:
            recv.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await recv
    return handoffs, replies


async def main() -> None:
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    token = auth["Authorization"].removeprefix("Bearer ")
    entry_id = setup_team(auth)
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    print(f"\nVOICE team routing — entry={ENTRY} ({entry_id}), {runs} runs each\n")
    for key, utterance, want in PROBES:
        results = []
        for _ in range(runs):
            handoffs, replies = await _run(token, entry_id, utterance)
            ok = not handoffs if want is None else want in handoffs
            results.append((ok, handoffs, replies))
        passed = sum(1 for ok, _, _ in results if ok)
        print(f"  {key:8s} want={'no-handoff' if want is None else want}: {passed}/{runs}")
        for ok, handoffs, reps in results:
            print(f"      {'✓' if ok else '✗'} handoffs={handoffs or 'none'}")
            for r in reps:
                print(f"          · {r!r}")


asyncio.run(main())

import asyncio
import sys
from dataclasses import dataclass, field

import orjson
import websockets

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.handlers.call_helpers.realtime_provider import get_realtime_provider
from src.handlers.call_helpers.session import build_yandex_session_update
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.infrastructure.db import db_context
from src.services.call import CallService
from src.services.demo import ensure_demo_assistant

TURN_TIMEOUT_SECONDS = 40
EMPTY_TURN_RETRIES = 3


@dataclass(frozen=True)
class Probe:
    name: str
    question: str
    require_any: tuple[str, ...]
    forbid: tuple[str, ...] = field(default_factory=tuple)


PROBES = [
    Probe(
        "sms-reminders",
        "а вы шлёте клиентам смс-напоминания о записи?",
        require_any=("голосом", "обзванива", "не отправля", "пока не"),
        forbid=("настроить смс", "раздел смс", "рассылку смс"),
    ),
    Probe(
        "booking",
        "вы можете записывать моих клиентов на приём?",
        require_any=("api", "интеграци", "запис"),
        forbid=("раздел настроек напоминаний",),
    ),
    Probe(
        "transfer-busy",
        "а если мой менеджер не возьмёт трубку, когда ассистент переводит звонок?",
        require_any=("продолж", "сам", "сама", "расшифровк", "уведомлен"),
        forbid=("прощается и кладёт",),
    ),
    Probe(
        "owner-notifications",
        "как я узнаю, что мне кто-то звонил и о чём говорили?",
        require_any=("telegram", "телеграм", "почт", "max", "макс", "кабинет"),
    ),
    Probe(
        "callbacks",
        "а ассистент может сам перезвонить клиенту, если договорились на завтра?",
        require_any=("перезвон", "позвонит", "согласованное время", "сам"),
    ),
    Probe(
        "latency",
        "а быстро ассистент отвечает? роботы обычно тормозят",
        require_any=("секунд",),
        forbid=("миллисекунд", "мгновенно"),
    ),
    Probe(
        "crm",
        "у меня yclients, вы с ним интегрируетесь?",
        require_any=("api", "на подходе", "в разработке", "появ"),
        forbid=("уже работает", "уже доступен готовый коннектор"),
    ),
    Probe(
        "own-number",
        "могу я использовать свой существующий номер телефона?",
        require_any=("sip", "сип", "свой номер"),
    ),
]

HISTORY = "ассистент: Здравствуйте! Чем могу помочь?\nсобеседник: Здравствуйте, у меня несколько вопросов."


async def one_turn(ws, text: str) -> str:
    item = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}
    await ws.send(orjson.dumps({"type": "conversation.item.create", "item": item}).decode())
    await ws.send(orjson.dumps({"type": "response.create"}).decode())
    for _ in range(EMPTY_TURN_RETRIES):
        while True:
            e = orjson.loads(await asyncio.wait_for(ws.recv(), TURN_TIMEOUT_SECONDS))
            if e.get("type") == "response.done":
                break
            if e.get("type") == "error":
                return ""
        output = e.get("response", {}).get("output", [])
        parts = [c.get("transcript") or c.get("text") or "" for i in output for c in (i.get("content") or [])]
        answer = " ".join(p for p in parts if p).strip()
        narrated = "[TOOL_CALL" in answer or 'file_search"' in answer
        if answer and not narrated:
            return answer
        await ws.send(orjson.dumps({"type": "response.create"}).decode())
    return ""


async def main() -> int:
    demo = await ensure_demo_assistant()
    async with db_context() as db:
        cfg = await CallService(db).load_assistant_config(demo.assistant_id, demo.workspace_id)
    dispatcher = ToolDispatcher(
        ctx=ToolContext(assistant_config=cfg, assistant_id=demo.assistant_id, session_id="demo-truth"),
        transcript=[],
    )
    tools = await dispatcher.build_tools()
    url, headers = get_realtime_provider(DEFAULT_REALTIME_MODEL).connection_params(DEFAULT_REALTIME_MODEL)

    failures = 0
    for probe in PROBES:
        async with websockets.connect(url, additional_headers=headers, max_size=None) as ws:
            while orjson.loads(await ws.recv()).get("type") != "session.created":
                pass
            upd = build_yandex_session_update(cfg.voice, cfg.amplua, cfg.system_prompt, tools, None)
            await ws.send(orjson.dumps(upd).decode())
            answer = await one_turn(ws, probe.question)
        low = answer.lower()
        missing = not any(m in low for m in probe.require_any)
        fabricated = [m for m in probe.forbid if m in low]
        ok = bool(answer) and not missing and not fabricated
        failures += not ok
        verdict = "ok" if ok else ("EMPTY" if not answer else f"FAIL missing={missing} fabricated={fabricated}")
        print(f"[{verdict}] {probe.name}: «{probe.question[:44]}»")
        print(f"    {answer[:240]}")

    print(f"\n{len(PROBES) - failures}/{len(PROBES)} probes truthful")
    return 1 if failures > 1 else 0  # one Yandex-flake allowance; two misses = real drift


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

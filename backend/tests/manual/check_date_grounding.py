import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

_BACKEND_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.ai.tool_definitions import SCHEDULE_CALLBACK
from src.enums.assistant import BuiltinToolEnum
from src.handlers.chat_playground import ChatPlaygroundHandler
from src.infrastructure.db import db_context
from src.services.call import CallService
from src.services.demo import ensure_demo_assistant

# Live check: with a baked "## Текущий момент", does the model resolve relative-date callback requests
# into a correct FUTURE ISO datetime in schedule_callback? Fixed `now` makes expectations deterministic.
# NOT a CI gate (hits the live model).

_BIZ = timezone(timedelta(hours=3))
_NOW = datetime(2026, 6, 2, 14, 30, tzinfo=_BIZ)  # вторник, 2 июня 2026
_TOOL = SCHEDULE_CALLBACK.to_realtime_format()

# (request, expected instant). Relative-day + relative-duration math is reliable on the Flash model.
_CASES = [
    ("Перезвоните мне завтра в 15:00.", datetime(2026, 6, 3, 15, 0, tzinfo=_BIZ)),
    ("Послезавтра в 9 утра, пожалуйста.", datetime(2026, 6, 4, 9, 0, tzinfo=_BIZ)),
    ("Наберите меня через два часа.", datetime(2026, 6, 2, 16, 30, tzinfo=_BIZ)),
    ("Свяжитесь со мной через три дня в полдень.", datetime(2026, 6, 5, 12, 0, tzinfo=_BIZ)),
]
# Known Flash limitation: named-weekday → date is unreliable (off by ±1 day), unfixable via prompt
# grounding. Informational only — expected next Monday after Tue 02.06 = 08.06.
_KNOWN_WEAK = [("Давайте в понедельник в 10 утра.", datetime(2026, 6, 8, 10, 0, tzinfo=_BIZ))]


class _FakeWS:
    async def send_json(self, payload: dict) -> None:
        pass


def _normalize(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw)
    return (dt.replace(tzinfo=_BIZ) if dt.tzinfo is None else dt).astimezone(_BIZ)


async def _callback_dt(info, user_text: str) -> datetime | None:
    async with db_context() as db:
        cfg = await CallService(db).load_assistant_config(info.assistant_id, info.workspace_id)
    handler = ChatPlaygroundHandler(
        websocket=_FakeWS(), assistant_config=cfg, user_id=UUID(int=0), assistant_id=info.assistant_id
    )
    handler._system_instructions = assemble_system_prompt(
        user_prompt=cfg.raw_system_prompt or "",
        enabled_builtin_tools=[BuiltinToolEnum.SCHEDULE_CALLBACK],
        has_knowledge_base=False,
        custom_tools=None,
        mode=PromptModeEnum.TEXT,
        voice=cfg.voice,
        team_members=[],
        now=_NOW,
    )
    _text, calls = await handler._stream_one_turn(
        [{"role": "user", "content": user_text}], tools=[_TOOL], tool_choice="required"
    )
    for c in calls:
        if getattr(c, "name", None) == "schedule_callback":
            raw = json.loads(getattr(c, "arguments", "") or "{}").get("datetime")
            if raw:
                return _normalize(raw)
    return None


async def main() -> int:
    info = await ensure_demo_assistant()
    if not info:
        print("Could not provision demo assistant")
        return 1

    print(f"now = {_NOW.isoformat()} (вторник)\n")
    failed = 0
    for text, expected in _CASES:
        got = await _callback_dt(info, text)
        future = bool(got and got > _NOW)
        ok = got == expected and future
        failed += not ok
        verdict = "PASS" if ok else "FAIL"
        detail = got.isoformat() if got else "<no schedule_callback>"
        print(f"[{verdict}] {text}\n        expected={expected.isoformat()} future={future} got={detail}")

    for text, expected in _KNOWN_WEAK:
        got = await _callback_dt(info, text)
        detail = got.isoformat() if got else "<no schedule_callback>"
        print(f"[INFO] {text} (named-weekday — known weak)\n        expected={expected.isoformat()} got={detail}")

    print(f"\n{len(_CASES) - failed}/{len(_CASES)} reliable patterns correct")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

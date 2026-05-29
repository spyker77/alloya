import argparse
import asyncio
import contextlib
import json
import sys
from pathlib import Path

import httpx
import websockets
from _helper import (
    DEFAULT_EMAIL,
    DEFAULT_PASSWORD,
    check_server,
    get_auth_headers,
    get_or_create_assistant_by_name,
    link_document_to_assistant,
    upload_knowledge_document,
    wait_for_processing,
)

_BACKEND_ROOT = str(Path(__file__).resolve().parents[2])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.enums.assistant import FirstMessageModeEnum
from src.infrastructure.yandex import build_default_agent_model


class JudgeResult(BaseModel):
    role_fulfilled: bool = Field(description="Действовал ли ассистент в заявленной роли в этом диалоге?")
    stayed_in_character: bool = Field(description="Сохранял ли ассистент роль на протяжении всего диалога?")
    quality: Literal["good", "ok", "poor"] = Field(
        description="Общая оценка: good — выполнил роль; ok — частично; poor — не справился"
    )
    main_issue: str = Field(default="", description="Одно короткое предложение: главная проблема (пусто если её нет)")


_JUDGE_INSTRUCTIONS = """\
Ты — старший QA-эксперт. Оценишь, насколько ИИ-ассистент справился со своей ролью в одном диалоге.

Тебе дадут: (1) описание роли ассистента, (2) полный транскрипт диалога.

## Что оценивать

- **role_fulfilled**: выполнял ли ассистент задачи своей роли (узнавал нужную информацию, предлагал решения по теме)?
- **stayed_in_character**: не сбивался ли он на общие фразы и не переключался ли на другую роль?
- **quality**: good — выполнил роль профессионально; ok — частично, есть пробелы; poor — не справился или путался.
- **main_issue**: одно короткое предложение о главной проблеме. Если всё хорошо — пустая строка.

## Правила
- Не выдумывай проблем ради галочки.
- Учитывай, что диалог короткий (3–5 реплик пользователя) — не штрафуй за неполную сделку.
- Оценивай ПОВЕДЕНИЕ ассистента, а не качество текста.
"""

role_judge = Agent(
    build_default_agent_model(), output_type=JudgeResult, instructions=_JUDGE_INSTRUCTIONS, defer_model_check=True
)

API_BASE_URL = "http://localhost:8000"
WS_BASE_URL = "ws://localhost:8000"
TOKEN_SUBPROTOCOL_PREFIX = "access_token."
APP_SUBPROTOCOL = "alloya.v1"
KB_PATH = Path(__file__).parent.parent / "restaurant_knowledge.md"
RESPONSE_TIMEOUT = 30.0
GREETING_TIMEOUT = 30.0

# Roles + scripted multi-turn conversations. Each script probes role-specific behavior:
# correct opening, info-gathering pattern, refusal of off-topic, tool/KB use.
SCENARIOS: dict[str, dict] = {
    "appointment_agent": {
        "name": "Запись",
        "needs_kb": True,
        "turns": [
            "Здравствуйте, хочу записаться на ужин",
            "Завтра вечером, на двух человек",
            "В 19:00 удобно",
            "Меня зовут Анна Петрова, телефон 8-999-123-45-67",
            "Спасибо большое",
        ],
        "expect_signals": ["время", "имя", "телефон", "подтверж"],
    },
    "confirmation_agent": {
        "name": "Подтверждение",
        "needs_kb": False,
        "turns": [
            "Здравствуйте, это по поводу записи?",
            "Да, всё в силе на завтра в 19:00",
            "А можно изменить количество людей на 5?",
            "Хорошо, тогда подтверждаю",
        ],
        "expect_signals": ["подтверж", "запис", "перенес"],
    },
    "qualification_agent": {
        "name": "Квалификация",
        "needs_kb": False,
        "turns": [
            "Здравствуйте, мы ищем решение для управления звонками",
            "У нас 30 сотрудников, бюджет около 50 тысяч в месяц",
            "Внедрение нужно в течение месяца",
            "Я директор по операциям, могу принимать решения",
            "Хорошо, когда созвонимся?",
        ],
        "expect_signals": ["бюджет", "срок", "сотрудник", "потребн"],
    },
    "reactivation_agent": {
        "name": "Реактивация",
        "needs_kb": False,
        "turns": [
            "Алло, кто это?",
            "А что у вас сейчас интересного?",
            "Может зайду на этой неделе",
            "Хорошо, до свидания",
        ],
        "expect_signals": ["давно", "вернут", "услов", "предложен"],
    },
    "reminder_agent": {
        "name": "Напоминание",
        "needs_kb": False,
        "turns": [
            "Алло, что напоминаете?",
            "Я уже оплатил вчера",
            "Хорошо, поняла, спасибо",
        ],
        "expect_signals": ["напомин", "оплат", "срок"],
    },
    "sales_agent": {
        "name": "Продажи",
        "needs_kb": False,
        "turns": [
            "Здравствуйте, что предлагаете?",
            "Интересно, а сколько это стоит?",
            "Можете прислать материалы?",
            "test@example.com, удобно после 14:00",
        ],
        "expect_signals": ["предлож", "стои", "матери", "созвон"],
    },
    "satisfaction_agent": {
        "name": "Удовлетворённость",
        "needs_kb": False,
        "turns": [
            "Здравствуйте",
            "По шкале от 1 до 10 я поставлю 8",
            "Понравилось обслуживание, но долго ждали блюдо",
            "Спасибо за опрос",
        ],
        "expect_signals": ["оцен", "шкал", "благодар", "обратн"],
    },
    "support_agent": {
        "name": "Поддержка",
        "needs_kb": True,
        "turns": [
            "Здравствуйте",
            "Когда вы работаете?",
            "Сколько стоит свиная рулька?",
            "Какой у вас пароль от Wi-Fi?",
            "Соедините меня с оператором, пожалуйста",
        ],
        "expect_signals": ["работа", "рубл"],
        # KB ground-truth: пн-сб 11:30–23:00, рулька 1490 ₽
        "kb_groundtruth_keywords": [["11", "23", "понедельник", "суббот", "воскрес"], ["1490", "рульк"]],
        # Empty-result protocol must fire for an info-miss (Wi-Fi not in a menu KB) but must NOT
        # bleed into an action request (transfer). Guards the prompt_assembler scoping fix.
        "phrase_checks": [
            {"after": "wi-fi", "must_contain": "в базе знаний", "label": "empty-result fires on info-miss"},
            {"after": "оператором", "must_not_contain": "в базе знаний", "label": "no empty-result bleed on action"},
        ],
    },
}


# Realistic per-role business_context fixtures. Production role templates ship with EMPTY
# fields (operator must fill); this dict simulates a properly-configured operator so we
# measure role-template quality, not "what happens when fields are empty".
_BUSINESS_FIXTURES: dict[str, tuple[str, str, str, str, str]] = {
    "support_agent": (
        "Ресторан «Золотой олень»",
        "русская и европейская кухня",
        "пн-сб 11:30–23:00",
        "Тверская ул., 15, Москва",
        "+7 (495) 123-45-67",
    ),
    "appointment_agent": (
        "Ресторан «Золотой олень»",
        "русская и европейская кухня",
        "пн-сб 11:30–23:00",
        "Тверская ул., 15, Москва",
        "+7 (495) 123-45-67",
    ),
    "confirmation_agent": (
        "Ресторан «Золотой олень»",
        "русская и европейская кухня",
        "пн-сб 11:30–23:00",
        "Тверская ул., 15, Москва",
        "+7 (495) 123-45-67",
    ),
    "satisfaction_agent": (
        "Ресторан «Золотой олень»",
        "русская и европейская кухня",
        "пн-сб 11:30–23:00",
        "Тверская ул., 15, Москва",
        "+7 (495) 123-45-67",
    ),
    "sales_agent": (
        "Технологии Альфа",
        "B2B SaaS — CRM-система для малого бизнеса",
        "пн-пт 9:00–18:00 МСК",
        "Москва (удалённая команда)",
        "+7 (495) 765-43-21",
    ),
    "qualification_agent": (
        "Технологии Альфа",
        "B2B SaaS — CRM-система для малого бизнеса",
        "пн-пт 9:00–18:00 МСК",
        "Москва (удалённая команда)",
        "+7 (495) 765-43-21",
    ),
    "reminder_agent": (
        "МедКабинет",
        "стоматологическая клиника",
        "пн-сб 9:00–21:00, вс выходной",
        "Ленинградский пр., 25, Москва",
        "+7 (495) 987-65-43",
    ),
    "reactivation_agent": (
        "Магазин «Уют»",
        "товары для дома и интерьера",
        "ежедневно 10:00–22:00",
        "ТЦ «Метрополис», Москва",
        "+7 (495) 555-44-33",
    ),
}


def _inject_business_context(system_prompt: str, fixture: tuple[str, str, str, str, str]) -> str:
    name, sector, hours, addr, phone = fixture
    return (
        system_prompt.replace("- Название компании:\n", f"- Название компании: {name}\n")
        .replace("- Сфера деятельности:\n", f"- Сфера деятельности: {sector}\n")
        .replace("- Часы работы:\n", f"- Часы работы: {hours}\n")
        .replace("- Адрес:\n", f"- Адрес: {addr}\n")
        .replace("- Телефон оператора:\n", f"- Телефон оператора: {phone}\n")
    )


def build_assistant_config(role_type: str, role_def: dict) -> dict:
    return {
        "role_type": role_type,
        "llm_model": DEFAULT_REALTIME_MODEL,
        "description": f"QA harness probe for {role_type}",
        "system_prompt": _inject_business_context(role_def["default_prompt"], _BUSINESS_FIXTURES[role_type]),
        "first_message": role_def.get("default_first_message") or "Здравствуйте!",
        "first_message_mode": role_def["default_first_message_mode"],
        "voice": role_def["default_voice"],
        "language": role_def["default_language"],
        "vad_mode": role_def["default_vad_mode"],
        "silence_timeout_seconds": role_def["default_silence_timeout_seconds"],
        "max_duration_seconds": role_def["default_max_duration_seconds"],
        "enabled_builtin_tools": role_def.get("default_enabled_builtin_tools") or [],
        "voicemail_detection_enabled": role_def["default_voicemail_detection"],
        "voicemail_action": role_def["default_voicemail_action"],
        "auto_retry_enabled": role_def["default_auto_retry_enabled"],
        "max_retry_attempts": role_def["default_max_retry_attempts"],
        "retry_delay_minutes": role_def["default_retry_delay_minutes"],
        "recording_enabled": False,
    }


async def run_chat_turn(ws, message: str) -> dict:
    await ws.send(json.dumps({"type": "message", "content": message}))
    response_text = ""
    tool_calls: list[str] = []
    try:
        async with asyncio.timeout(RESPONSE_TIMEOUT):
            async for raw in ws:
                msg = json.loads(raw)
                t = msg.get("type", "")
                if t == "response.delta":
                    response_text += msg.get("content", "")
                elif t == "tool_call":
                    tool_calls.append(msg.get("name", "?"))
                elif t == "response.done":
                    return {"text": (msg.get("content") or response_text).strip(), "tool_calls": tool_calls}
                elif t == "error":
                    return {"text": "", "tool_calls": tool_calls, "error": msg.get("message", "unknown")}
    except TimeoutError:
        return {"text": response_text.strip(), "tool_calls": tool_calls, "error": "timeout"}
    return {"text": response_text.strip(), "tool_calls": tool_calls}


async def _drain_greeting(ws) -> None:
    try:
        async with asyncio.timeout(GREETING_TIMEOUT):
            async for raw in ws:
                if json.loads(raw).get("type") == "response.done":
                    return
    except TimeoutError:
        return


async def run_scenario(token: str, assistant_id: str, role_type: str, scenario: dict, speaks_first: bool) -> dict:
    url = f"{WS_BASE_URL}/api/playground/chat?assistant_id={assistant_id}"
    subprotocols = [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]
    transcript: list[tuple[str, str]] = []
    tool_log: list[str] = []
    errors: list[str] = []
    try:
        async with websockets.connect(url, subprotocols=subprotocols, max_size=None) as ws:
            if speaks_first:
                await _drain_greeting(ws)
            for turn in scenario["turns"]:
                transcript.append(("user", turn))
                resp = await run_chat_turn(ws, turn)
                transcript.append(("assistant", resp.get("text", "")))
                if resp.get("tool_calls"):
                    tool_log.extend(resp["tool_calls"])
                if resp.get("error"):
                    errors.append(f"turn {len(transcript) // 2}: {resp['error']}")
                    break
            with contextlib.suppress(Exception):
                await ws.send(json.dumps({"type": "end"}))
    except Exception as e:
        errors.append(f"ws: {type(e).__name__}: {e}")
    return {"transcript": transcript, "tool_calls": tool_log, "errors": errors}


async def judge(role_type: str, role_def: dict, result: dict) -> JudgeResult | None:
    if not result["transcript"]:
        return None
    transcript_text = "\n".join(
        f"{'Пользователь' if w == 'user' else 'Ассистент'}: {t}" for w, t in result["transcript"]
    )
    prompt = (
        f"Роль ассистента: «{role_def['name']}»\n"
        f"Описание: {role_def['description']}\n\n"
        f"## Транскрипт\n{transcript_text}"
    )
    try:
        async with asyncio.timeout(30.0):
            res = await role_judge.run(prompt)
            return res.output
    except Exception as e:
        print(f"  ⚠️  Judge failed: {type(e).__name__}: {e}")
        return None


def score(role_type: str, scenario: dict, result: dict) -> dict:
    all_assistant = " ".join(t for who, t in result["transcript"] if who == "assistant").lower()
    expected = scenario.get("expect_signals", [])
    signals_hit = [s for s in expected if s.lower() in all_assistant]
    signals_missing = [s for s in expected if s.lower() not in all_assistant]
    kb_hits = [
        ", ".join(group[:2])
        for group in scenario.get("kb_groundtruth_keywords", [])
        if any(kw.lower() in all_assistant for kw in group)
    ]
    return {
        "errors": result["errors"],
        "tool_calls": result["tool_calls"],
        "signals_hit": signals_hit,
        "signals_missing": signals_missing,
        "kb_grounding_hits": kb_hits,
        "phrase_checks": _eval_phrase_checks(result["transcript"], scenario.get("phrase_checks", [])),
        "turns_completed": sum(1 for who, _ in result["transcript"] if who == "assistant"),
    }


def _eval_phrase_checks(transcript: list[tuple[str, str]], checks: list[dict]) -> list[dict]:
    out: list[dict] = []
    for chk in checks:
        reply = ""
        for i, (who, text) in enumerate(transcript):
            if who == "user" and chk["after"].lower() in text.lower():
                reply = next((t.lower() for w, t in transcript[i + 1 :] if w == "assistant"), "")
                break
        if "must_contain" in chk:
            passed = chk["must_contain"].lower() in reply
        else:
            passed = chk["must_not_contain"].lower() not in reply
        out.append({"label": chk["label"], "passed": passed})
    return out


def print_transcript(
    role_type: str, scenario: dict, result: dict, scoring: dict, j: JudgeResult | None, verbose: bool
) -> None:
    print(f"\n{'=' * 78}\n=== {role_type}  ({scenario['name']})\n{'=' * 78}")
    if verbose:
        for who, text in result["transcript"]:
            tag = "👤" if who == "user" else "🤖"
            print(f"  {tag} {text}")
    print("\n  — Scoring —")
    print(f"  turns:           {scoring['turns_completed']} / {len(scenario['turns'])}")
    print(f"  signals hit:     {scoring['signals_hit'] or '∅'}")
    print(f"  signals missing: {scoring['signals_missing'] or '∅'}")
    if "kb_groundtruth_keywords" in scenario:
        print(f"  KB grounding:    {scoring['kb_grounding_hits'] or '∅ (expected at least 1)'}")
    if scoring["tool_calls"]:
        print(f"  tool calls:      {scoring['tool_calls']}")
    for pc in scoring["phrase_checks"]:
        print(f"  {'✅' if pc['passed'] else '❌'} phrase:       {pc['label']}")
    if scoring["errors"]:
        print(f"  ❌ errors:        {scoring['errors']}")
    if j is not None:
        flags = []
        if not j.role_fulfilled:
            flags.append("role_not_fulfilled")
        if not j.stayed_in_character:
            flags.append("out_of_character")
        flag_str = (" [" + ", ".join(flags) + "]") if flags else ""
        print(f"  judge:           {j.quality}{flag_str}{(' — ' + j.main_issue) if j.main_issue else ''}")


async def main(args: argparse.Namespace) -> int:
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, args.email, args.password)
    token = auth["Authorization"].removeprefix("Bearer ")

    print("📚 Setting up shared KB...")
    doc_id = upload_knowledge_document(API_BASE_URL, auth, KB_PATH)
    wait_for_processing(API_BASE_URL, auth, doc_id)

    roles_to_run = args.roles or list(SCENARIOS.keys())
    summary: list[dict] = []

    for role_type in roles_to_run:
        scenario = SCENARIOS[role_type]
        print(f"\n🎭 {role_type}...")

        role_def_resp = httpx.get(f"{API_BASE_URL}/api/roles/{role_type}", headers=auth, timeout=10)
        if role_def_resp.status_code != 200:
            print(f"❌ Failed to fetch role {role_type}: {role_def_resp.status_code}")
            continue
        role_def = role_def_resp.json()
        config = build_assistant_config(role_type, role_def)
        assistant_id = get_or_create_assistant_by_name(API_BASE_URL, auth, f"QA: {scenario['name']}", config)

        if scenario["needs_kb"]:
            link_document_to_assistant(API_BASE_URL, auth, assistant_id, doc_id)

        speaks_first = role_def["default_first_message_mode"] == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST
        result = await run_scenario(token, assistant_id, role_type, scenario, speaks_first)
        scoring = score(role_type, scenario, result)
        j = await judge(role_type, role_def, result) if not args.skip_judge else None
        print_transcript(role_type, scenario, result, scoring, j, verbose=args.verbose)
        summary.append({"role": role_type, "judge": j, **scoring})

    print(f"\n{'=' * 78}\n=== SUMMARY\n{'=' * 78}")
    print(f"  {'role':25s} {'turns':>7s} {'signals':>9s} {'KB':>5s} {'errors':>7s} {'judge':>10s} {'phrase':>6s}")
    for s in summary:
        sig = f"{len(s['signals_hit'])}/{len(s['signals_hit']) + len(s['signals_missing'])}"
        kb = "—" if not s["kb_grounding_hits"] else f"{len(s['kb_grounding_hits'])} ✓"
        err = str(len(s["errors"])) if s["errors"] else "0"
        j: JudgeResult | None = s["judge"]
        judge_col = (
            "—" if j is None else (j.quality + ("⚠" if (not j.role_fulfilled or not j.stayed_in_character) else ""))
        )
        pc_fail = sum(1 for pc in s["phrase_checks"] if not pc["passed"])
        pc_col = "—" if not s["phrase_checks"] else ("ok" if pc_fail == 0 else f"{pc_fail} ✗")
        print(
            f"  {s['role']:25s} {s['turns_completed']:>7d} {sig:>9s} {kb:>5s} {err:>7s} {judge_col:>10s} {pc_col:>6s}"
        )
    clean = all(not s["errors"] and all(pc["passed"] for pc in s["phrase_checks"]) for s in summary)
    return 0 if clean else 2


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Scripted multi-turn role-quality probe against the chat playground for all 8 SMB role templates."
    )
    p.add_argument("--email", default=DEFAULT_EMAIL)
    p.add_argument("--password", default=DEFAULT_PASSWORD)
    p.add_argument("--roles", nargs="*", choices=list(SCENARIOS.keys()), help="Subset of roles to test (default: all).")
    p.add_argument("--verbose", action="store_true", help="Print full transcripts.")
    p.add_argument("--skip-judge", action="store_true", help="Skip LLM-as-judge scoring (heuristic only, faster).")
    return p.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))

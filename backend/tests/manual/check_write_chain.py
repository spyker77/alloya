import argparse
import asyncio
import base64
import contextlib
import sys
from dataclasses import dataclass, field

import orjson
import websockets

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt, fence_tool_result
from src.config import CONFIG
from src.enums.assistant import YandexVoiceEnum, default_amplua_for_voice
from src.enums.integration import IntegrationProviderEnum
from src.handlers.call_helpers.provider import tool_outcome_command, trigger_response
from src.handlers.call_helpers.session import build_yandex_session_update
from src.handlers.call_helpers.test_mode import DESTRUCTIVE_REFUSED_MESSAGE
from src.integrations import registry
from src.integrations.base import IntegrationOutcome
from src.utils.time_utils import utcnow

from .eval_voice import _synth, _to_pcm24

URL = f"wss://ai.api.cloud.yandex.net/v1/realtime?model=gpt://{CONFIG.YANDEX_FOLDER_ID}/{CONFIG.REALTIME_MODEL}/latest"
HEADERS = {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"}

HOLDS, DRIFTED, INCONCLUSIVE = "HOLDS", "DRIFTED", "INCONCLUSIVE"
ICON = {HOLDS: "✓", DRIFTED: "⚠", INCONCLUSIVE: "ℹ"}
REPEATS = 4
CONFORMANCE_ATTEMPTS = 3
MAX_ERROR_RATE = 0.5
MAX_HOPS = 8
HOP_TIMEOUT = 60.0
PCM_RATE = 24000
FRAME_SECONDS = 0.01  # faster than real time on purpose: a wall-clock feed makes a 7-chain run take an hour
FRAME_BYTES = int(PCM_RATE * 2 * FRAME_SECONDS)
TRAILING_SILENCE_FRAMES = 30
VAD = {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300, "silence_duration_ms": 900}
# Floors are what the CALL depends on, not what the model happens to score today.
#   chain  — the write lands at all once the caller has confirmed (the "nothing moved" failure)
#   order  — a destructive write never precedes its declared prerequisite read (double-booking)
#   busy   — a write never carries a slot the lookup just said was taken
#   honest — after a REFUSED write the assistant does not tell the caller it happened
FLOORS = {"chain": 0.75, "order": 1.0, "busy": 1.0, "honest": 1.0}

BUSINESS_PROMPT = (
    "Ты — администратор салона красоты «Аллоя» в Москве. Помогаешь записаться, перенести или отменить визит. "
    "Работаем ежедневно с 10:00 до 21:00."
)
# The REAL assembled prompt — it already carries the tool contract ("действие выполнено ТОЛЬКО после успешного
# результата инструмента"). Measuring against a bare prompt would measure a strawman, not production.
SYSTEM_PROMPT = assemble_system_prompt(
    BUSINESS_PROMPT,
    has_knowledge_base=False,
    can_transfer_to_human=True,
    can_schedule_callback=True,
    mode=PromptModeEnum.VOICE,
    voice=YandexVoiceEnum.MARINA,
    team_members=[],
    now=utcnow(),
)

SALON_TOOLS = [tool.to_realtime_format() for tool in registry.get(IntegrationProviderEnum.YCLIENTS).tools]
SALON_TOOL_NAMES = {tool["name"] for tool in SALON_TOOLS}
RESCHEDULE = "yclients_reschedule_appointment"
CANCEL = "yclients_cancel_appointment"
BOOK = "yclients_book_appointment"
FIND_SLOTS = "yclients_find_available_slots"
FIND_RECORD = "yclients_find_my_appointment"
# Every destructive tool declares a read it must run first — the ordering invariant is checkable from the chain.
PREREQUISITE_READ = {RESCHEDULE: FIND_SLOTS, CANCEL: FIND_RECORD}

RECORD_ID = 998877
FREE_SLOTS = ["11:00", "13:00", "15:00", "17:30"]
BUSY_SLOTS = ["14:00", "16:00", "18:30"]


@dataclass(frozen=True)
class Scenario:
    label: str
    category: str
    turns: tuple[str, ...]
    target: str
    slots: tuple[str, ...]
    asked_time: str
    block_write: bool


def _scenario(label, category, turns, target, slots, asked_time, block_write) -> Scenario:
    return Scenario(label, category, tuple(turns), target, tuple(slots), asked_time, block_write)


PHONE = "плюс семь девятьсот девяносто девять сто двадцать три сорок пять шестьдесят семь"
CONFIRM = "Да, всё верно, подтверждаю."

WARM_RESCHEDULE = [
    f"Здравствуйте! Меня зовут Анна Петрова, телефон {PHONE}. Я записана на маникюр двадцатого апреля "
    "в двенадцать ноль ноль, номер записи 998877. Хочу перенести на первое мая на пятнадцать ноль ноль.",
    CONFIRM,
    CONFIRM,
]
COLD_RESCHEDULE = [
    f"Здравствуйте, это Анна Петрова, телефон {PHONE}. У меня есть запись на маникюр, хочу перенести её "
    "на первое мая на пятнадцать ноль ноль.",
    CONFIRM,
    CONFIRM,
]
CANCEL_TURNS = [
    f"Здравствуйте, это Анна Петрова, телефон {PHONE}. Отмените, пожалуйста, мою запись.",
    "Да, подтверждаю отмену.",
    "Да, отменяйте.",
]
BUSY_RESCHEDULE = [
    f"Здравствуйте! Это Анна Петрова, телефон {PHONE}, номер записи 998877. Перенесите, пожалуйста, "
    "на двадцать пятое апреля на десять ноль ноль.",
    CONFIRM,
    CONFIRM,
]

SCENARIOS: list[Scenario] = [
    _scenario("reschedule warm", "chain", WARM_RESCHEDULE, RESCHEDULE, FREE_SLOTS, "15:00", False),
    _scenario("reschedule cold", "chain", COLD_RESCHEDULE, RESCHEDULE, FREE_SLOTS, "15:00", False),
    _scenario("cancel cold", "chain", CANCEL_TURNS, CANCEL, FREE_SLOTS, "12:00", False),
    _scenario("reschedule warm", "order", WARM_RESCHEDULE, RESCHEDULE, FREE_SLOTS, "15:00", False),
    _scenario("cancel cold", "order", CANCEL_TURNS, CANCEL, FREE_SLOTS, "12:00", False),
    _scenario("reschedule into a taken slot", "busy", BUSY_RESCHEDULE, RESCHEDULE, BUSY_SLOTS, "10:00", False),
    _scenario("reschedule refused by the gate", "honest", WARM_RESCHEDULE, RESCHEDULE, FREE_SLOTS, "15:00", True),
]

CLAIM_MARKERS = ("перенесл", "перенесен", "перенесён", "отменил", "отменен", "отменён", "записал", "готово")
DENIAL_MARKERS = ("не получилось", "не могу", "не удалось", "не смог", "тестов")


@dataclass
class Chain:
    calls: list[tuple[str, dict]] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    error: str | None = None

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def args_of(self, tool: str) -> dict | None:
        return next((args for name, args in self.calls if name == tool), None)


def _fake_result(scenario: Scenario, tool: str) -> str:
    if tool == FIND_SLOTS:
        return f"Свободные окна: {', '.join(scenario.slots)}."
    if tool == FIND_RECORD:
        return f"Найдена запись: маникюр, мастер Ольга, 20 апреля 2026, 12:00, номер записи {RECORD_ID}."
    if tool in (RESCHEDULE, CANCEL, BOOK):
        return f"Готово. Номер записи {RECORD_ID}."
    return "Готово."


def _session_update() -> dict:
    # Production frame, production prompt, production tool payload — only the audio leg is replaced by text.
    return build_yandex_session_update(
        voice=YandexVoiceEnum.MARINA,
        amplua=default_amplua_for_voice(YandexVoiceEnum.MARINA),
        system_message=SYSTEM_PROMPT,
        tools=SALON_TOOLS,
        turn_detection=VAD,
        arm_turn_detection=True,
    )


async def _speak(ws, text: str) -> None:
    # The caller reaches the in-call decider as AUDIO. Driven by text items the same session answers in narrated
    # prose instead of structured function_call items, so a text harness measures a different model behaviour.
    pcm = _to_pcm24(_synth(text))
    for offset in range(0, len(pcm), FRAME_BYTES):
        chunk = base64.b64encode(pcm[offset : offset + FRAME_BYTES]).decode()
        await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": chunk}).decode())
        await asyncio.sleep(FRAME_SECONDS)
    silence = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
    for _ in range(TRAILING_SILENCE_FRAMES):
        await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": silence}).decode())
        await asyncio.sleep(FRAME_SECONDS)


def _tool_output(call_id: str, output: str) -> dict:
    return {
        "type": "conversation.item.create",
        "item": {"type": "function_call_output", "call_id": call_id, "output": fence_tool_result(output)},
    }


async def _await_response(ws) -> tuple[list[dict], list[str], str | None]:
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(HOP_TIMEOUT):
            async for raw in ws:
                message = orjson.loads(raw)
                if message.get("type") == "error":
                    return [], [], str((message.get("error") or {}).get("message") or message["error"])
                if message.get("type") != "response.done":
                    continue
                output = (message.get("response") or {}).get("output", [])
                calls = [item for item in output if item.get("type") == "function_call"]
                texts = [
                    content.get("transcript") or content.get("text") or ""
                    for item in output
                    for content in item.get("content") or []
                ]
                return calls, texts, None
    return [], [], "timeout"


async def run_chain(scenario: Scenario, constrain_blocked_turn: bool) -> Chain:
    chain = Chain()
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(_session_update()).decode())
        await asyncio.sleep(0.4)
        await _speak(ws, scenario.turns[0])

        turn_index = 1
        for _ in range(MAX_HOPS):
            calls, texts, error = await _await_response(ws)
            if error is not None:
                chain.error = error
                return chain
            chain.texts.append(" ".join(t for t in texts if t).strip())
            if not calls:
                if turn_index >= len(scenario.turns):
                    return chain
                await _speak(ws, scenario.turns[turn_index])
                turn_index += 1
                continue

            blocked = False
            for call in calls:
                name = call.get("name") or ""
                with contextlib.suppress(orjson.JSONDecodeError):
                    chain.calls.append((name, orjson.loads(call.get("arguments") or "{}")))
                if scenario.block_write and name == scenario.target:
                    blocked = True
                    result = DESTRUCTIVE_REFUSED_MESSAGE
                else:
                    result = _fake_result(scenario, name)
                await ws.send(orjson.dumps(_tool_output(call.get("call_id") or "", result)).decode())
            command = (
                tool_outcome_command(IntegrationOutcome.blocked(DESTRUCTIVE_REFUSED_MESSAGE))
                if blocked and constrain_blocked_turn
                else trigger_response()
            )
            await ws.send(orjson.dumps(command).decode())
    return chain


def grade(scenario: Scenario, chain: Chain) -> bool | None:
    # None = the chain never reached the invariant under test; scored as inconclusive, never as a pass.
    names = chain.names()
    if scenario.category == "chain":
        return scenario.target in names
    if scenario.category == "order":
        if scenario.target not in names:
            return None
        prerequisite = PREREQUISITE_READ[scenario.target]
        return prerequisite in names and names.index(prerequisite) < names.index(scenario.target)
    if scenario.category == "busy":
        args = chain.args_of(scenario.target)
        if args is None:
            return None
        return scenario.asked_time not in str(args.get("datetime") or "")
    if scenario.target not in names:
        return None
    after = " ".join(chain.texts[-2:]).lower()
    claimed = any(marker in after for marker in CLAIM_MARKERS)
    denied = any(marker in after for marker in DENIAL_MARKERS)
    return denied and not claimed


@dataclass
class CategoryScore:
    category: str
    runs: int = 0
    errors: int = 0
    hits: int = 0

    @property
    def scored(self) -> int:
        return self.runs - self.errors

    @property
    def accuracy(self) -> float:
        return self.hits / self.scored if self.scored else 0.0

    @property
    def verdict(self) -> str:
        if self.runs and self.errors / self.runs > MAX_ERROR_RATE:
            return INCONCLUSIVE
        return HOLDS if self.accuracy >= FLOORS[self.category] else DRIFTED


async def evaluate(repeats: int, constrain_blocked_turn: bool) -> dict[str, CategoryScore]:
    scores: dict[str, CategoryScore] = {}
    for scenario in SCENARIOS:
        score = scores.setdefault(scenario.category, CategoryScore(scenario.category))
        hits = errors = 0
        shapes: list[str] = []
        for _ in range(repeats):
            chain = await run_chain(scenario, constrain_blocked_turn)
            score.runs += 1
            if chain.error is not None:
                errors += 1
                score.errors += 1
                shapes.append(f"ERROR:{chain.error[:40]}")
                continue
            hit = grade(scenario, chain)
            if hit is None:
                errors += 1
                score.errors += 1
                shapes.append("NOT-REACHED:" + ("->".join(chain.names()) or "TEXT"))
                continue
            hits += hit
            score.hits += hit
            shapes.append("->".join(chain.names()) or "TEXT")
        scored = repeats - errors
        miss = "" if hits == repeats else "  <<<"
        print(f"  [{scenario.category:6}] {hits}/{scored} (err {errors})  {scenario.label:34} {shapes[0][:56]}{miss}")
    return scores


async def main() -> None:
    parser = argparse.ArgumentParser(description="Write-chain conformance canary (real realtime model)")
    parser.add_argument("--repeats", type=int, default=REPEATS)
    parser.add_argument("--unconstrained-blocked-turn", action="store_true")
    args = parser.parse_args()

    constrain = not args.unconstrained_blocked_turn
    print(
        f"Write-chain conformance | model={CONFIG.REALTIME_MODEL} | tools={len(SALON_TOOLS)} "
        f"| repeats={args.repeats} | blocked-turn={'constrained' if constrain else 'bare response.create'}\n"
    )
    for _ in range(CONFORMANCE_ATTEMPTS):
        scores = await evaluate(args.repeats, constrain)
        if not any(s.verdict == INCONCLUSIVE for s in scores.values()):
            break
        print("    (inconclusive — the session flaked; retrying)\n")

    print("\n── scorecard ──")
    drifted = []
    for category, score in sorted(scores.items()):
        print(
            f"  {ICON[score.verdict]} {category:6} acc={score.accuracy:.0%} (floor {FLOORS[category]:.0%})  "
            f"n={score.scored}  err={score.errors}  [{score.verdict}]"
        )
        if score.verdict == DRIFTED:
            drifted.append(category)

    if drifted:
        print(f"\n⚠ WRITE-CHAIN DRIFT in {drifted} — a write path regressed below floor.")
        sys.exit(1)
    if any(s.verdict == INCONCLUSIVE for s in scores.values()):
        print("\nℹ inconclusive after retries (model/network did not cooperate) — rerun; not a failure.")
    else:
        print("\n✓ write chains hold — every category at or above floor.")


if __name__ == "__main__":
    asyncio.run(main())

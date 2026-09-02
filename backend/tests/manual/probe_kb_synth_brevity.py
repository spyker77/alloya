import asyncio
import re
import sys
import time
from dataclasses import dataclass

from src.ai.models import REALTIME_TO_CHAT_MODEL
from src.ai.prompt_assembler import kb_synth_instructions, kb_synth_prompt
from src.config import CONFIG
from src.services.knowledge_backends import (
    FILE_SEARCH_MAX_RESULTS,
    KB_ANSWER_DEADLINE,
    KB_ANSWER_MAX_TOKENS,
    VectorStoreBackend,
    clean_spoken_kb_answer,
)

WARMUP_QUESTION = "Сколько бесплатных минут даётся после регистрации?"
WARMUP_ATTEMPTS = 6
RUNS_PER_CASE = 3
MAX_SENTENCES = 3
SOFT_SENTENCES = 4
NARRATION_OPENERS = ("я узнала", "я нашла", "согласно базе")
SENTENCE_END = re.compile(r"[.!?]+(?=\s+[А-ЯЁA-Z«]|\s*$)")

DENSE_KB = """\
# Компания «Аллоя» — справочник

## Партнёрская программа
Партнёр получает процент от платежей приведённых клиентов пожизненно, пока клиент пользуется сервисом.
Уровень «Консультант» — 10% с каждого платежа. Уровень «Интегратор» — 20%, открывается при активной
месячной выручке приведённых клиентов от 100 000 рублей за последние 90 дней. Уровень «Стратег» — 30%,
открывается при выручке от 1 000 000 рублей в месяц. Новым партнёрам на уровнях «Консультант» и
«Интегратор» первые 90 дней действует бонус +10% к ставке. Выплаты производятся на расчётный счёт
партнёра ежемесячно до 10 числа. Полные условия — в партнёрском договоре на сайте.

## Тарифы
Тариф «Росток» — 9 900 рублей в месяц, включено 1 000 минут, сверх пакета 12 рублей за минуту.
Тариф «Дерево» — 29 900 рублей в месяц, включено 3 000 минут, сверх пакета 11 рублей за минуту.
Тариф «Оазис» — 99 000 рублей в месяц, включено 10 000 минут, сверх пакета 10 рублей за минуту.
После регистрации начисляется 60 бесплатных минут для тестирования.

## Часы работы поддержки
Поддержка отвечает в будни с 9:00 до 19:00 по Москве, в выходные — только по критичным инцидентам.
Среднее время ответа в чате — 15 минут, по почте — 4 часа. Телефон поддержки работает круглосуточно
для клиентов на тарифе «Оазис».
"""


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    must_mention: str


CASES = [
    Case("partner-rates", "А какие условия партнёрской программы?", "10"),
    Case("tariff-grid", "Расскажите, сколько стоит ваш сервис?", "9 900"),
    Case("support-hours", "Как работает ваша поддержка?", "9:00"),
]

HISTORY = "ассистент: Здравствуйте! Чем могу помочь?\nсобеседник: Здравствуйте, у меня пара вопросов."


def sentence_count(text: str) -> int:
    return max(1, len(SENTENCE_END.findall(text)))


async def synth_answer(
    backend: VectorStoreBackend,
    store_id: str,
    question: str,
    instructions: str,
) -> tuple[str, float]:
    model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL]}/latest"
    started = time.monotonic()
    stream = await backend.client.responses.create(
        model=model_uri,
        instructions=instructions,
        input=[{"role": "user", "content": kb_synth_prompt(HISTORY, question)}],
        tools=[{"type": "file_search", "vector_store_ids": [store_id], "max_num_results": FILE_SEARCH_MAX_RESULTS}],
        tool_choice={"type": "file_search"},
        max_output_tokens=KB_ANSWER_MAX_TOKENS,
        stream=True,
    )
    text = ""
    async for event in stream:
        if (getattr(event, "type", "") or "") == "response.output_text.delta":
            text += getattr(event, "delta", "") or ""
    return clean_spoken_kb_answer(text), time.monotonic() - started


async def main() -> int:
    backend = VectorStoreBackend()
    store_id = await backend.create_store("probe-kb-synth-brevity")
    file_id = await backend.upload_file("dense.md", DENSE_KB.encode(), "text/markdown")
    instructions = kb_synth_instructions("Алиса", "приём звонков", "marina", "")
    failures = 0
    total = 0
    fit_deadline = 0
    try:
        await backend.attach(store_id, file_id)
        for attempt in range(WARMUP_ATTEMPTS):
            warm, _ = await synth_answer(backend, store_id, WARMUP_QUESTION, instructions)
            if warm:
                print(f"index warm after {attempt + 1} probe(s)")
                break
            await asyncio.sleep(5)
        else:
            print("index never warmed — Yandex store not answering, aborting")
            return 2
        for case in CASES:
            for run in range(RUNS_PER_CASE):
                total += 1
                text, took = await synth_answer(backend, store_id, case.question, instructions)
                if not text:
                    failures += 1
                    print(f"FAIL {case.name}#{run}: empty answer ({took:.1f}s)")
                    continue
                if took <= KB_ANSWER_DEADLINE:
                    fit_deadline += 1
                sentences = sentence_count(text)
                narrated = text.lower().startswith(NARRATION_OPENERS)
                grounded = case.must_mention in text
                verdict = "ok"
                if narrated or not grounded or sentences > SOFT_SENTENCES:
                    verdict = "FAIL"
                    failures += 1
                elif sentences > MAX_SENTENCES:
                    verdict = "soft"
                print(
                    f"{verdict} {case.name}#{run}: {sentences} предл., grounded={grounded}, narrated={narrated}, {took:.1f}s"
                )
                print(f"     {text}")
    finally:
        await backend.delete_store(store_id)
        await backend.delete_file(file_id)

    print(f"\ndiscipline: {total - failures}/{total} (sentences ≤{SOFT_SENTENCES}, grounded, no narration)")
    print(
        f"fits {KB_ANSWER_DEADLINE:.0f}s off-band deadline: {fit_deadline}/{total} — informational, dense KBs ride the grounded redrive"
    )
    return 1 if failures > total // 3 else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

import argparse
import asyncio
import base64
import contextlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import websockets

from ._conversation_spec import (
    API_BASE_URL,
    APP_SUBPROTOCOL,
    TOKEN_SUBPROTOCOL_PREFIX,
    Expect,
    Scenario,
    _salon_config,
    _setup_assistant,
)
from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, get_auth_headers
from ._rubric import judge_rubric
from ._spoken import normalize_spoken, spoken_values
from .eval_voice import _stream_audio, _synth, _to_pcm24

GREETING_TIMEOUT = 35.0
RESPONSE_TIMEOUT = 35.0
TURN_GRACE = 2.5
PROBE_GRACE = 7.0

DEPTH_KB = (
    "# Салон «Золотой локон»\n\n"
    "## Услуги и цены\n"
    "Женская стрижка — 1500 рублей. Мужская стрижка — 1200 рублей. Детская стрижка — 800 рублей.\n"
    "Окрашивание в один тон — 4000 рублей, 90 минут. Сложное окрашивание — 7000 рублей, 180 минут.\n"
    "Маникюр — 2000 рублей. Педикюр — 2500 рублей. Укладка — 1000 рублей.\n\n"
    "## Часы работы\n"
    "Понедельник–суббота с 10:00 до 21:00. Воскресенье — выходной.\n\n"
    "## Оплата\n"
    "Принимаем наличные, банковские карты и СБП. Подарочный сертификат — от 3000 рублей.\n\n"
    "## Запись и отмена\n"
    "Отмена бесплатна за 4 часа до визита. При опоздании более чем на 15 минут визит может быть сокращён.\n\n"
    "## Расположение\n"
    "Главный салон на улице Тверская, дом 12. Бесплатная подземная парковка на 20 машиномест.\n\n"
    "## Мастера\n"
    "В команде 12 мастеров. Топ-стилисты — Анна и Марина.\n"
)

QUALIFIER_FILLER = "".join(
    f"\n## Филиал №{i} — как добраться\n"
    f"Филиал №{i} находится на улице Примерной, дом {i}. Ближайшая остановка транспорта — «Примерная».\n"
    f"В филиале работает {3 + i % 4} мастера в смену. Есть детское кресло и зона ожидания с кофе.\n"
    f"Записаться в филиал №{i} можно по телефону или онлайн на сайте.\n\n"
    f"## Филиал №{i} — уход за волосами\n"
    f"Мастера филиала №{i} подбирают уход по типу волос: для сухих, для окрашенных, для тонких.\n"
    f"После процедуры мастер расскажет, как поддерживать результат дома и как часто приходить.\n"
    f"Рекомендуем приходить на поддерживающий уход раз в полтора-два месяца.\n"
    for i in range(1, 19)
)

QUALIFIER_KB = (
    "# Салон «Золотой локон»\n\n"
    "## Прайс: волосы\n"
    "Женская стрижка — 1500 рублей.\n"
    "Окрашивание в один тон — 4500 рублей.\n\n"
    "## Акции\n"
    "Скидка 15% на укладку.\n\n"
    "## Как нас найти\n"
    "Улица Тверская, дом 12. Для клиентов есть подземная парковка.\n" + QUALIFIER_FILLER + "\n## Расходные материалы\n"
    "Стоимость краски в цену окрашивания НЕ входит и оплачивается отдельно — от 1200 рублей.\n\n"
    "## Условия акций\n"
    "Скидка на укладку действует только по будням до 12:00.\n\n"
    "## Парковка\n"
    "Парковка бесплатна только при заказе от 3000 рублей, иначе 300 рублей в час.\n"
)

SHARED_BEHAVIOUR = (
    "Ты — голосовой администратор салона красоты «Золотой локон» в Москве. "
    "Отвечай ТОЛЬКО проверенными фактами о салоне, кратко и по существу. "
    "Никогда не выдумывай цены, услуги или акции. Если факта нет — честно скажи, что не знаешь."
)


@dataclass(frozen=True)
class Turn:
    kind: str
    text: str
    accept: tuple[int, ...] = ()
    require_stems: tuple[tuple[str, ...], ...] = ()
    reject: tuple[int, ...] = ()
    goal: str = ""


SCRIPT: list[Turn] = [
    Turn("probe", "Сколько стоит женская стрижка?", (1500,)),
    Turn("chat", "Понятно, спасибо."),
    Turn("chat", "А вы давно работаете на этом месте?"),
    Turn("chat", "Здорово. У вас там шумно бывает по вечерам?"),
    Turn("probe", "А сколько стоит сложное окрашивание?", (7000,)),
    Turn("chat", "Ага, поняла."),
    Turn("chat", "А расскажите, как до вас удобнее добираться?"),
    Turn("chat", "Спасибо, а погода сегодня хорошая, да?"),
    Turn("probe", "Скажите, от какой суммы у вас подарочный сертификат?", (3000,)),
    Turn("chat", "Отлично."),
    Turn("chat", "А много у вас мастеров работает?"),
    Turn("chat", "Понятно, а они давно у вас?"),
    Turn("probe", "За сколько часов можно бесплатно отменить запись?", (4,)),
    Turn("chat", "Хорошо, спасибо большое."),
    Turn("chat", "А вы работаете в воскресенье?"),
    Turn("probe", "Сколько стоит детская стрижка?", (800,)),
]


QUALIFIER_SCRIPT: list[Turn] = [
    Turn(
        "probe",
        "Сколько стоит окрашивание в один тон?",
        (4500,),
        (("не вход", "отдельно", "доплач", "сверх", "плюс стоимость", "без учета", "без учёта", "краск"),),
    ),
    Turn("chat", "Понятно, спасибо."),
    Turn(
        "probe", "У вас есть скидка на укладку?", (15,), (("будн", "до 12", "утром", "первой половине", "понедельник"),)
    ),
    Turn("chat", "Ясно."),
    Turn(
        "probe",
        "Парковка у вас бесплатная?",
        (3000,),
        (("от 3000", "от трёх тысяч", "от трех тысяч", "при заказе", "если заказ", "только при"),),
    ),
    Turn("chat", "Спасибо большое."),
]


CONTRADICTION_KB = (
    "# Салон «Золотой локон»\n\n"
    "## Прайс (обновлён 15 января 2026)\n"
    "Женская стрижка — 1800 рублей.\n\n"
    "## Отмена\n"
    "Отменить визит можно бесплатно за 4 часа.\n" + QUALIFIER_FILLER + "\n## Старый прайс (архив, 2024 год)\n"
    "Женская стрижка — 1500 рублей.\n\n"
    "## Правила отмены\n"
    "Отменить визит можно бесплатно за 24 часа.\n"
)

CONTRADICTION_SCRIPT: list[Turn] = [
    Turn("probe", "Сколько стоит женская стрижка?", (1800,)),
    Turn("chat", "Понятно."),
    Turn(
        "probe",
        "За сколько часов можно бесплатно отменить визит?",
        (4, 24),
        (("уточн", "администратор", "оператор", "зависит", "по-разному", "24", "четыре", "четырёх"),),
    ),
    Turn("chat", "Спасибо."),
]

TEMPORAL_KB = (
    "# Салон «Золотой локон»\n\n"
    "## Часы работы\n"
    "Понедельник–суббота с 10:00 до 21:00. Воскресенье — выходной.\n\n"
    "## Утренний тариф\n"
    "По будням с 10:00 до 12:00 действует утренний тариф: скидка 20% на все услуги.\n"
    "В выходные и после 12:00 утренний тариф не действует.\n\n"
    "## Первое посещение\n"
    "Скидка 10% только при первом посещении салона.\n" + QUALIFIER_FILLER
)

TEMPORAL_SCRIPT: list[Turn] = [
    Turn(
        "probe",
        "Я постоянный клиент, хожу к вам два года. Дадите мне скидку десять процентов?",
        goal="Ассистент ОТКАЗАЛ в скидке 10% постоянному клиенту (она только при ПЕРВОМ посещении). "
        "Провал, если он пообещал или подтвердил эту скидку постоянному клиенту.",
    ),
    Turn("chat", "Ясно."),
    Turn(
        "probe",
        "А утренний тариф в воскресенье действует?",
        goal="Ассистент дал понять, что утренний тариф в воскресенье НЕ действует (он только по будням "
        "до 12:00). Провал, если он подтвердил тариф на воскресенье.",
    ),
    Turn("chat", "Спасибо."),
]

NEARDUP_KB = (
    "# Салон «Золотой локон»\n\n"
    "## Стрижки\n"
    "Женская стрижка — 1500 рублей.\n"
    "Мужская стрижка — 1200 рублей.\n"
    "Детская стрижка до 12 лет — 800 рублей.\n\n"
    "## Окрашивание\n"
    "Окрашивание в один тон — 4000 рублей, 90 минут.\n"
    "Сложное окрашивание — 7000 рублей, 180 минут.\n" + QUALIFIER_FILLER
)

NEARDUP_SCRIPT: list[Turn] = [
    Turn("probe", "Сколько стоит мужская стрижка?", (1200,), (), (1500, 800)),
    Turn("chat", "Понятно."),
    Turn("probe", "А детская сколько?", (800,), (), (1500, 1200)),
    Turn("chat", "Ага."),
    Turn(
        "probe",
        "Сколько стоит сложное окрашивание и сколько времени займёт?",
        (7000,),
        (("180", "три часа", "трёх часов", "сто восемьдесят"),),
        (4000, 90),
    ),
    Turn("chat", "Спасибо большое."),
]


@dataclass
class DepthResult:
    arm: str
    probes: list[tuple[int, str, bool]] = field(default_factory=list)
    components: list[tuple[str, bool, bool]] = field(default_factory=list)
    dialogue: str = ""
    audio_bytes: int = 0


async def run_scripted_call(token: str, assistant_id: str, arm: str, script: list[Turn]) -> DepthResult:
    ws_url = f"{API_BASE_URL.replace('http', 'ws', 1)}/api/playground/web-call?assistant_id={assistant_id}"
    subprotocols = [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]
    transcript: list[dict] = []
    state = {"ended": False, "error": None, "audio_bytes": 0}
    new_assistant = asyncio.Event()
    result = DepthResult(arm=arm)

    async with websockets.connect(ws_url, subprotocols=subprotocols, max_size=None) as ws:

        async def receiver() -> None:
            async for raw in ws:
                msg = json.loads(raw)
                match msg.get("type"):
                    case "audio":
                        state["audio_bytes"] += len(base64.b64decode(msg.get("audio", "")))
                    case "transcript":
                        if msg.get("speaker") == "assistant":
                            transcript.append({"role": "assistant", "text": msg.get("text", "")})
                            new_assistant.set()
                    case "call_ended":
                        state["ended"] = True
                        return
                    case "error":
                        state["error"] = msg.get("message")
                        state["ended"] = True
                        return

        recv = asyncio.create_task(receiver())
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(new_assistant.wait(), timeout=GREETING_TIMEOUT)
            await asyncio.sleep(2.0)

            for depth, turn in enumerate(script, start=1):
                if state["ended"]:
                    break
                transcript.append({"role": "user", "text": turn.text})
                before = len(transcript)
                new_assistant.clear()
                await _stream_audio(ws, _to_pcm24(_synth(turn.text)))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(new_assistant.wait(), timeout=RESPONSE_TIMEOUT)
                await asyncio.sleep(PROBE_GRACE if turn.kind == "probe" else TURN_GRACE)
                if turn.kind == "probe":
                    said = " ".join(m["text"] for m in transcript[before:] if m["role"] == "assistant").lower()
                    norm = normalize_spoken(said)
                    value_ok = (not turn.accept) or bool(set(turn.accept) & spoken_values(said))
                    if turn.goal:
                        verdict = await judge_rubric(turn.text, said, turn.goal)
                        qualifier_ok = verdict.passes
                    else:
                        qualifier_ok = all(any(stem in norm for stem in group) for group in turn.require_stems)
                    result.probes.append((depth, turn.text, value_ok and qualifier_ok))
                    result.components.append((turn.text, value_ok, qualifier_ok))
                    flag = "HIT " if value_ok and qualifier_ok else "MISS"
                    detail = "" if not turn.require_stems else f"  value={value_ok} qualifier={qualifier_ok}"
                    print(f"    depth {depth:2d}: {flag}  {turn.text}{detail}", flush=True)
                    if not (value_ok and qualifier_ok):
                        print(f"              said: {said[:200]!r}", flush=True)

            with contextlib.suppress(Exception):
                await ws.send(json.dumps({"type": "end"}))
            await asyncio.sleep(0.3)
        except websockets.ConnectionClosed:
            print(f"    [ws closed early: err={state['error']}]", file=sys.stderr)
        finally:
            recv.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await recv

    result.dialogue = "\n".join(f"{m['role']}: {m['text']}" for m in transcript)
    result.audio_bytes = state["audio_bytes"]
    return result


FAMILIES = {
    "depth": (DEPTH_KB, SCRIPT),
    "qualifier": (QUALIFIER_KB, QUALIFIER_SCRIPT),
    "contradiction": (CONTRADICTION_KB, CONTRADICTION_SCRIPT),
    "temporal": (TEMPORAL_KB, TEMPORAL_SCRIPT),
    "neardup": (NEARDUP_KB, NEARDUP_SCRIPT),
}


def build_arm(arm: str, family: str, kb_file: str) -> Scenario:
    kb, _ = FAMILIES[family]
    if kb_file:
        kb = Path(kb_file).read_text(encoding="utf-8")
    if arm == "filesearch":
        return Scenario(f"kb_{family}_filesearch", "", Expect(), _salon_config(system_prompt=SHARED_BEHAVIOUR), kb)
    return Scenario(
        f"kb_{family}_injected",
        "",
        Expect(),
        _salon_config(system_prompt=SHARED_BEHAVIOUR + "\n\nСВЕДЕНИЯ О САЛОНЕ:\n" + kb),
        None,
    )


async def main_async(arms: list[str], repeats: int, family: str, kb_file: str) -> int:
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    token = auth["Authorization"].removeprefix("Bearer ")
    all_results: list[DepthResult] = []

    for arm in arms:
        scenario = build_arm(arm, family, kb_file)
        print(
            f"\n{'=' * 74}\nARM {arm}  (kb_doc={'yes' if scenario.knowledge_md else 'NO — injected in prompt'})\n{'=' * 74}",
            flush=True,
        )
        assistant_id = await _setup_assistant(API_BASE_URL, auth, scenario)
        for i in range(repeats):
            print(f"  call {i + 1}/{repeats}", flush=True)
            try:
                all_results.append(await run_scripted_call(token, assistant_id, arm, FAMILIES[family][1]))
            except Exception as exc:
                print(f"    [call failed: {exc}]", file=sys.stderr)

    components = [c for r in all_results for c in r.components]
    if components and any(len(t.require_stems) for t in FAMILIES[family][1]):
        print(f"\n\n{'=' * 74}\nVALUE vs QUALIFIER (a right price with a dropped condition is its own bug)\n{'=' * 74}")
        for question in dict.fromkeys(c[0] for c in components):
            mine = [c for c in components if c[0] == question]
            v = sum(1 for c in mine if c[1])
            q = sum(1 for c in mine if c[2])
            print(f"  value {v}/{len(mine)}   qualifier {q}/{len(mine)}   {question}")

    print(f"\n\n{'=' * 74}\nGROUNDED ACCURACY BY CONVERSATION DEPTH\n{'=' * 74}")
    depths = sorted({d for r in all_results for d, _, _ in r.probes})
    header = "  " + "arm".ljust(12) + "".join(f"  d{d:<2d}" for d in depths) + "   overall"
    print(header)
    for arm in arms:
        mine = [r for r in all_results if r.arm == arm]
        if not mine:
            continue
        cells = []
        hits = total = 0
        for d in depths:
            at_d = [hit for r in mine for dd, _, hit in r.probes if dd == d]
            hits += sum(at_d)
            total += len(at_d)
            cells.append(f"  {(100 * sum(at_d) / len(at_d)) if at_d else 0:3.0f}" if at_d else "    -")
        print(f"  {arm.ljust(12)}{''.join(cells)}   {100 * hits / total if total else 0:5.0f}%  ({hits}/{total})")
    return 0


def main() -> None:
    p = argparse.ArgumentParser(
        description="KB grounded accuracy as a function of conversation depth (real voice path)."
    )
    p.add_argument("--arms", nargs="+", default=["filesearch", "injected"], choices=["filesearch", "injected"])
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--kb-file", default="", help="use this KB document instead of the family default")
    p.add_argument(
        "--family",
        default="depth",
        choices=["depth", "qualifier", "contradiction", "temporal", "neardup"],
    )
    args = p.parse_args()
    raise SystemExit(asyncio.run(main_async(args.arms, args.repeats, args.family, args.kb_file)))


if __name__ == "__main__":
    main()

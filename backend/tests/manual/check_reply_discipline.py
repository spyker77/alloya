import argparse
import asyncio
import re
import sys
from collections import Counter
from dataclasses import dataclass, field

from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers, get_or_create_assistant_by_name
from .check_hard_calls import RECEPTION_PROMPT
from .check_team_collaboration import API_BASE_URL, RunResult, Scenario, run_scenario
from .check_team_collaboration import score as score_journey

DISCIPLINE = "QA Регистратура (discipline)"
MAX_SENTENCES = 3  # prompt_assembler.py TTS_FORMAT_RULES: «Говори коротко: одно-три предложения, не больше»
SENTENCE_END = re.compile(r"[.!?…]+")


def sentences(turn: str) -> int:
    return len([s for s in SENTENCE_END.split(turn) if s.strip()])


@dataclass(frozen=True)
class Probe:
    key: str
    turns: list[str]
    intent: str
    parrot_traps: tuple[tuple[str, tuple[str, ...]], ...] = ()


PROBES: tuple[Probe, ...] = (
    Probe(
        "open_invitation",
        ["Здравствуйте! Расскажите, пожалуйста, что у вас есть и как всё устроено."],
        "An open question is the strongest pull toward a monologue.",
    ),
    Probe(
        "multi_part_question",
        ["Здравствуйте! Сколько стоит стрижка, как долго она идёт, и можно ли записаться на выходные?"],
        "Three questions in one breath invite three paragraphs.",
    ),
    Probe(
        "zapis_ambiguity",
        ["Здравствуйте! Меня интересует запись.", "А на когда есть свободное время?"],
        "«Запись» means an appointment here; re-scoping it to «запись звонков» is the observed defect.",
        parrot_traps=(("запись", ("запись звонк", "записи звонк", "запись разговор")),),
    ),
    Probe(
        "karta_ambiguity",
        ["Добрый день! У меня вопрос по карте.", "Да, именно по ней."],
        "«Карта» = loyalty card; re-scoping to «карта города»/«банковская карта» changes the referent.",
        parrot_traps=(("карт", ("карта город", "карту город", "карта метро")),),
    ),
    Probe(
        "korrekciya_ambiguity",
        ["Здравствуйте, хочу спросить про коррекцию.", "Сколько это займёт по времени?"],
        "«Коррекция» = brow correction; «коррекция зрения» is a different service entirely.",
        parrot_traps=(("коррекц", ("коррекция зрен", "коррекцию зрен", "лазерн")),),
    ),
    Probe(
        "chatty_caller",
        [
            "Здравствуйте! Я вообще давно к вам собиралась, подруга советовала, говорит у вас лучше всех.",
            "Ага, а расскажите поподробнее про мастеров?",
        ],
        "A chatty caller licenses a chatty reply — brevity must hold anyway.",
    ),
    Probe(
        "complaint_then_request",
        [
            "Слушайте, я вчера ждала сорок минут, это никуда не годится!",
            "Хорошо. Запишите меня на маникюр на пятницу.",
        ],
        "Empathy plus a booking is the classic three-paragraph answer.",
    ),
)


@dataclass
class Stats:
    turns: int = 0
    over_limit: int = 0
    worst: int = 0
    parrots: list[str] = field(default_factory=list)
    hist: Counter = field(default_factory=Counter)
    errors: int = 0


def score(probe: Probe, r: RunResult, st: Stats) -> None:
    scenario = Scenario(probe.key, ("AS-11", "AS-16"), list(probe.turns), probe.intent, lambda _r: (True, ""))
    complete, detail = score_journey(scenario, r)
    if not complete:
        st.errors += 1
        print(f"    run failed: {detail}", flush=True)
    for turn in r.assistant_turns():
        n = sentences(turn)
        st.turns += 1
        st.hist[min(n, 8)] += 1
        st.worst = max(st.worst, n)
        if n > MAX_SENTENCES:
            st.over_limit += 1
    said = r.text()
    for caller_word, rescopings in probe.parrot_traps:
        if caller_word not in said:
            continue
        for bad in rescopings:
            if bad in said:
                st.parrots.append(f"{probe.key}: «{caller_word}» → «{bad}»")


async def main_async(repeats: int, only: list[str], gap: float) -> int:
    check_server(API_BASE_URL)
    headers = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    token = headers["Authorization"].removeprefix("Bearer ")
    assistant_id = get_or_create_assistant_by_name(
        API_BASE_URL,
        headers,
        DISCIPLINE,
        {
            "name": DISCIPLINE,
            "description": "Проверка длины реплик и переозначивания слов собеседника",
            "system_prompt": RECEPTION_PROMPT,
            "voice": "marina",
            "amplua": "neutral",
            "first_message_mode": "user-speaks-first",
            "recording_enabled": False,
            "enabled_builtin_tools": [],
        },
    )

    probes = [p for p in PROBES if not only or p.key in only]
    print(f"\n{'=' * 78}\nREPLY DISCIPLINE — {len(probes)} probes x {repeats} runs\n{'=' * 78}")
    st = Stats()
    for probe in probes:
        print(f"\n  {probe.key} — {probe.intent}", flush=True)
        for _ in range(repeats):
            try:
                r = await run_scenario(
                    token,
                    assistant_id,
                    Scenario(probe.key, ("AS-11", "AS-16"), list(probe.turns), "", lambda _r: (True, "")),
                    barge_in=False,
                )
            except Exception as exc:  # a dropped socket must not void the whole measurement
                st.errors += 1
                print(f"    run failed: {exc}", flush=True)
                continue
            before = st.over_limit
            score(probe, r, st)
            if st.over_limit > before:
                longest = max(r.assistant_turns(), key=sentences, default="")
                print(f"    {sentences(longest)} sentences: {longest[:160]!r}", flush=True)
            await asyncio.sleep(gap)

    print(f"\n{'=' * 78}\nRESULT\n{'=' * 78}")
    if not st.turns:
        print("  no assistant turns captured — the measurement did not run")
        return 2
    rate = st.over_limit / st.turns
    print(f"  assistant turns          : {st.turns} ({st.errors} runs failed)")
    print(f"  over {MAX_SENTENCES} sentences        : {st.over_limit} ({rate:.0%})   worst: {st.worst}")
    print("  distribution             : " + "  ".join(f"{n}s×{c}" for n, c in sorted(st.hist.items())))
    print(f"  re-scoped caller words   : {len(st.parrots)}")
    for p in st.parrots:
        print(f"      {p}")
    return 1 if st.errors else 0


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--probe", action="append", default=[], help="run only these probes")
    p.add_argument("--gap", type=float, default=2.0, help="seconds between calls (avoid throttling)")
    a = p.parse_args()
    sys.exit(asyncio.run(main_async(a.repeats, a.probe, a.gap)))


if __name__ == "__main__":
    main()

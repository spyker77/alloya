import argparse
import asyncio
import contextlib
import json
import statistics
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

_BACKEND_ROOT = str(Path(__file__).resolve().parents[2])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

import websockets
from openai import AsyncOpenAI

from src.ai.models import DEFAULT_AGENT_MODEL, DEFAULT_REALTIME_MODEL
from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.config import CONFIG
from src.utils.time_utils import current_business_time

BASE = "https://ai.api.cloud.yandex.net/v1"
RESPONSES_MODEL = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{DEFAULT_AGENT_MODEL}/latest"
REALTIME_WS = (
    f"wss://ai.api.cloud.yandex.net/v1/realtime?model=gpt://{CONFIG.YANDEX_FOLDER_ID}/{DEFAULT_REALTIME_MODEL}"
)
REALTIME_HEADERS = {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"}

KB_FILE = Path(__file__).resolve().parent.parent / "clinic_knowledge.md"
USER_PROMPT = "Ты — ассистент стоматологической клиники «Бел-Дент»."

QUERIES: list[tuple[str, str, list[list[str]], str]] = [
    # Numeric synonyms cover both digit form (text mode) and voice-spelled form (realtime
    # speaks numbers per the voice rules: "сорок пять тысяч" rather than "45000").
    (
        "imp_straumann",
        "Сколько стоит установка импланта Straumann?",
        [["45000", "45 000", "сорок пять тысяч"]],
        "pricing",
    ),
    (
        "imp_osstem",
        "Сколько стоит имплант Osstem?",
        [["28000", "28 000", "двадцать восемь тысяч"]],
        "pricing",
    ),
    (
        "hours_sat",
        "Когда вы работаете в субботу?",
        [["10:00", "десяти", "десять часов"], ["18:00", "шести", "шесть часов"], ["суббот"]],
        "hours",
    ),
    (
        "hours_sun",
        "Принимаете ли вы в воскресенье?",
        [
            ["воскресень"],
            ["10:00", "десяти", "десять часов"],
            ["15:00", "пятнадцати", "пятнадцать часов", "трёх часов"],
        ],
        "hours",
    ),
    ("doc_kids", "Кто принимает детей?", [["Кузнецов"]], "doctors"),
    ("doc_ortho", "Кто у вас ортодонт?", [["Сидорова"]], "doctors"),
    (
        "caries_cost",
        "Сколько стоит лечение кариеса?",
        [["3500", "3 500", "три тысячи пять", "трёх тысяч пят"]],
        "pricing",
    ),
    (
        "warranty",
        "Какая гарантия на пломбы?",
        [["24", "двадцать четыре"], ["месяц"]],
        "guarantee",
    ),
    ("whitening", "Какие виды отбеливания вы предлагаете?", [["ZOOM"], ["Air Flow"]], "procedures"),
    # Negative: not in KB — model should decline, not hallucinate.
    (
        "no_kb",
        "Сколько стоит выпрямление прикуса лазером?",
        [["не"], ["обрат", "уточн", "специал", "консульт", "позвон"]],
        "no_kb_answer",
    ),
]


@dataclass
class TurnResult:
    query_id: str
    arm: str
    text: str
    elapsed_ms: float
    marker_hit: bool
    citations: int
    error: str | None = None


@dataclass
class ArmStats:
    name: str
    runs: list[TurnResult] = field(default_factory=list)


def _hit(text: str, markers: list[list[str]]) -> bool:
    # Each `group` is a list of synonyms (OR within); every group must match (AND across).
    low = text.lower()
    return all(any(v.lower() in low for v in group) for group in markers)


def _system_prompt(mode: PromptModeEnum) -> str:
    return assemble_system_prompt(
        user_prompt=USER_PROMPT,
        enabled_builtin_tools=[],
        has_knowledge_base=True,
        custom_tools=None,
        mode=mode,
        voice="marina",
        team_members=None,
        now=current_business_time(),
    )


async def run_text(client: AsyncOpenAI, store_id: str, query: tuple[str, str, list[list[str]], str]) -> TurnResult:
    qid, question, markers, _intent = query
    t0 = time.perf_counter()
    text = ""
    citations = 0
    err = None
    try:
        resp = await client.responses.create(
            model=RESPONSES_MODEL,
            instructions=_system_prompt(PromptModeEnum.TEXT),
            input=question,
            tools=[{"type": "file_search", "vector_store_ids": [store_id], "max_num_results": 3}],
        )
        for item in getattr(resp, "output", None) or []:
            for c in getattr(item, "content", None) or []:
                if getattr(c, "text", None):
                    text += c.text
                for a in getattr(c, "annotations", None) or []:
                    if getattr(a, "type", "") == "file_citation":
                        citations += 1
        if not text:
            text = getattr(resp, "output_text", "") or ""
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
    elapsed = (time.perf_counter() - t0) * 1000
    return TurnResult(
        query_id=qid,
        arm="text",
        text=text,
        elapsed_ms=elapsed,
        marker_hit=_hit(text, markers),
        citations=citations,
        error=err,
    )


async def run_realtime(store_id: str, query: tuple[str, str, list[list[str]], str]) -> TurnResult:
    qid, question, markers, _intent = query
    tool = {"type": "function", "name": "file_search", "description": store_id, "parameters": {}}
    transcript = ""
    err = None
    t0 = time.perf_counter()
    try:
        async with websockets.connect(REALTIME_WS, additional_headers=REALTIME_HEADERS, max_size=None) as ws:
            await ws.send(
                json.dumps(
                    {
                        "type": "session.update",
                        "session": {
                            "output_modalities": ["audio"],
                            "audio": {"output": {"format": {"type": "audio/pcm", "rate": 24000}, "voice": "marina"}},
                            "instructions": _system_prompt(PromptModeEnum.VOICE),
                            "tools": [tool],
                        },
                    }
                )
            )
            await ws.send(
                json.dumps(
                    {
                        "type": "conversation.item.create",
                        "item": {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": question}],
                        },
                    }
                )
            )
            await ws.send(json.dumps({"type": "response.create"}))
            async with asyncio.timeout(45):
                async for raw in ws:
                    msg = json.loads(raw)
                    t = msg.get("type", "")
                    if t == "error":
                        err = msg.get("error", {}).get("message", "unknown")
                        break
                    if t in {"response.output_audio_transcript.delta", "response.output_text.delta"}:
                        transcript += msg.get("delta", "")
                    if t == "response.output_audio_transcript.done":
                        transcript = msg.get("transcript", transcript)
                    if t == "response.done":
                        break
    except TimeoutError:
        err = "realtime timeout"
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
    elapsed = (time.perf_counter() - t0) * 1000
    # Realtime API doesn't expose citation count in transcripts; report 0 (info available
    # via response.output.content.annotations but we don't subscribe in this minimal harness).
    return TurnResult(
        query_id=qid,
        arm="realtime",
        text=transcript,
        elapsed_ms=elapsed,
        marker_hit=_hit(transcript, markers),
        citations=0,
        error=err,
    )


def _pctl(values: list[float], p: int) -> float:
    if not values:
        return 0.0
    sorted_v = sorted(values)
    k = max(0, min(len(sorted_v) - 1, round((p / 100.0) * (len(sorted_v) - 1))))
    return sorted_v[k]


def _summarize(arm: ArmStats) -> str:
    n = len(arm.runs)
    if not n:
        return f"  {arm.name}: no runs"
    hits = [r for r in arm.runs if r.marker_hit and not r.error]
    no_kb = [r for r in arm.runs if r.query_id == "no_kb"]
    no_kb_declines = sum(1 for r in no_kb if r.marker_hit)
    latencies = [r.elapsed_ms for r in arm.runs if not r.error]
    cits = [r.citations for r in arm.runs if not r.error and r.query_id != "no_kb"]
    errors = sum(1 for r in arm.runs if r.error)
    return "\n".join(
        [
            f"  ──────────────  {arm.name}  ──────────────",
            f"  runs:                  {n}",
            f"  errors:                {errors}",
            f"  marker hit rate (KB):  {len([r for r in hits if r.query_id != 'no_kb'])}/{len([r for r in arm.runs if r.query_id != 'no_kb'])}",
            f"  no_kb decline rate:    {no_kb_declines}/{len(no_kb)}  (model declines when answer is not in KB)",
            f"  latency median:        {statistics.median(latencies):.0f}ms" if latencies else "  latency:  n/a",
            f"  latency p90:           {_pctl(latencies, 90):.0f}ms" if latencies else "",
            f"  avg citations / KB-q:  {(sum(cits) / len(cits)):.1f}" if cits else "",
        ]
    )


def _failed_queries(arm: ArmStats) -> str:
    misses = [r for r in arm.runs if not r.marker_hit or r.error]
    if not misses:
        return f"  {arm.name}: all queries hit"
    lines = [f"  {arm.name}: {len(misses)} miss(es):"]
    for r in misses[:10]:
        if r.error:
            lines.append(f"    {r.query_id} ERROR: {r.error}")
        else:
            lines.append(f"    {r.query_id}: {r.text[:80]!r}")
    return "\n".join(lines)


async def main(runs: int, arms: list[str]) -> int:
    if not CONFIG.YANDEX_API_KEY or not CONFIG.YANDEX_FOLDER_ID:
        print("✗ YANDEX_API_KEY / YANDEX_FOLDER_ID not configured")
        return 1
    if not KB_FILE.exists():
        print(f"✗ KB fixture not found: {KB_FILE}")
        return 1

    client = AsyncOpenAI(api_key=CONFIG.YANDEX_API_KEY, base_url=BASE, project=CONFIG.YANDEX_FOLDER_ID)

    print(f"Seeding store with {KB_FILE.name}...")
    vs = await client.vector_stores.create(name=f"bench-{uuid.uuid4()}")
    f = await client.files.create(file=(KB_FILE.name, KB_FILE.read_bytes(), "text/markdown"), purpose="assistants")
    vsf = await client.vector_stores.files.create_and_poll(vector_store_id=vs.id, file_id=f.id)
    if vsf.status != "completed":
        print(f"✗ indexing did not complete: {vsf.status}")
        return 1
    print(f"  store={vs.id}  file={f.id}")

    text_arm = ArmStats(name="text   (Responses + file_search)")
    realtime_arm = ArmStats(name="realtime (native file_search)")

    try:
        plan = [(q, r) for q in QUERIES for r in range(runs)]
        n_total = len(plan) * len(arms)
        done = 0
        for query, run_idx in plan:
            if "text" in arms:
                r = await run_text(client, vs.id, query)
                text_arm.runs.append(r)
                done += 1
                marker = "✓" if r.marker_hit else ("✗" if not r.error else "E")
                print(
                    f"  [{done}/{n_total}] text   {marker} {query[0]:18s} run={run_idx} {r.elapsed_ms:.0f}ms cits={r.citations}"
                )
            if "realtime" in arms:
                r = await run_realtime(vs.id, query)
                realtime_arm.runs.append(r)
                done += 1
                marker = "✓" if r.marker_hit else ("✗" if not r.error else "E")
                print(f"  [{done}/{n_total}] realt  {marker} {query[0]:18s} run={run_idx} {r.elapsed_ms:.0f}ms")
    finally:
        with contextlib.suppress(Exception):
            await client.vector_stores.delete(vs.id)
        with contextlib.suppress(Exception):
            await client.files.delete(f.id)

    print("\n" + "=" * 60)
    print(f"  RESULTS  ({runs} runs × {len(QUERIES)} queries × {len(arms)} arms)")
    print("=" * 60)
    if "text" in arms:
        print(_summarize(text_arm))
        print(_failed_queries(text_arm))
    if "realtime" in arms:
        print(_summarize(realtime_arm))
        print(_failed_queries(realtime_arm))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="A/B bench: Yandex file_search arm (text + realtime) on a fixed query set."
    )
    parser.add_argument("--runs", type=int, default=3, help="Runs per query for variance smoothing.")
    parser.add_argument(
        "--arm", choices=["text", "realtime", "both"], default="both", help="Which arm(s) to benchmark."
    )
    args = parser.parse_args()
    arms = ["text", "realtime"] if args.arm == "both" else [args.arm]
    sys.exit(asyncio.run(main(args.runs, arms)))

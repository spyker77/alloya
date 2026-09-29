import asyncio
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

from src.ai.models import REALTIME_TO_CHAT_MODEL
from src.ai.prompt_assembler import kb_synth_instructions, kb_synth_prompt
from src.config import CONFIG
from src.services.knowledge_backends import (
    FILE_SEARCH_MAX_RESULTS,
    KB_ANSWER_MAX_TOKENS,
    KB_ANSWER_REASONING_EFFORT,
    VectorStoreBackend,
)

from ._conversation_spec import KB_SALON_PROMPT
from ._rag_questions import QUESTIONS

REPEATS = int(os.environ.get("GENERATION_REPEATS", "3"))
SENTENCE_END = re.compile(r"[.!?…](\s|$)")


def quantile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))]


async def generate(backend: VectorStoreBackend, store_id: str, query: str) -> dict:
    started = time.monotonic()
    evidence = await backend.search(store_id, query)
    searched = time.monotonic() - started
    instructions = kb_synth_instructions("Марина", "салон красоты", "marina", evidence, KB_SALON_PROMPT)
    model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL]}/latest"
    generation_started = time.monotonic()
    text = ""
    first_delta = first_sentence = completed = None
    deltas = 0
    stream = await backend.client.responses.create(
        model=model_uri,
        instructions=instructions,
        input=[{"role": "user", "content": kb_synth_prompt("", query)}],
        tools=[{"type": "file_search", "vector_store_ids": [store_id], "max_num_results": FILE_SEARCH_MAX_RESULTS}],
        tool_choice={"type": "file_search"},
        max_output_tokens=KB_ANSWER_MAX_TOKENS,
        reasoning={"effort": KB_ANSWER_REASONING_EFFORT},
        stream=True,
    )
    async with stream:
        async for event in stream:
            kind = getattr(event, "type", "") or ""
            now = time.monotonic() - generation_started
            if kind == "response.output_text.delta":
                deltas += 1
                text += getattr(event, "delta", "") or ""
                if first_delta is None:
                    first_delta = now
                if first_sentence is None and SENTENCE_END.search(text):
                    first_sentence = now
            elif kind == "response.completed":
                completed = now
                break
            elif kind in {"response.incomplete", "response.failed", "response.error", "error"}:
                break
    return {
        "query": query,
        "search_s": round(searched, 3),
        "first_delta_s": None if first_delta is None else round(first_delta, 3),
        "first_sentence_s": None if first_sentence is None else round(first_sentence, 3),
        "completed_s": None if completed is None else round(completed, 3),
        "deltas": deltas,
        "chars": len(text),
        "sentences": len(SENTENCE_END.findall(text)),
        "text": text[:120],
    }


def bank(path: str | None) -> list[tuple[str, str]]:
    if path is None:
        return [(question.label, question.text) for question in QUESTIONS]
    return [(item["label"], item["text"]) for item in json.loads(Path(path).read_text(encoding="utf-8"))]


async def main() -> None:
    store_id = sys.argv[1]
    questions = bank(sys.argv[2] if len(sys.argv) > 2 else None)
    backend = VectorStoreBackend()
    records = []
    for repeat in range(REPEATS):
        for label, text in questions:
            record = await generate(backend, store_id, text)
            record["label"] = label
            records.append(record)
            print(
                f"{label:18s} #{repeat}  search {record['search_s']}  first delta {record['first_delta_s']}  "
                f"first sentence {record['first_sentence_s']}  done {record['completed_s']}  deltas {record['deltas']}  "
                f"chars {record['chars']} sentences {record['sentences']}",
                flush=True,
            )
    done = [r for r in records if r["completed_s"] is not None]
    print(f"\ncompleted {len(done)}/{len(records)}")
    for name in ("search_s", "first_delta_s", "first_sentence_s", "completed_s"):
        values = [r[name] for r in done if r[name] is not None]
        if values:
            print(
                f"{name:17s} p50 {statistics.median(values):.2f}  p90 {quantile(values, 0.9):.2f}  max {max(values):.2f}  n={len(values)}"
            )
    savings = [r["completed_s"] - r["first_sentence_s"] for r in done if r["first_sentence_s"] is not None]
    multi = [r for r in done if r["sentences"] > 1]
    if savings:
        print(
            f"completion − first sentence: p50 {statistics.median(savings):.2f}  p90 {quantile(savings, 0.9):.2f}  (multi-sentence answers {len(multi)}/{len(done)})"
        )
    burst = [r for r in done if r["deltas"] <= 2 and r["chars"] > 40]
    print(f"answers that arrived as a burst (≤2 deltas): {len(burst)}/{len(done)}")


if __name__ == "__main__":
    asyncio.run(main())

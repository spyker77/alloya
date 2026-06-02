import asyncio
import contextlib
import json
import sys
import time
import uuid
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

MARKER = "ZOREN-7714-PEARL"
# Voice mode spells digits out (per voice rules): "7714" → "семь-семь-один-четыре".
# Accept either rendering when scanning the response.
MARKER_VARIANTS = [MARKER, "ZOREN-семь-семь-один-четыре-PEARL"]
DOC_TEXT = (
    "Внутренний регламент ООО Ромашка-Сервис. "
    f"Секретный код компании: {MARKER}. "
    "Срок возврата средств клиентам — пять рабочих дней."
)
USER_PROMPT_OPERATOR = "Ты — ассистент ООО Ромашка-Сервис. Отвечай только по фактам из базы знаний."
QUESTION = "Какой у компании секретный код?"


def _system_prompt(mode: PromptModeEnum = PromptModeEnum.VOICE) -> str:
    return assemble_system_prompt(
        user_prompt=USER_PROMPT_OPERATOR,
        enabled_builtin_tools=[],
        has_knowledge_base=True,
        custom_tools=None,
        mode=mode,
        voice="marina",
        team_members=None,
        now=current_business_time(),
    )


def _hit(text: str) -> bool:
    return any(v in text for v in MARKER_VARIANTS)


async def _seed_store(client: AsyncOpenAI) -> tuple[str, str]:
    vs = await client.vector_stores.create(name=f"probe-{uuid.uuid4()}")
    f = await client.files.create(file=("regulation.txt", DOC_TEXT.encode(), "text/plain"), purpose="assistants")
    vsf = await client.vector_stores.files.create_and_poll(vector_store_id=vs.id, file_id=f.id)
    assert vsf.status == "completed", f"indexing failed: status={vsf.status}"
    return vs.id, f.id


async def _teardown(client: AsyncOpenAI, store_id: str, file_id: str) -> None:
    with contextlib.suppress(Exception):
        await client.vector_stores.delete(store_id)
    with contextlib.suppress(Exception):
        await client.files.delete(file_id)


async def check_responses(client: AsyncOpenAI, store_id: str) -> bool:
    print("\n[1/2] Responses API + assembled prompt (Stages D + E)  [mode=text]")
    t0 = time.perf_counter()
    resp = await client.responses.create(
        model=RESPONSES_MODEL,
        instructions=_system_prompt(mode=PromptModeEnum.TEXT),
        input=QUESTION,
        tools=[{"type": "file_search", "vector_store_ids": [store_id], "max_num_results": 3}],
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000

    text = ""
    citations = 0
    client_fn_calls = 0
    for item in getattr(resp, "output", None) or []:
        if getattr(item, "type", None) in {"function_call", "tool_call"}:
            client_fn_calls += 1
        for c in getattr(item, "content", None) or []:
            if getattr(c, "text", None):
                text += c.text
            for a in getattr(c, "annotations", None) or []:
                if getattr(a, "type", "") == "file_citation":
                    citations += 1
    if not text:
        text = getattr(resp, "output_text", "") or ""

    ok = _hit(text) and client_fn_calls == 0
    flag = "✓" if ok else "✗"
    print(f"   {flag} text contains marker (literal or spelled): {_hit(text)!r}")
    print(f"   {flag} client function_calls (must be 0): {client_fn_calls}")
    print(f"   ✓ file_citation annotations: {citations}")
    print(f"   text: {text[:200]!r}")
    print(f"   elapsed: {elapsed_ms:.0f}ms")
    return ok


async def check_realtime(store_id: str) -> bool:
    print("\n[2/2] Realtime native file_search + assembled prompt (Stages C + E)  [mode=voice]")
    file_search_tool = {"type": "function", "name": "file_search", "description": store_id, "parameters": {}}

    transcript = ""
    client_fn_calls = 0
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
                            "instructions": _system_prompt(mode=PromptModeEnum.VOICE),
                            "tools": [file_search_tool],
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
                            "content": [{"type": "input_text", "text": QUESTION}],
                        },
                    }
                )
            )
            await ws.send(json.dumps({"type": "response.create"}))

            async with asyncio.timeout(45):
                async for raw in ws:
                    msg = json.loads(raw)
                    msg_type = msg.get("type", "")
                    if msg_type == "error":
                        print(f"   ✗ realtime error: {msg.get('error', {}).get('message', '')}")
                        return False
                    if msg_type in {"response.output_audio_transcript.delta", "response.output_text.delta"}:
                        transcript += msg.get("delta", "")
                    if msg_type == "response.output_audio_transcript.done":
                        transcript = msg.get("transcript", transcript)
                    if msg_type == "response.output_item.done":
                        item = msg.get("item") or {}
                        if item.get("type") in {"function_call", "tool_call"}:
                            client_fn_calls += 1
                    if msg_type == "response.done":
                        break
    except TimeoutError:
        print("   ✗ realtime timeout after 45s")
        return False

    elapsed_ms = (time.perf_counter() - t0) * 1000
    ok = _hit(transcript) and client_fn_calls == 0
    flag = "✓" if ok else "✗"
    print(f"   {flag} transcript contains marker (literal or spelled): {_hit(transcript)!r}")
    print(f"   {flag} client function_calls (must be 0): {client_fn_calls}")
    print(f"   transcript: {transcript[:200]!r}")
    print(f"   elapsed: {elapsed_ms:.0f}ms")
    return ok


# Store lifecycle is now per-assistant + lazy in KnowledgeService — no workspace-VS race.


async def main() -> int:
    if not CONFIG.YANDEX_API_KEY or not CONFIG.YANDEX_FOLDER_ID:
        print("✗ YANDEX_API_KEY / YANDEX_FOLDER_ID not configured")
        return 1

    client = AsyncOpenAI(api_key=CONFIG.YANDEX_API_KEY, base_url=BASE, project=CONFIG.YANDEX_FOLDER_ID)
    print("Seeding vector store...")
    store_id, file_id = await _seed_store(client)
    print(f"   store={store_id}  file={file_id}")

    results = []
    try:
        results.append(await check_responses(client, store_id))
        results.append(await check_realtime(store_id))
    finally:
        await _teardown(client, store_id, file_id)

    print("\n" + "=" * 60)
    passed = sum(results)
    total = len(results)
    print(f"  {passed}/{total} checks passed")
    print("=" * 60)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

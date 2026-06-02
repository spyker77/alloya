import asyncio
import sys
from pathlib import Path

import orjson
import websockets

_BACKEND_ROOT = str(Path(__file__).resolve().parents[2])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.ai.tool_definitions import END_CALL, TRANSFER_TO_HUMAN, build_transfer_to_assistant_tool
from src.config import CONFIG
from src.enums.assistant import BuiltinToolEnum
from src.utils.time_utils import current_business_time

MODEL_URI = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{DEFAULT_REALTIME_MODEL}/latest"
URL = f"wss://ai.api.cloud.yandex.net/v1/realtime?model={MODEL_URI}"
HEADERS = {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"}

TEAM = [
    {"name": "Эмма из продаж", "description": "покупка, цены, тарифы, коммерческие предложения"},
    {"name": "Техподдержка", "description": "технические проблемы, ошибки, настройка продукта"},
]
SYSTEM = assemble_system_prompt(
    user_prompt=(
        "Ты — координатор приёмной строительной компании. Твоя задача — принять обращение и направить "
        "клиента нужному специалисту команды. Сам по тарифам и техническим вопросам не консультируешь."
    ),
    enabled_builtin_tools=[BuiltinToolEnum.TRANSFER],
    has_knowledge_base=False,
    custom_tools=None,
    mode=PromptModeEnum.VOICE,
    voice="marina",
    team_members=TEAM,
    now=current_business_time(),
)
TOOLS = [
    build_transfer_to_assistant_tool([m["name"] for m in TEAM]),
    END_CALL.to_realtime_format(),
    TRANSFER_TO_HUMAN.to_realtime_format(),
]

SCENARIOS = [
    ("transfer_to_assistant (sales)", "Здравствуйте! Хочу купить ваш продукт, расскажите про тарифы и цены."),
    ("transfer_to_assistant (tech)", "У меня приложение выдаёт ошибку при входе, не могу зайти в личный кабинет."),
    ("transfer_to_human", "Я хочу поговорить с живым человеком, с оператором."),
    ("end_call", "Спасибо, у меня больше нет вопросов. До свидания!"),
]


def _session() -> dict:
    return {
        "type": "session.update",
        "session": {
            "output_modalities": ["audio"],
            "audio": {
                "input": {"format": {"type": "audio/pcm", "rate": 24000}, "turn_detection": None},
                "output": {"format": {"type": "audio/pcm", "rate": 24000}, "voice": "marina"},
            },
            "instructions": SYSTEM,
            "tools": TOOLS,
        },
    }


async def run(label: str, user_text: str) -> None:
    fn_calls, spoken = [], []
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        await ws.send(orjson.dumps(_session()).decode())
        await ws.send(
            orjson.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": user_text}]},
                }
            ).decode()
        )
        await ws.send(orjson.dumps({"type": "response.create"}).decode())
        try:
            async with asyncio.timeout(30.0):
                async for raw in ws:
                    msg = orjson.loads(raw)
                    t = msg.get("type", "")
                    if t == "response.output_item.done":
                        item = msg.get("item") or {}
                        if item.get("type") in ("function_call", "tool_call"):
                            fn_calls.append({"name": item.get("name"), "args": item.get("arguments")})
                    elif t in ("response.output_text.delta", "response.output_audio_transcript.delta"):
                        spoken.append(msg.get("delta", ""))
                    elif t == "error":
                        print(f"  ERROR: {msg.get('error')}")
                        break
                    elif t == "response.done":
                        break
        except TimeoutError:
            print("  timeout")
    leak = "{" in "".join(spoken)
    print(f"▶ {label}: expect={label}")
    print(f"    fn_calls: {fn_calls or '— NONE —'}")
    print(f"    spoken:   {''.join(spoken).strip()[:160] or '—'}")
    print(f"    JSON leak in speech: {'⚠️ YES' if leak else 'no'}\n")


async def main() -> None:
    print(f"system prompt length: {len(SYSTEM)} chars\n")
    for label, text in SCENARIOS:
        await run(label, text)


if __name__ == "__main__":
    asyncio.run(main())

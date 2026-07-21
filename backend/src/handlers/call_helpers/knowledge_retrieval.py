import asyncio
import logging
from dataclasses import dataclass

from src.ai.models import get_chat_model
from src.config import CONFIG
from src.handlers.call_helpers.tool_dispatch import file_search_responses
from src.infrastructure.yandex import get_yandex_vector_store_client

logger = logging.getLogger(__name__)

KB_RETRIEVAL_DEADLINE = 6.0  # hard cap; retrieval measures ~1.3-1.9s, the spoken filler covers the first ~1s
KB_SYNTH_INSTRUCTIONS = (
    "Ты — голосовой ассистент с доступом к базе знаний компании. ОБЯЗАТЕЛЬНО вызови `file_search` по запросу "
    "клиента ПЕРЕД тем, как отвечать: без поиска ты фактов не знаешь. Никогда не говори, что информации нет, "
    "не вызвав `file_search`. "
    "По найденным фактам дай короткий, живой разговорный ответ — так, как произнёс бы человек вслух (без "
    "списков, разметки и ссылок на «базу знаний» или поиск). Отвечай ПО СУЩЕСТВУ, опираясь на найденные факты, "
    "и связывай близкие по смыслу формулировки (например «пробная версия» и «бесплатный период» — это про "
    "бесплатный старт). "
    "Никогда не выдумывай факты, цены, телефоны или сроки: отвечай ТОЛЬКО тем, что вернул поиск, даже если "
    "знаешь ответ из общих знаний. Если поиск выполнен и по запросу в базе ничего похожего нет — так и скажи "
    "одной короткой фразой (что уточнишь или что такой услуги нет), НЕ придумывая цену или условия."
)


@dataclass(frozen=True)
class KbRetrieval:
    answer: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    tool_tokens: int = 0
    file_search_calls: int = 0


async def retrieve_kb_answer(
    query: str,
    vector_store_id: str,
    realtime_model: str,
    history: str,
) -> KbRetrieval:
    if not query.strip() or not vector_store_id:
        return KbRetrieval(None)
    client = get_yandex_vector_store_client()
    model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{get_chat_model(realtime_model)}/latest"
    # A follow-up like «да, расскажи» has no referent on its own; without the tail the search finds nothing.
    prompt = f"Разговор:\n{history}\n\nВопрос клиента: {query}" if history.strip() else query
    text = ""
    input_tokens = output_tokens = tool_tokens = file_search_calls = 0
    try:
        async with asyncio.timeout(KB_RETRIEVAL_DEADLINE):
            stream = await client.responses.create(
                model=model_uri,
                instructions=KB_SYNTH_INSTRUCTIONS,
                input=[{"role": "user", "content": prompt}],
                tools=[file_search_responses(vector_store_id)],
                tool_choice={"type": "file_search"},
                stream=True,
            )
            async for ev in stream:
                ty = getattr(ev, "type", "") or ""
                if ty == "response.output_text.delta":
                    text += getattr(ev, "delta", "") or ""
                elif ty == "response.file_search_call.completed":
                    file_search_calls += 1
                elif ty in {"response.completed", "response.incomplete"}:
                    usage = getattr(getattr(ev, "response", None), "usage", None)
                    input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
                    output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
                    details = getattr(usage, "input_tokens_details", None)
                    tool_tokens = int(getattr(details, "tool_tokens", 0) or 0)
                elif ty in {"response.failed", "response.error", "error"}:
                    logger.warning(f"KB retrieval error for {query!r}: {getattr(ev, 'error', None)}")
                    return KbRetrieval(None, input_tokens, output_tokens, tool_tokens, file_search_calls)
    except Exception:
        logger.exception(f"KB retrieval failed for {query!r}")
        return KbRetrieval(None)
    return KbRetrieval(text.strip() or None, input_tokens, output_tokens, tool_tokens, file_search_calls)

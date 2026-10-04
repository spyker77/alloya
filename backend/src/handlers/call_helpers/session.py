import logging

from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call_helpers.tool_classification import WRITES_EXTERNAL_KEY
from src.utils.text_utils import substitute_variables

logger = logging.getLogger(__name__)

TELEPHONY_BYTES_PER_MS = 8000 / 1000
BROWSER_BYTES_PER_MS = 2 * 24000 / 1000


def wire_tools(tools: list[dict]) -> list[dict]:
    return [{key: value for key, value in tool.items() if key != WRITES_EXTERNAL_KEY} for tool in tools]


CALLBACK_GREETING = (
    "Здравствуйте! Это {name}, ИИ-ассистент — вы просили перезвонить, звоню, как договаривались. Удобно говорить?"
)


def build_opening_line(config, call_variables: dict | None, is_callback: bool) -> str | None:
    consent = config.recording_consent_message if config.recording_enabled else None

    if is_callback:
        greeting = CALLBACK_GREETING.format(name=config.name)
        return f"{consent} {greeting}" if consent else greeting

    first_message = config.first_message
    if first_message and call_variables:
        first_message = substitute_variables(first_message, call_variables)

    speaks_first = config.first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST and first_message
    greeting = first_message if speaks_first else None

    if consent and greeting:
        return f"{consent} {greeting}"
    return consent or greeting

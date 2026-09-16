import logging

from src.ai.models import DEFAULT_TRANSCRIPTION_MODEL
from src.ai.prompt_assembler import with_tool_capabilities
from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call_helpers.tool_classification import WRITES_EXTERNAL_KEY, classify_tools
from src.utils.text_utils import substitute_variables

logger = logging.getLogger(__name__)

TELEPHONY_AUDIO_FORMAT = {"type": "audio/pcmu"}
BROWSER_AUDIO_FORMAT = {"type": "audio/pcm", "rate": 24000}
TELEPHONY_BYTES_PER_MS = 8000 / 1000
BROWSER_BYTES_PER_MS = 2 * 24000 / 1000


def wire_tools(tools: list[dict]) -> list[dict]:
    return [{key: value for key, value in tool.items() if key != WRITES_EXTERNAL_KEY} for tool in tools]


def build_openai_session_update(
    model: str,
    voice: str,
    system_message: str,
    tools: list[dict],
    turn_detection: dict | None,
    arm_turn_detection: bool,
    audio_format: dict,
) -> dict:
    audio_input: dict = {"format": audio_format, "transcription": {"model": DEFAULT_TRANSCRIPTION_MODEL}}
    if arm_turn_detection:
        audio_input["turn_detection"] = turn_detection
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "model": model,
            "output_modalities": ["audio"],
            "audio": {
                "input": audio_input,
                "output": {"format": audio_format, "voice": voice},
            },
            "instructions": with_tool_capabilities(system_message, bool(classify_tools(tools).writes)),
            "tools": wire_tools(tools),
        },
    }


def build_yandex_session_update(
    voice: str,
    amplua: str,
    system_message: str,
    tools: list[dict],
    turn_detection: dict | None,
    arm_turn_detection: bool,
) -> dict:
    audio_input: dict = {"format": {"type": "audio/pcm", "rate": 24000}}
    if arm_turn_detection:
        audio_input["turn_detection"] = turn_detection
    return {
        "type": "session.update",
        "session": {
            "output_modalities": ["audio"],
            "audio": {
                "input": audio_input,
                "output": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "voice": voice,
                    "role": amplua,
                },
            },
            "instructions": with_tool_capabilities(system_message, bool(classify_tools(tools).writes)),
            "tools": wire_tools(tools),
        },
    }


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

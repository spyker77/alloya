from dataclasses import dataclass

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.constants import AUDIO


@dataclass(frozen=True, slots=True)
class MessageInput:
    speaker: SpeakerEnum
    content: str
    audio_offset_ms: int | None = None


def _rewind_offset(offset_ms: int | None) -> int | None:
    """Rewind an audio offset to compensate for VAD/network lookahead.

    The recorded offset points to when the VAD detected speech or when
    the first audio delta arrived — both lag behind the actual start of
    the spoken audio.  Rewinding by ``AUDIO.OFFSET_REWIND_MS`` aligns
    the transcript highlight with the real speech onset.
    """
    if offset_ms is None:
        return None
    return max(0, offset_ms - AUDIO.OFFSET_REWIND_MS)


class MessageBuilder:
    @staticmethod
    def system_message(content: str) -> MessageInput:
        return MessageInput(speaker=SpeakerEnum.SYSTEM, content=content)

    @staticmethod
    def caller_message(content: str, audio_offset_ms: int | None = None) -> MessageInput:
        return MessageInput(
            speaker=SpeakerEnum.CALLER,
            content=content,
            audio_offset_ms=_rewind_offset(audio_offset_ms),
        )

    @staticmethod
    def assistant_message(content: str, audio_offset_ms: int | None = None) -> MessageInput:
        return MessageInput(
            speaker=SpeakerEnum.ASSISTANT,
            content=content,
            audio_offset_ms=_rewind_offset(audio_offset_ms),
        )

    @staticmethod
    def tool_call_message(tool_name: str, args: str | None = None) -> MessageInput:
        content = f"{tool_name} {args}" if args else tool_name
        return MessageInput(speaker=SpeakerEnum.TOOL_CALL, content=content)

    @staticmethod
    def tool_result_message(tool_name: str, result: str) -> MessageInput:
        truncated = result[:200] + "..." if len(result) > 200 else result
        return MessageBuilder.system_message(f"Результат инструмента {tool_name}: {truncated}")

    @staticmethod
    def dtmf_input_message(digits: str) -> MessageInput:
        return MessageInput(speaker=SpeakerEnum.CALLER, content=f"[DTMF ввод: {digits}]")

    @staticmethod
    def hangup_request_message(attempt: int) -> MessageInput:
        return MessageBuilder.system_message(f"Запрошено завершение звонка ИИ (попытка {attempt})")

    @staticmethod
    def transfer_message(phone_number: str) -> MessageInput:
        return MessageBuilder.system_message(f"Перевод звонка на номер {phone_number}")

    @staticmethod
    def transfer_failed_message(error: str) -> MessageInput:
        return MessageBuilder.system_message(f"Ошибка перевода: {error}")

    @staticmethod
    def dtmf_send_message(digits: str) -> MessageInput:
        return MessageBuilder.system_message(f"Отправка DTMF: {digits}")

    @staticmethod
    def dtmf_send_failed_message(error: str) -> MessageInput:
        return MessageBuilder.system_message(f"Ошибка отправки DTMF: {error}")

    @staticmethod
    def sms_sent_message(to_number: str) -> MessageInput:
        return MessageBuilder.system_message(f"SMS успешно отправлено на {to_number}")

    @staticmethod
    def sms_failed_message(error: str) -> MessageInput:
        return MessageBuilder.system_message(f"Ошибка отправки SMS: {error}")

    @staticmethod
    def call_terminated_message(call_sid: str) -> MessageInput:
        return MessageBuilder.system_message(f"Звонок Twilio {call_sid} завершён")

    @staticmethod
    def termination_error_message(error: str) -> MessageInput:
        return MessageBuilder.system_message(f"Ошибка завершения звонка: {error}")

    @staticmethod
    def max_length_reached_message() -> MessageInput:
        return MessageBuilder.system_message("Достигнута максимальная длительность звонка, завершаем звонок")

    @staticmethod
    def emergency_failsafe_message() -> MessageInput:
        return MessageBuilder.system_message("АВАРИЯ: сработала главная страховка — принудительное завершение звонка")

    @staticmethod
    def whisper_message(text: str) -> MessageInput:
        return MessageBuilder.system_message(f"[WHISPER] {text}")  # TODO: Establish consistent prefix pattern

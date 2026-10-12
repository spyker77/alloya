from enum import StrEnum

from src.enums.assistant import VoiceGenderEnum, voice_gender
from src.enums.telephony import CallDirectionEnum

GOODBYE_LINE = "Спасибо за звонок, всего доброго!"
ESCALATE_LINE = "Секунду, соединяю вас с сотрудником — пожалуйста, не кладите трубку."
ESCALATE_UNAVAILABLE_LINE = "Сейчас не могу соединить с сотрудником. Помогу здесь — что нужно уточнить?"
ROUTE_ANNOUNCEMENT_LINE = "С вами продолжит {name}."
ROUTE_UNAVAILABLE_LINE = "Переключить сейчас не получится. Могу помочь с другим вопросом?"
TRANSFER_FAILED_LINE = "Не удалось соединить вас с сотрудником. Давайте продолжим, я постараюсь помочь."
TRANSFER_UNAVAILABLE_LINE = "К сожалению, перевести звонок сейчас не получается. Давайте я постараюсь помочь сама."
MAX_LENGTH_FAREWELL_LINE = (
    "К сожалению, время звонка подошло к концу. Если остались вопросы — перезвоните, пожалуйста. Всего доброго!"
)
IDLE_REENGAGE_LINE = "Вы ещё на связи? Я вас слушаю."
IDLE_FAREWELL_LINE = "Не слышу вас — если что, перезвоните. Всего доброго!"
HOLD_REASSURE_LINE = "Не торопитесь, я на связи."
TOOL_FILLER_LINES = (
    "Секунду, уточняю.",
    "Минутку, сейчас посмотрю.",
    "Сейчас проверю, секундочку.",
)
PROVIDER_STALLED_LINE = "Не получилось продолжить разговор. Перезвоните, пожалуйста, чуть позже."
PROVIDER_STALLED_CONFIRMED_LINE = (
    "Не получилось продолжить разговор. Есть выполненные действия — "
    "проверьте результат в вашей системе перед повторной попыткой."
)
PROVIDER_STALLED_ACCEPTED_LINE = (
    "Не получилось продолжить разговор. Есть принятые запросы без подтверждения выполнения. "
    "Проверьте их результат в вашей системе перед повторной попыткой."
)
PROVIDER_STALLED_UNKNOWN_LINE = (
    "Не получилось продолжить разговор. Есть запросы с неизвестным результатом. "
    "Они могли выполниться — проверьте их в вашей системе перед повторной попыткой."
)
CALLBACK_CONFIRM_PREFIX = "Готово, перезвоним вам "
CALLBACK_CONFIRM_DICTATED_PREFIX = "Готово, перезвоним на продиктованный номер "
CALLBACK_MOVED_PREFIX = "Перенесли, перезвоним вам "
CALLBACK_MOVED_DICTATED_PREFIX = "Перенесли, перезвоним на продиктованный номер "
CALLBACK_SOON_WORDING = "в ближайшие минуты"
CALLBACK_NUMBER_REPEAT_LINE = "Я не расслышала номер полностью. Продиктуйте его, пожалуйста, ещё раз."
CALLBACK_NUMBER_REPEAT_LINE_DTMF = (
    "Я не расслышала номер полностью. Продиктуйте его ещё раз — или наберите прямо на клавиатуре телефона, "
    "в конце нажмите решётку."
)
CALLBACK_UNAVAILABLE_LINE = "Не получилось запланировать звонок — подскажите, пожалуйста, дату и время ещё раз."
CALLBACK_UNVERIFIED_LINE = "Не удалось проверить условия перезвона. Звонок пока не назначен."
CALLBACK_MOVE_UNVERIFIED_LINE = "Не удалось проверить новые условия перезвона. Прежний звонок остаётся в силе."
CALLBACK_RETRY_LINE = f"{CALLBACK_UNVERIFIED_LINE} Попробовать ещё раз?"
CALLBACK_MOVE_RETRY_LINE = f"{CALLBACK_MOVE_UNVERIFIED_LINE} Попробовать ещё раз?"
CALLBACK_TIME_LINE = "Когда вам удобно перезвонить?"
CALLBACK_CANCEL_FAILED_LINE = "Отменить перезвон сейчас не получилось."
CALLBACK_WITHDRAWN_LINE = "Хорошо, перезванивать не будем."
MAX_LENGTH_WARNING_LINE = (
    "Предупрежу: через минуту звонок автоматически завершится. Если что-то осталось — скажите сейчас."
)
CALLBACK_CANCELLED_LINE = "Хорошо, отменила — перезванивать не будем."
CALLBACK_CANCELLED_LINE_MASCULINE = "Хорошо, отменил — перезванивать не будем."
CALLBACK_INELIGIBLE_LINE = "К сожалению, сейчас не смогу запланировать перезвон. Чем ещё могу помочь?"
RECONNECT_BRIDGE_LINE = "Одну секунду, пожалуйста."
RESTATE_AFTER_CUT_PREFIX = "Извините, меня прервало — повторю. "
CALLER_REPEAT_LINE = "Повторите, пожалуйста, последнюю фразу."
GOODBYE_LINE_OUTBOUND = "Спасибо, что уделили время, всего доброго!"
IDLE_FAREWELL_LINE_OUTBOUND = "Не слышу вас. Всего доброго!"
MAX_LENGTH_FAREWELL_LINE_OUTBOUND = "К сожалению, время звонка подошло к концу. Всего доброго!"
TRANSFER_UNAVAILABLE_LINE_MASCULINE = (
    "К сожалению, перевести звонок сейчас не получается. Давайте я постараюсь помочь сам."
)
CALLBACK_NUMBER_REPEAT_LINE_MASCULINE = "Я не расслышал номер полностью. Продиктуйте его, пожалуйста, ещё раз."
OPT_OUT_CONFIRM_LINE = "Поняла, больше не побеспокоим — убрала ваш номер из обзвона."
OPT_OUT_CONFIRM_LINE_MASCULINE = "Понял, больше не побеспокоим — убрал ваш номер из обзвона."
OPT_OUT_ACKNOWLEDGED_LINE = "Хорошо, поняла вас. Извините за беспокойство."
OPT_OUT_ACKNOWLEDGED_LINE_MASCULINE = "Хорошо, понял вас. Извините за беспокойство."
CALLBACK_NUMBER_REPEAT_LINE_DTMF_MASCULINE = (
    "Я не расслышал номер полностью. Продиктуйте его ещё раз — или наберите прямо на клавиатуре телефона, "
    "в конце нажмите решётку."
)


class SpokenLineEnum(StrEnum):
    GOODBYE = "goodbye"
    IDLE_FAREWELL = "idle_farewell"
    MAX_LENGTH_FAREWELL = "max_length_farewell"
    MAX_LENGTH_WARNING = "max_length_warning"
    TRANSFER_UNAVAILABLE = "transfer_unavailable"
    CALLBACK_NUMBER_REPEAT = "callback_number_repeat"
    CALLBACK_NUMBER_REPEAT_DTMF = "callback_number_repeat_dtmf"
    CALLBACK_CANCELLED = "callback_cancelled"
    OPT_OUT_CONFIRM = "opt_out_confirm"
    OPT_OUT_ACKNOWLEDGED = "opt_out_acknowledged"


SPOKEN_LINES: dict[SpokenLineEnum, dict[CallDirectionEnum, dict[VoiceGenderEnum, str]]] = {
    SpokenLineEnum.GOODBYE: {
        CallDirectionEnum.INCOMING: {
            VoiceGenderEnum.FEMININE: GOODBYE_LINE,
            VoiceGenderEnum.MASCULINE: GOODBYE_LINE,
        },
        CallDirectionEnum.OUTGOING: {
            VoiceGenderEnum.FEMININE: GOODBYE_LINE_OUTBOUND,
            VoiceGenderEnum.MASCULINE: GOODBYE_LINE_OUTBOUND,
        },
    },
    SpokenLineEnum.IDLE_FAREWELL: {
        CallDirectionEnum.INCOMING: {
            VoiceGenderEnum.FEMININE: IDLE_FAREWELL_LINE,
            VoiceGenderEnum.MASCULINE: IDLE_FAREWELL_LINE,
        },
        CallDirectionEnum.OUTGOING: {
            VoiceGenderEnum.FEMININE: IDLE_FAREWELL_LINE_OUTBOUND,
            VoiceGenderEnum.MASCULINE: IDLE_FAREWELL_LINE_OUTBOUND,
        },
    },
    SpokenLineEnum.MAX_LENGTH_FAREWELL: {
        CallDirectionEnum.INCOMING: {
            VoiceGenderEnum.FEMININE: MAX_LENGTH_FAREWELL_LINE,
            VoiceGenderEnum.MASCULINE: MAX_LENGTH_FAREWELL_LINE,
        },
        CallDirectionEnum.OUTGOING: {
            VoiceGenderEnum.FEMININE: MAX_LENGTH_FAREWELL_LINE_OUTBOUND,
            VoiceGenderEnum.MASCULINE: MAX_LENGTH_FAREWELL_LINE_OUTBOUND,
        },
    },
    SpokenLineEnum.TRANSFER_UNAVAILABLE: {
        CallDirectionEnum.INCOMING: {
            VoiceGenderEnum.FEMININE: TRANSFER_UNAVAILABLE_LINE,
            VoiceGenderEnum.MASCULINE: TRANSFER_UNAVAILABLE_LINE_MASCULINE,
        },
        CallDirectionEnum.OUTGOING: {
            VoiceGenderEnum.FEMININE: TRANSFER_UNAVAILABLE_LINE,
            VoiceGenderEnum.MASCULINE: TRANSFER_UNAVAILABLE_LINE_MASCULINE,
        },
    },
    SpokenLineEnum.CALLBACK_NUMBER_REPEAT: {
        CallDirectionEnum.INCOMING: {
            VoiceGenderEnum.FEMININE: CALLBACK_NUMBER_REPEAT_LINE,
            VoiceGenderEnum.MASCULINE: CALLBACK_NUMBER_REPEAT_LINE_MASCULINE,
        },
        CallDirectionEnum.OUTGOING: {
            VoiceGenderEnum.FEMININE: CALLBACK_NUMBER_REPEAT_LINE,
            VoiceGenderEnum.MASCULINE: CALLBACK_NUMBER_REPEAT_LINE_MASCULINE,
        },
    },
    SpokenLineEnum.CALLBACK_NUMBER_REPEAT_DTMF: {
        CallDirectionEnum.INCOMING: {
            VoiceGenderEnum.FEMININE: CALLBACK_NUMBER_REPEAT_LINE_DTMF,
            VoiceGenderEnum.MASCULINE: CALLBACK_NUMBER_REPEAT_LINE_DTMF_MASCULINE,
        },
        CallDirectionEnum.OUTGOING: {
            VoiceGenderEnum.FEMININE: CALLBACK_NUMBER_REPEAT_LINE_DTMF,
            VoiceGenderEnum.MASCULINE: CALLBACK_NUMBER_REPEAT_LINE_DTMF_MASCULINE,
        },
    },
    SpokenLineEnum.MAX_LENGTH_WARNING: {
        CallDirectionEnum.INCOMING: {
            VoiceGenderEnum.FEMININE: MAX_LENGTH_WARNING_LINE,
            VoiceGenderEnum.MASCULINE: MAX_LENGTH_WARNING_LINE,
        },
        CallDirectionEnum.OUTGOING: {
            VoiceGenderEnum.FEMININE: MAX_LENGTH_WARNING_LINE,
            VoiceGenderEnum.MASCULINE: MAX_LENGTH_WARNING_LINE,
        },
    },
    SpokenLineEnum.CALLBACK_CANCELLED: {
        CallDirectionEnum.INCOMING: {
            VoiceGenderEnum.FEMININE: CALLBACK_CANCELLED_LINE,
            VoiceGenderEnum.MASCULINE: CALLBACK_CANCELLED_LINE_MASCULINE,
        },
        CallDirectionEnum.OUTGOING: {
            VoiceGenderEnum.FEMININE: CALLBACK_CANCELLED_LINE,
            VoiceGenderEnum.MASCULINE: CALLBACK_CANCELLED_LINE_MASCULINE,
        },
    },
    SpokenLineEnum.OPT_OUT_CONFIRM: {
        CallDirectionEnum.INCOMING: {
            VoiceGenderEnum.FEMININE: OPT_OUT_CONFIRM_LINE,
            VoiceGenderEnum.MASCULINE: OPT_OUT_CONFIRM_LINE_MASCULINE,
        },
        CallDirectionEnum.OUTGOING: {
            VoiceGenderEnum.FEMININE: OPT_OUT_CONFIRM_LINE,
            VoiceGenderEnum.MASCULINE: OPT_OUT_CONFIRM_LINE_MASCULINE,
        },
    },
    SpokenLineEnum.OPT_OUT_ACKNOWLEDGED: {
        CallDirectionEnum.INCOMING: {
            VoiceGenderEnum.FEMININE: OPT_OUT_ACKNOWLEDGED_LINE,
            VoiceGenderEnum.MASCULINE: OPT_OUT_ACKNOWLEDGED_LINE_MASCULINE,
        },
        CallDirectionEnum.OUTGOING: {
            VoiceGenderEnum.FEMININE: OPT_OUT_ACKNOWLEDGED_LINE,
            VoiceGenderEnum.MASCULINE: OPT_OUT_ACKNOWLEDGED_LINE_MASCULINE,
        },
    },
}


def spoken_line(kind: SpokenLineEnum, direction: CallDirectionEnum, voice: str) -> str:
    return SPOKEN_LINES[kind][direction][voice_gender(voice)]

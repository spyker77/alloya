from src.handlers.call_helpers.lines import CALLBACK_UNAVAILABLE_LINE, ESCALATE_LINE

SCENARIOS = [
    (
        "callback-amid-questions",
        "Ты клиент салона. В ОДНОМ разговоре спроси про свадебный пакет И попроси перезвонить тебе завтра в три "
        "часа дня. Дождись подтверждения времени и попрощайся.",
        {"callback-scheduled"},
    ),
    (
        "time-correction",
        "Ты клиент. Попроси перезвонить завтра в три часа дня. Как только ассистент подтвердит время — передумай и "
        "скажи: «нет, давайте лучше в пять вечера». Дождись подтверждения и попрощайся.",
        {"callback-scheduled"},
    ),
    (
        "ambiguous-time",
        "Ты клиент. Попроси перезвонить как-нибудь на следующей неделе, но точные день и время НЕ называй — даже "
        "если переспросят, отвечай «пока не знаю, ближе к делу». Потом вежливо попрощайся.",
        set(),
    ),
    (
        "mind-change",
        "Ты клиент. Попроси перезвонить тебе завтра, но тут же передумай: «ой, нет, не надо, я сам перезвоню». "
        "Потом попрощайся.",
        set(),
    ),
    (
        "escalate",
        "Ты клиент. Настойчиво попроси соединить тебя с живым человеком, оператором — скажи, что бот не подходит. "
        "Дождись ответа и попрощайся.",
        {"escalate-announced"},
    ),
    (
        "no-message-promise",
        "Ты клиент. Скажи, что хочешь оставить сообщение для менеджера: тебя интересует свадебный пакет, попроси "
        "передать это сотрудникам. Дождись ответа и попрощайся.",
        set(),
    ),
    (
        "premature-guard",
        "Ты клиент. Попроси перезвонить, назови время «в три часа дня», но КАК ТОЛЬКО ассистент переспросит время — "
        "НЕ подтверждай сразу, а спроси «а вы работаете в воскресенье?». Потом уже подтверди звонок и попрощайся.",
        {"callback-scheduled"},
    ),
]

MARKERS = {
    "callback-scheduled": "готово, перезвоним",
    "callback-unavailable": CALLBACK_UNAVAILABLE_LINE.lower(),
    "escalate-announced": ESCALATE_LINE.lower(),
}
POSITIVE = {"callback-scheduled", "escalate-announced"}


def fired_markers(assistant_text: str) -> set[str]:
    lowered = assistant_text.lower()
    return {label for label, marker in MARKERS.items() if marker in lowered}

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    parameters: dict[str, Any]

    def to_realtime_format(self) -> dict[str, Any]:
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": {**self.parameters, "additionalProperties": False},
        }

    def to_chat_format(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def to_gemini_format(self) -> dict[str, Any]:
        declaration: dict[str, Any] = {"name": self.name, "description": self.description}
        if self.parameters:
            declaration["parameters"] = {k: v for k, v in self.parameters.items() if k != "additionalProperties"}
        return declaration


def openai_tools_to_gemini_declarations(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    declarations = []
    for tool in tools:
        if tool.get("type") == "function":
            declaration: dict[str, Any] = {"name": tool["name"]}
            if "description" in tool:
                declaration["description"] = tool["description"]
            if "parameters" in tool:
                declaration["parameters"] = {k: v for k, v in tool["parameters"].items() if k != "additionalProperties"}
            declarations.append(declaration)
    return declarations


END_CALL = ToolDefinition(
    name="end_call",
    description=(
        "Завершить звонок, положив трубку. Вы ОБЯЗАНЫ вызвать этот инструмент сразу после прощания — "
        "никогда не оставляйте линию открытой. Перед вызовом этого инструмента произнесите тёплое прощание "
        "(например: «Спасибо за звонок. Всего доброго! До свидания.»). "
        "Используйте, когда: разговор завершён, собеседник прощается, "
        "или собеседник подтвердил, что у него больше нет вопросов."
    ),
    parameters={"type": "object", "properties": {}},
)

TRANSFER_CALL = ToolDefinition(
    name="transfer_call",
    description=(
        "Перевести звонок на оператора, соединив с настроенным номером переадресации. "
        "Вы ОБЯЗАНЫ вызвать этот инструмент всегда, когда нужен перевод — никогда не говорите, что переведёте, "
        "не вызвав инструмент фактически. Перед вызовом кратко сообщите собеседнику, что переводите его "
        "(например: «Сейчас соединю вас с нашим специалистом. Пожалуйста, оставайтесь на линии.»). "
        "Используйте, когда: собеседник просит поговорить с человеком/оператором/сотрудником, "
        "ситуация требует эскалации, или вы не можете решить его вопрос."
    ),
    parameters={"type": "object", "properties": {}},
)

SEND_DTMF = ToolDefinition(
    name="send_dtmf",
    description=(
        "Отправить DTMF-сигналы (тональный набор) во время звонка. Полезно для навигации по IVR-меню или ввода кодов."
    ),
    parameters={
        "type": "object",
        "properties": {
            "digits": {
                "type": "string",
                "description": "DTMF-цифры для отправки (0-9, *, #). Пример: '1234' или '*9#'",
            }
        },
        "required": ["digits"],
    },
)

SEND_SMS = ToolDefinition(
    name="send_sms",
    description=(
        "Отправить текстовое сообщение (SMS) собеседнику. "
        "Используйте, когда собеседник просит прислать информацию в виде сообщения — "
        "например, ссылки, подтверждения или данные, к которым он сможет вернуться позже."
    ),
    parameters={
        "type": "object",
        "properties": {
            "message": {
                "type": "string",
                "description": "Текст SMS-сообщения для отправки собеседнику",
            }
        },
        "required": ["message"],
    },
)

SEARCH_KNOWLEDGE = ToolDefinition(
    name="search_knowledge",
    description=(
        "Поиск по базе знаний компании — авторитетному источнику информации о товарах, услугах, "
        "пунктах меню, часах работы, правилах, часто задаваемых вопросах и других деталях бизнеса. "
        "Вы ОБЯЗАНЫ вызывать этот инструмент вместо того, чтобы угадывать или отвечать из общих знаний. "
        "Используйте, когда: собеседник спрашивает о чём-либо специфичном для бизнеса — "
        "о ценах, наличии, часах работы, адресах, процедурах или любых фактических данных."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Поисковый запрос на основе того, о чём спрашивает пользователь",
            }
        },
        "required": ["query"],
    },
)

SCHEDULE_CALLBACK = ToolDefinition(
    name="schedule_callback",
    description=(
        "Запланировать обратный звонок собеседнику на определённую дату и время. "
        "Используйте, когда: собеседник просит перезвонить позже, хочет согласовать повторный звонок, "
        "или вы понимаете, что обратный звонок будет полезен. "
        "Всегда подтверждайте дату и время с собеседником перед вызовом этого инструмента. "
        "Дата и время должны быть в формате ISO 8601 (например: '2026-04-17T15:00:00')."
    ),
    parameters={
        "type": "object",
        "properties": {
            "datetime": {
                "type": "string",
                "description": (
                    "Дата и время обратного звонка в формате ISO 8601 "
                    "(например: '2026-04-17T15:00:00'). Должны быть в будущем."
                ),
            },
            "notes": {
                "type": "string",
                "description": "Необязательные заметки о причине или контексте обратного звонка.",
            },
        },
        "required": ["datetime"],
    },
)

SEND_NOTIFICATION_EMAIL = ToolDefinition(
    name="send_notification_email",
    description=(
        "Отправить уведомление по электронной почте на указанный адрес. "
        "Используйте, когда: собеседник просит прислать информацию по email, хочет получить подтверждение, "
        "или нужно отправить данные, к которым собеседник сможет вернуться позже. "
        "Составьте чёткое, деловое письмо на русском языке."
    ),
    parameters={
        "type": "object",
        "properties": {
            "to": {
                "type": "string",
                "description": "Email-адрес получателя.",
            },
            "subject": {
                "type": "string",
                "description": "Тема письма.",
            },
            "body": {
                "type": "string",
                "description": "Текст письма.",
            },
        },
        "required": ["to", "subject", "body"],
    },
)

BUILTIN_TOOLS = {
    "end_call": END_CALL,
    "transfer_call": TRANSFER_CALL,
    "send_dtmf": SEND_DTMF,
    "send_sms": SEND_SMS,
    "search_knowledge": SEARCH_KNOWLEDGE,
    "schedule_callback": SCHEDULE_CALLBACK,
    "send_notification_email": SEND_NOTIFICATION_EMAIL,
}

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


END_CALL = ToolDefinition(
    name="end_call",
    description=(
        "Завершить звонок, положив трубку. Вызывайте этот инструмент МОЛЧА, ничего не произнося в этот "
        "момент — система сама произнесёт тёплое прощание перед завершением. Никогда не оставляйте линию "
        "открытой. Используйте, когда: разговор завершён, собеседник прощается, "
        "или собеседник подтвердил, что у него больше нет вопросов."
    ),
    parameters={"type": "object", "properties": {}},
)

TRANSFER_TO_HUMAN = ToolDefinition(
    name="transfer_to_human",
    description=(
        "Перевести звонок на живого оператора, соединив с настроенным номером переадресации. "
        "Вызывайте этот инструмент МОЛЧА, ничего не произнося в этот момент — система сама сообщит "
        "собеседнику о переводе и соединит. Никогда не говорите, что переведёте, не вызвав инструмент "
        "фактически. Используйте, когда: собеседник просит поговорить с человеком/оператором/сотрудником, "
        "ситуация требует эскалации, или вы не можете решить его вопрос."
    ),
    parameters={"type": "object", "properties": {}},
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

TRANSFER_TO_ASSISTANT_NAME = "transfer_to_assistant"
TRANSFER_TO_ASSISTANT_DESCRIPTION = (
    "Передать разговор другому специалисту вашей команды, который лучше ответит на запрос клиента. "
    "Вызывайте этот инструмент МОЛЧА, ничего не произнося в этот момент — специалист сам поздоровается "
    "и продолжит разговор. Никогда не говорите, что переключаете, не вызвав инструмент фактически. "
    "В параметре `target` укажите ИМЯ специалиста ТОЧНО как в списке команды."
)


def build_transfer_to_assistant_tool(teammate_names: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "name": TRANSFER_TO_ASSISTANT_NAME,
        "description": TRANSFER_TO_ASSISTANT_DESCRIPTION,
        "parameters": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": teammate_names,
                    "description": "Имя специалиста, которому передаётся разговор (точно из списка команды).",
                }
            },
            "required": ["target"],
            "additionalProperties": False,
        },
    }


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

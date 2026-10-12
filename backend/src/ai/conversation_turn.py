from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from src.ai.control import ControlOutcome
from src.ai.tool_call_parsing import (
    contains_code_fence,
    contains_inline_tool_call,
    contains_realtime_tool_leak,
    contains_spoken_json_object,
    contains_tool_result_tag,
    has_speakable_content,
)
from src.enums.telephony import CallerIntentEnum, ControlAction, ConversationSpeechEnum, SideActionEnum

REASONING_MARKERS = ("<think>", "</think>", "<｜", "<ds_safety>")
CONVERSATION_TURN_TOOL_NAME = "conversation_turn"
CONVERSATION_BASIS_MAX_CHARACTERS = 1024
CONVERSATION_BASIS_INSTRUCTION = (
    "\nВ basis кратко процитируй ещё не отвеченную просьбу словами собеседника и укажи факты компании "
    "для ответа либо недостающее обязательное уточнение. Не заменяй просьбу пересказом предыдущих тем. "
    "Реплики — распознанная речь: вопрос может не иметь вопросительного знака. "
    "Отказ от действия отменяет только действие, явный отказ от ответа отменяет вопрос. "
    "Прощание само по себе вопрос не отменяет. Если компания требует уточнение перед ответом, "
    "сначала задай только этот вопрос: найденная цена не выполняет обязательное условие. "
    "Не придумывай отсутствующие условия и не спрашивай уже выясненное. "
    "Затем выбери intent, actions, action и speech по правилам выше. "
    "Если нужно ответить, но данных нет, честно скажи об этом. basis не озвучивается."
)

CONVERSATION_TURN_POLICY = """\
## Следующий шаг разговора
Для следующей реплики или управления разговором вызови conversation_turn. Для действия во внешней системе выбери соответствующий доступный инструмент. Верни ровно один вызов инструмента без текста рядом с ним. Только speech внутри conversation_turn будет озвучено.
- Обычный ответ: action=stay, actions=[], speech — короткий ответ по текущей задаче. Профильного специалиста уже выбрала платформа; не объявляй новый перевод. reachable_specialists описывает доступную помощь коллег, а не твои факты или инструменты. Отсутствие ответа у тебя не означает отсутствие такой помощи в звонке. external_calls_allowed_in_this_reply=false запрещает вызовы только в этой реплике, а не отключает подключённые системы.
- end: собеседник явно заканчивает весь разговор, а не отказывается от отдельного действия. Более поздняя просьба продолжить или новый вопрос после прощания возвращает action=stay. Если остался последний вопрос перед прощанием, выбери intent=question, actions=[] и подготовь в speech короткий ответ с прощанием. Без оставшегося вопроса, в том числе после явного отказа от ответа, intent=other: можно кратко попрощаться или оставить speech="", тогда попрощается платформа. Подтверждение времени звонка — не прощание. Прощание ассистента не доказывает намерение собеседника.
- escalate: собеседник просит живого человека и перевод доступен.
- hold: собеседник просит время и сам продолжит. aside: говорит кому-то рядом. В обоих случаях action=stay, actions=[], speech="". Не отвечай на фоновую речь и не выполняй просьбу в середине исправления.
- Телефонные actions не зависят от специальности. schedule_callback — прямая просьба о перезвоне, уточнение его условий или согласие с прочитанными платформой условиями. Передавай запрос и при неполных данных: платформа сама проверит их и спросит подтверждение. Время визита, встречи или доставки не разрешает перезвон. Не предлагай перезвон сам.
- cancel_callback — собеседник явно отозвал просьбу о перезвоне или отменяет назначенный телефонный звонок, не заказ или запись на приём. Платформа различит открытую просьбу и назначенный звонок. Если собеседник одновременно прощается, action=end. opt_out — явный запрет будущих звонков, не обычное прощание. Перечисли обе операции только если собеседник просил обе; не сочетай запрет звонков с новым перезвоном.
- Только серверные результаты подтверждают действия. Обещание или отказ ассистента не создают результат. Выполненное не повторяй; исправление условий — новый запрос, а благодарность или согласие после подтверждённого результата — нет. Не теряй неподтверждённую просьбу при прощании и не открывай отозванную заново.
- callback_request_open и callback_read_back в состоянии платформы — открытая просьба и действительно произнесённый вопрос об условиях. Это ещё не назначенный звонок. При согласии с ним выбирай schedule_callback, даже если собеседник добавил самостоятельный вопрос. Благодарность после completed.schedule_callback не требует нового действия или повторного подтверждения.
- callback_confirmation хранит точный результат и факт доставки его подтверждения. Если delivered=false, платформа ещё должна произнести line; не заменяй её обещанием передать номер, уведомить сотрудников или сообщить о результате. Пока подтверждение не доставлено, обычный ответ допустим только на самостоятельный вопрос: intent=question. Если вопроса нет, верни action=stay, actions=[], intent=other, speech="" — подтверждение произнесёт платформа. После доставки простое подтверждение собеседника не требует ещё одной реплики: верни action=stay, actions=[], intent=other, speech="" и слушай. Если собеседник задал вопрос, попросил повторить условия или завершает разговор, ответь на его текущую просьбу, не подтверждай перезвон заново без неё.
- intent=question: текущая просьба собеседника содержит самостоятельный вопрос. Определи intent до своего ответа: заполненное speech не превращает question в other. Повторно заданный вопрос требует ответа, даже если его обсуждали раньше. Явно отменённый вопрос больше не просьба. Вопрос о самом телефонном действии не является второй задачей.
Если callback_awaiting_caller=true, платформа уже спросила подтверждение и собеседник ещё не ответил. Не повторяй действие или вопрос. Ответь только на отдельный оставшийся вопрос; если его нет, верни action=stay, actions=[], intent=other, speech="" и слушай.
При escalate поле speech всегда пустое. При end непустое speech допустимо без телефонных actions: ответ и прощание либо только прощание. Пока подтверждение перезвона не доставлено, разрешён лишь ответ на самостоятельный вопрос, а не прощание вместо подтверждения. Телефонное действие выполнит платформа и сообщит результат. Если вместе с schedule_callback или cancel_callback задан самостоятельный вопрос, не зависящий от результата действия, выбери action=stay, intent=question и подготовь в speech только ответ на этот вопрос. Этот ответ прозвучит перед выполнением действия; его результат сообщит платформа. Не включай в speech подтверждение или отказ по действию. Если ответ зависит от ещё неизвестного результата или данных недостаточно, оставь speech пустым: после действия получишь его результат. При других actions поле speech пустое.
Прежние реплики сохраняют историю, но не заменяют исходные факты для нового расчёта. Исправленные условия требуют актуальных данных. Прежнюю сумму можно повторить по просьбе вспомнить прежний ответ, не выдавая её за результат нового расчёта.
"""


class ConversationTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[ControlAction.STAY, ControlAction.END, ControlAction.ESCALATE]
    actions: list[SideActionEnum] = Field(max_length=len(SideActionEnum))
    intent: CallerIntentEnum
    speech: str = Field(max_length=4000)

    @model_validator(mode="after")
    def validate_turn(self, info: ValidationInfo):
        permission = (info.context or {}).get("speech_permission", ConversationSpeechEnum.REQUIRED)
        if (
            any(marker in self.speech for marker in REASONING_MARKERS)
            or contains_inline_tool_call(self.speech)
            or contains_code_fence(self.speech)
            or contains_tool_result_tag(self.speech)
            or contains_spoken_json_object(self.speech)
            or contains_realtime_tool_leak(
                self.speech, (info.context or {}).get("tool_names", frozenset()) | {CONVERSATION_TURN_TOOL_NAME}
            )
        ):
            raise ValueError("Speech contains a protocol marker")
        if len(self.actions) != len(set(self.actions)):
            raise ValueError("Duplicate telephone actions")
        if SideActionEnum.OPT_OUT in self.actions and SideActionEnum.SCHEDULE_CALLBACK in self.actions:
            raise ValueError("A suppression cannot schedule another call")
        if (
            self.speech
            and permission is ConversationSpeechEnum.ANSWER_ONLY
            and self.intent is not CallerIntentEnum.QUESTION
        ):
            raise ValueError("Platform-owned confirmation permits only an independent spoken answer")
        if self.intent in (CallerIntentEnum.HOLD, CallerIntentEnum.ASIDE):
            if self.action is not ControlAction.STAY or self.actions or self.speech.strip():
                raise ValueError("Waiting does not speak or execute actions")
        elif self.action is not ControlAction.STAY or self.actions:
            if self.speech and not (
                has_speakable_content(self.speech)
                and (
                    (
                        self.action is ControlAction.END
                        and not self.actions
                        and self.intent in (CallerIntentEnum.QUESTION, CallerIntentEnum.OTHER)
                    )
                    or (
                        self.action is ControlAction.STAY
                        and self.intent is CallerIntentEnum.QUESTION
                        and len(self.actions) == 1
                        and self.actions[0] in (SideActionEnum.SCHEDULE_CALLBACK, SideActionEnum.CANCEL_CALLBACK)
                    )
                )
            ):
                raise ValueError("Control and speech are separate outcomes")
        elif not has_speakable_content(self.speech) and (
            self.speech or self.intent is not CallerIntentEnum.OTHER or permission is ConversationSpeechEnum.REQUIRED
        ):
            raise ValueError("An answer must contain speech")
        if (
            self.action is ControlAction.END
            and self.intent is CallerIntentEnum.QUESTION
            and (not has_speakable_content(self.speech) or self.actions)
        ):
            raise ValueError("An unanswered question cannot end the call")
        return self

    def outcome(self) -> ControlOutcome:
        return ControlOutcome(self.action, None, None, actions=self.actions, intent=self.intent)


class ConversationDecision(ConversationTurn):
    basis: str = Field(
        strict=True,
        min_length=1,
        max_length=CONVERSATION_BASIS_MAX_CHARACTERS,
        description=CONVERSATION_BASIS_INSTRUCTION.strip(),
    )


def conversation_turn_schema(permission: ConversationSpeechEnum) -> dict:
    schema = ConversationTurn.model_json_schema()
    waiting = [CallerIntentEnum.HOLD.value, CallerIntentEnum.ASIDE.value]
    responding = [intent.value for intent in CallerIntentEnum if intent.value not in waiting]
    schema["properties"]["actions"]["uniqueItems"] = True
    schema["properties"]["actions"]["not"] = {
        "allOf": [
            {"contains": {"const": action.value}}
            for action in (SideActionEnum.OPT_OUT, SideActionEnum.SCHEDULE_CALLBACK)
        ]
    }
    schema["not"] = {
        "properties": {
            "action": {"const": ControlAction.END.value},
            "intent": {"const": CallerIntentEnum.QUESTION.value},
            "speech": {"maxLength": 0},
        }
    }
    schema["anyOf"] = [
        {
            "properties": {
                "action": {"const": ControlAction.END.value},
                "actions": {"maxItems": 0},
                "intent": {
                    "enum": [CallerIntentEnum.QUESTION.value]
                    if permission is ConversationSpeechEnum.ANSWER_ONLY
                    else [CallerIntentEnum.QUESTION.value, CallerIntentEnum.OTHER.value]
                },
                "speech": {"minLength": 1},
            },
        },
        {
            "properties": {
                "action": {"const": ControlAction.STAY.value},
                "actions": {"maxItems": 0},
                "intent": {
                    "enum": [CallerIntentEnum.QUESTION.value]
                    if permission is ConversationSpeechEnum.ANSWER_ONLY
                    else responding
                },
                "speech": {"minLength": 1},
            }
        },
        {
            "properties": {
                "action": {"const": ControlAction.STAY.value},
                "actions": {"maxItems": 0},
                "intent": {
                    "enum": waiting
                    + ([CallerIntentEnum.OTHER.value] if permission is not ConversationSpeechEnum.REQUIRED else [])
                },
                "speech": {"maxLength": 0},
            }
        },
        {
            "properties": {"intent": {"enum": responding}, "speech": {"maxLength": 0}},
            "anyOf": [
                {"properties": {"action": {"enum": [ControlAction.END.value, ControlAction.ESCALATE.value]}}},
                {"properties": {"actions": {"minItems": 1}}},
            ],
        },
        {
            "properties": {
                "action": {"const": ControlAction.STAY.value},
                "actions": {
                    "minItems": 1,
                    "maxItems": 1,
                    "items": {"enum": [SideActionEnum.SCHEDULE_CALLBACK.value, SideActionEnum.CANCEL_CALLBACK.value]},
                },
                "intent": {"const": CallerIntentEnum.QUESTION.value},
                "speech": {"minLength": 1},
            },
        },
    ]
    return schema


def conversation_decision_schema(permission: ConversationSpeechEnum) -> dict:
    schema = conversation_turn_schema(permission)
    basis = ConversationDecision.model_json_schema()["properties"]["basis"]
    schema["properties"] = {
        "basis": {key: value for key, value in basis.items() if key != "title"},
        **{name: schema["properties"][name] for name in ("speech", "intent", "actions", "action")},
    }
    schema["required"] = list(schema["properties"])
    return schema

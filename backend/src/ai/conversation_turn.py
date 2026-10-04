from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from src.ai.control import ControlOutcome
from src.ai.tool_call_parsing import has_speakable_content
from src.enums.telephony import CallerIntentEnum, ControlAction, SideActionEnum

REASONING_MARKERS = ("<think>", "</think>", "<｜", "<ds_safety>")
CONVERSATION_TURN_TOOL_NAME = "conversation_turn"

CONVERSATION_TURN_POLICY = """\
## Следующий шаг разговора
Для следующей реплики или управления разговором вызови conversation_turn. Для действия во внешней системе выбери соответствующий доступный инструмент. Верни ровно один вызов инструмента без текста рядом с ним. Только speech внутри conversation_turn будет озвучено.
- Обычный ответ: action=stay, actions=[], speech — короткий ответ по текущей задаче. Профильного специалиста уже выбрала платформа; не объявляй новый перевод.
- end: собеседник явно заканчивает разговор, без нового вопроса. Подтверждение времени звонка — не прощание. Прощание ассистента не доказывает намерение собеседника.
- escalate: собеседник просит живого человека и перевод доступен.
- hold: собеседник просит время и сам продолжит. aside: говорит кому-то рядом. В обоих случаях action=stay, actions=[], speech="". Не отвечай на фоновую речь и не выполняй просьбу в середине исправления.
- Телефонные actions не зависят от специальности. schedule_callback — прямая просьба о перезвоне, уточнение его условий или согласие с прочитанными платформой условиями. Передавай запрос и при неполных данных: платформа сама проверит их и спросит подтверждение. Время визита, встречи или доставки не разрешает перезвон. Не предлагай перезвон сам.
- cancel_callback — собеседник явно отозвал просьбу о перезвоне или отменяет назначенный телефонный звонок, не заказ или запись на приём. Платформа различит открытую просьбу и назначенный звонок. Если собеседник одновременно прощается, action=end. opt_out — явный запрет будущих звонков, не обычное прощание. Перечисли обе операции только если собеседник просил обе; не сочетай запрет звонков с новым перезвоном.
- Только серверные результаты подтверждают действия. Обещание или отказ ассистента не создают результат. Выполненное не повторяй; исправление условий — новый запрос, а благодарность или согласие после подтверждённого результата — нет. Не теряй неподтверждённую просьбу при прощании и не открывай отозванную заново.
- callback_request_open и callback_read_back в состоянии платформы — открытая просьба и действительно произнесённый вопрос об условиях. Это ещё не назначенный звонок. При согласии с ним выбирай schedule_callback, даже если собеседник добавил самостоятельный вопрос; тогда intent=question и speech="". Сначала платформа подтвердит результат, затем ты ответишь на оставшийся вопрос. Благодарность после completed.schedule_callback не требует нового действия или повторного подтверждения.
- callback_confirmation хранит точный результат и факт доставки его подтверждения. Если delivered=false, платформа ещё должна произнести line; не заменяй её обещанием передать номер, уведомить сотрудников или сообщить о результате. Пока подтверждение не доставлено, обычный ответ допустим только на самостоятельный вопрос: intent=question. Если вопроса нет, верни action=stay, actions=[], intent=other, speech="" — подтверждение произнесёт платформа. После доставки не повторяй подтверждение без просьбы; ответь на самостоятельный вопрос или попрощайся.
- intent=question: после действия остаётся самостоятельный вопрос, на который ещё нужно ответить. Вопрос о самом действии не является второй задачей.
Если callback_awaiting_caller=true, платформа уже спросила подтверждение и собеседник ещё не ответил. Не повторяй действие или вопрос. Ответь только на отдельный оставшийся вопрос; если его нет, верни action=stay, actions=[], intent=other, speech="" и слушай.
При end/escalate или непустом actions поле speech всегда пустое. Платформа выполнит запрос и сообщит результат. Не дублируй её подтверждение: после результата ответь только на оставшийся вопрос.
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
        if any(marker in self.speech for marker in REASONING_MARKERS):
            raise ValueError("Speech contains a protocol marker")
        if len(self.actions) != len(set(self.actions)):
            raise ValueError("Duplicate telephone actions")
        if SideActionEnum.OPT_OUT in self.actions and SideActionEnum.SCHEDULE_CALLBACK in self.actions:
            raise ValueError("A suppression cannot schedule another call")
        if self.intent in (CallerIntentEnum.HOLD, CallerIntentEnum.ASIDE):
            if self.action is not ControlAction.STAY or self.actions or self.speech.strip():
                raise ValueError("Waiting does not speak or execute actions")
        elif self.action is not ControlAction.STAY or self.actions:
            if self.speech.strip():
                raise ValueError("Control and speech are separate outcomes")
        elif self.speech and (info.context or {}).get("allow_silence") and self.intent is not CallerIntentEnum.QUESTION:
            raise ValueError("Platform-owned confirmation permits only an independent spoken answer")
        elif not has_speakable_content(self.speech) and (
            self.speech or self.intent is not CallerIntentEnum.OTHER or not (info.context or {}).get("allow_silence")
        ):
            raise ValueError("An answer must contain speech")
        if self.action is ControlAction.END and self.intent is CallerIntentEnum.QUESTION:
            raise ValueError("An unanswered question cannot end the call")
        return self

    def outcome(self) -> ControlOutcome:
        return ControlOutcome(self.action, None, None, actions=self.actions, intent=self.intent)


def conversation_turn_schema(allow_silence: bool) -> dict:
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
        }
    }
    schema["anyOf"] = [
        {
            "properties": {
                "action": {"const": ControlAction.STAY.value},
                "actions": {"maxItems": 0},
                "intent": {"enum": [CallerIntentEnum.QUESTION.value] if allow_silence else responding},
                "speech": {"minLength": 1},
            }
        },
        {
            "properties": {
                "action": {"const": ControlAction.STAY.value},
                "actions": {"maxItems": 0},
                "intent": {"enum": waiting + ([CallerIntentEnum.OTHER.value] if allow_silence else [])},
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
    ]
    return schema

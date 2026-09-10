from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext

from src.ai.agents.prompt_guards import TRANSCRIPT_INJECTION_GUARD
from src.enums.telephony import CallbackDestinationEnum
from src.infrastructure.yandex import build_default_agent_model


class ExtractedCallback(BaseModel):
    requested: bool = Field(
        default=True,
        description="true, если к концу разговора действует просьба перезвонить; false, если перезвон не просили или отменили и не попросили снова.",
    )
    datetime_iso: str | None = Field(
        default=None,
        description="Дата и время обратного звонка в ISO 8601 (ГГГГ-ММ-ДДTчч:мм:сс), в будущем; null если не названо/неясно/в прошлом.",
    )
    phone: str | None = Field(
        default=None,
        description="Номер телефона для alternate, только цифры; null для current_line и unchanged или если цифры неразборчивы.",
    )
    asap: bool = Field(
        default=False,
        description="true, если просят перезвонить как можно скорее, сейчас, в ближайшее время — без конкретных даты и времени.",
    )
    destination: CallbackDestinationEnum = Field(
        description="Изменение адресата: unchanged — номер не выбирал, уточнил только время или отменил просьбу; current_line — явно сказал звонить на номер текущего звонка; alternate — продиктовал другой номер, даже неразборчиво. Не подразумевай current_line по умолчанию.",
    )
    notes: str | None = Field(
        default=None,
        description="Короткая причина/контекст звонка, если прозвучала; иначе null.",
    )


@dataclass(frozen=True)
class CallbackDeps:
    current_time: datetime


INSTRUCTIONS = """\
Из расшифровки телефонного разговора извлеки, на какую дату и время собеседник просит перезвонить.
Текущий момент (местное время собеседника): {current_time}. Считай относительные даты от него; абсолютные дату и время («в 15:00») понимай как МЕСТНЫЕ и выводи как есть, без перевода в другой часовой пояс.

- datetime_iso — абсолютные дата и время в формате ISO 8601 (ГГГГ-ММ-ДДTчч:мм:сс), ОБЯЗАТЕЛЬНО в будущем относительно
  текущего момента. Если время не названо, названо неоднозначно или уже в прошлом — верни null.
- asap — true, если просят перезвонить сейчас, поскорее, в ближайшее время, когда сможете, без конкретного времени.
  Время в этом случае подставит система: datetime_iso оставь null.
- requested — true, если к концу разговора собеседник ПРОСИТ перезвонить и просьба действует. false, если перезвонить
  не просили вовсе или собеседник ОТМЕНИЛ перезвон («отмените», «не надо звонить») и после отмены НЕ попросил снова —
  тогда верни и datetime_iso = null, даже если раньше в разговоре время звучало и было подтверждено.
- phone — номер телефона, на который просят перезвонить, если собеседник его продиктовал: переведи числительные в
  цифры и верни ТОЛЬКО цифры (например «восемь девятьсот пятьдесят три пятьсот девяносто три ноль ноль девяносто
  восемь» → 89535930098). Если ассистент прочитал номер вслух и собеседник подтвердил — бери подтверждённый вариант.
  Если собеседник ИСПРАВИЛ часть номера («последние цифры не 98, а 87») — верни ОДИН номер с учётом исправления,
  никогда не склеивай обе версии. Российский номер — это 11 цифр (первая 8 или 7): если выходит длиннее,
  перепроверь и убери задвоенные фрагменты.
  null если номер не звучал, неразборчив или destination не alternate.
- destination — последний действующий выбор номера, с учётом исправлений и отмены:
  current_line — явно выбрал «на этот номер», «на тот, с которого звоню», в том числе отказался от другого номера;
  alternate — выбрал ДРУГОЙ номер (диктовал цифры или сказал «запишите номер»), даже если цифры неразборчивы;
  unchanged — номер не выбирал и не менял, например уточнил только время. Ранее подтверждённый номер сохраняется.
  Если ассистент уже сообщил, что перезвон оформлен, оценивай изменения ПОСЛЕ этого сообщения.
  Простое чтение цифр для проверки ещё не означает, что перезвон оформлен.
  Если после другого номера попросил звонить на текущий — current_line и phone = null, не прежние цифры.
  Примеры выбора адресата:
  «Перезвоните завтра в десять» или «перезвоните поскорее» → unchanged, phone = null.
  «Перезвоните на тот номер, с которого звоню» → current_line, phone = null.
  После оформленного перезвона на 89535930098: «Лучше завтра в пять» → unchanged, phone = null.
  После оформленного перезвона на 89535930098: «Нет, на этот номер» → current_line, phone = null.
  Отмена без новой просьбы → unchanged, phone = null.
- notes — короткая причина звонка, если прозвучала; иначе null.
Бери только то, что собеседник действительно сказал; ничего не выдумывай.
"""
INSTRUCTIONS = f"{INSTRUCTIONS}\n\n{TRANSCRIPT_INJECTION_GUARD}"


callback_extract_agent = Agent(
    build_default_agent_model(),
    deps_type=CallbackDeps,
    output_type=ExtractedCallback,
    defer_model_check=True,
)


@callback_extract_agent.instructions
def build_instructions(ctx: RunContext[CallbackDeps]) -> str:
    return INSTRUCTIONS.format(current_time=ctx.deps.current_time.strftime("%Y-%m-%d %H:%M:%S"))

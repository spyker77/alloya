from src.enums.common import CurrencyEnum
from src.utils.currency import format_amount


class PaymentRequestError(Exception):
    detail: str

    def __init__(self) -> None:
        super().__init__(self.detail)


class ActiveSubscriptionExists(PaymentRequestError):
    detail = "У рабочего пространства уже есть активная подписка. Используйте смену тарифа"


class CardPaymentUnsupported(PaymentRequestError):
    detail = "Выбранный способ оплаты не поддерживает оплату картой"


class BillingPlanNotFound(PaymentRequestError):
    detail = "Тариф не найден"


class BillingPlanUnavailable(PaymentRequestError):
    detail = "Тариф недоступен"


class FreePlanPayment(PaymentRequestError):
    detail = "Бесплатный тариф не требует оплаты"


class CheckoutProviderError(PaymentRequestError):
    detail = "Не удалось создать платёж. Повторите попытку"


class PaymentSetupPending(PaymentRequestError):
    detail = "Платёж ещё создаётся. Повторите попытку через несколько секунд"


class PaymentStatusUnavailable(PaymentRequestError):
    detail = "Не удалось проверить платёж. Не платите повторно до подтверждения результата"


class PaymentOutcomePending(PaymentRequestError):
    detail = "Предыдущий платёж ещё не подтверждён. Проверьте его статус в истории операций перед новой оплатой"


class TooManyPendingWirePayments(PaymentRequestError):
    detail = (
        "Слишком много неоплаченных счетов и QR-кодов. Оплатите один из выставленных "
        "или дождитесь истечения их срока, чтобы создать новый"
    )


class LegalEntityProfileRequired(PaymentRequestError):
    detail = "Перед оплатой заполните реквизиты юридического лица"


class LegalEntityProfileIncomplete(PaymentRequestError):
    detail = "В реквизитах не хватает обязательных полей: названия, налогового номера или почты для счёта"


class InvoiceProviderError(PaymentRequestError):
    detail = "Банк не смог выставить счёт. Проверьте реквизиты и повторите попытку"


class SbpProviderError(PaymentRequestError):
    detail = "Банк не смог создать платёж через СБП. Повторите попытку"


class RubWirePlanRequired(PaymentRequestError):
    detail = "Безналичная оплата доступна только для тарифов в рублях"


class RubSbpPlanRequired(PaymentRequestError):
    detail = "Оплата через СБП доступна только для тарифов в рублях"


class TopupAmountTooLow(PaymentRequestError):
    def __init__(self, minimum_minor: int, currency: CurrencyEnum) -> None:
        self.detail = f"Минимальная сумма пополнения — {format_amount(minimum_minor, currency)}"
        super().__init__()


class TopupAmountTooHigh(PaymentRequestError):
    def __init__(self, maximum_minor: int, currency: CurrencyEnum) -> None:
        self.detail = f"Максимальная сумма пополнения — {format_amount(maximum_minor, currency)}"
        super().__init__()


class TopupSubscriptionRequired(PaymentRequestError):
    detail = "Пополнение доступно после оформления подписки"


class TrialTopupUnavailable(PaymentRequestError):
    detail = "Пополнение доступно после выбора тарифа — на пробном периоде баланс не расходуется"


class RubWireTopupRequired(PaymentRequestError):
    detail = "Пополнение по безналу доступно только в рублях"


class CardTopupUnsupported(PaymentRequestError):
    detail = "Выбранный способ оплаты не поддерживает пополнение картой"


class TopupProviderError(PaymentRequestError):
    detail = "Не удалось создать платёж для пополнения. Повторите попытку"


class SubscriptionNotCancelling(PaymentRequestError):
    detail = "Подписка не запланирована к отмене"


class NoScheduledPlanChange(PaymentRequestError):
    detail = "Смена тарифа не запланирована"


class PaidPeriodEnded(PaymentRequestError):
    detail = "Оплаченный период уже закончился — оформите подписку заново"


class RenewalPaymentPending(PaymentRequestError):
    detail = "По подписке уже выставлен счёт на продление. Дождитесь его оплаты или отмены перед сменой тарифа"


class PrepaidPeriodChange(PaymentRequestError):
    detail = "Следующий период уже оплачен. Сменить тариф можно после его начала"


class ActiveSubscriptionNotFound(PaymentRequestError):
    detail = "Активная подписка не найдена"


class SamePlanSelected(PaymentRequestError):
    detail = "Вы уже используете этот тариф"


class PlanChangeTargetUnavailable(PaymentRequestError):
    detail = "Выбранный тариф не найден или недоступен"


class InsufficientPlanChangeBalance(PaymentRequestError):
    def __init__(self, shortfall_minor: int, currency: CurrencyEnum) -> None:
        self.detail = (
            f"Недостаточно средств на балансе для смены тарифа — не хватает "
            f"{format_amount(shortfall_minor, currency)}. Пополните баланс и повторите"
        )
        super().__init__()

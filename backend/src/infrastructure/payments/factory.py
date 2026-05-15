from src.enums.billing import PaymentProviderEnum
from src.infrastructure.payments.base import CardProvider, WireProvider
from src.infrastructure.payments.bepaid import BePaidProvider
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.infrastructure.payments.tbank_business import TBankBusinessProvider
from src.infrastructure.payments.tochka_business import TochkaBusinessProvider


def create_payment_provider(provider: PaymentProviderEnum) -> CardProvider | WireProvider:
    match provider:
        case PaymentProviderEnum.CLOUDPAYMENTS:
            return CloudPaymentsProvider()
        case PaymentProviderEnum.BEPAID:
            return BePaidProvider()
        case PaymentProviderEnum.TBANK_BUSINESS:
            return TBankBusinessProvider()
        case PaymentProviderEnum.TOCHKA_BUSINESS:
            return TochkaBusinessProvider()
        case PaymentProviderEnum.BANK_TRANSFER:
            raise ValueError(f"Bank transfer is a manual flow with no provider integration: {provider}")
        case _:
            raise ValueError(f"Unknown payment provider: {provider}")

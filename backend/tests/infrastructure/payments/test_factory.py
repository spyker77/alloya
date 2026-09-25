from src.enums.billing import PaymentProviderEnum
from src.infrastructure.payments.bepaid import BePaidProvider
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.infrastructure.payments.factory import create_payment_provider


def test_factory_create_cloudpayments():
    provider = create_payment_provider(PaymentProviderEnum.CLOUDPAYMENTS)
    assert isinstance(provider, CloudPaymentsProvider)


def test_factory_create_bepaid():
    provider = create_payment_provider(PaymentProviderEnum.BEPAID)
    assert isinstance(provider, BePaidProvider)

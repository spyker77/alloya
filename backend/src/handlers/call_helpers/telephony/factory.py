from src.enums.telephony import TelephonyProviderEnum
from src.handlers.call_helpers.telephony.base import (
    TelephonyControlClient,
    TelephonyProvider,
    TelephonyWebhookAdapter,
)
from src.handlers.call_helpers.telephony.twilio_control import TwilioControlClient
from src.handlers.call_helpers.telephony.twilio_provider import TwilioProvider
from src.handlers.call_helpers.telephony.twilio_webhook import TwilioWebhookAdapter
from src.handlers.call_helpers.telephony.voximplant_control import VoximplantControlClient
from src.handlers.call_helpers.telephony.voximplant_provider import VoximplantProvider
from src.handlers.call_helpers.telephony.voximplant_webhook import VoximplantWebhookAdapter


def create_telephony_provider(provider: TelephonyProviderEnum) -> TelephonyProvider:
    match provider:
        case TelephonyProviderEnum.TWILIO:
            return TwilioProvider()
        case TelephonyProviderEnum.VOXIMPLANT:
            return VoximplantProvider()


def create_telephony_control(provider: TelephonyProviderEnum) -> TelephonyControlClient:
    match provider:
        case TelephonyProviderEnum.TWILIO:
            return TwilioControlClient()
        case TelephonyProviderEnum.VOXIMPLANT:
            return VoximplantControlClient()


def create_telephony_webhook_adapter(provider: TelephonyProviderEnum) -> TelephonyWebhookAdapter:
    """Return the inbound-HTTP-webhook adapter for ``provider``.

    Mirror of ``create_telephony_provider`` but for the HTTP side. Route
    handlers in ``api/webhooks.py`` go through this so they stay agnostic
    of which provider's contract they're serving.
    """
    match provider:
        case TelephonyProviderEnum.TWILIO:
            return TwilioWebhookAdapter()
        case TelephonyProviderEnum.VOXIMPLANT:
            return VoximplantWebhookAdapter()

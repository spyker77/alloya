from src.enums.telephony import TelephonyProviderEnum
from src.handlers.call_helpers.telephony.base import (
    TelephonyControlClient,
    TelephonyProvider,
    TelephonyWebhookAdapter,
)
from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient
from src.handlers.call_helpers.telephony.livekit_provider import LiveKitProvider
from src.handlers.call_helpers.telephony.livekit_webhook import LiveKitWebhookAdapter
from src.handlers.call_helpers.telephony.voximplant_control import VoximplantControlClient
from src.handlers.call_helpers.telephony.voximplant_provider import VoximplantProvider
from src.handlers.call_helpers.telephony.voximplant_webhook import VoximplantWebhookAdapter


def create_telephony_provider(provider: TelephonyProviderEnum) -> TelephonyProvider:
    match provider:
        case TelephonyProviderEnum.VOXIMPLANT:
            return VoximplantProvider()
        case TelephonyProviderEnum.LIVEKIT:
            return LiveKitProvider()
        case _:
            raise ValueError(f"No telephony provider implementation for {provider!r}")


def create_telephony_control(provider: TelephonyProviderEnum) -> TelephonyControlClient:
    match provider:
        case TelephonyProviderEnum.VOXIMPLANT:
            return VoximplantControlClient()
        case TelephonyProviderEnum.LIVEKIT:
            return LiveKitControlClient()
        case _:
            raise ValueError(f"No telephony control client for {provider!r}")


def create_telephony_webhook_adapter(provider: TelephonyProviderEnum) -> TelephonyWebhookAdapter:
    match provider:
        case TelephonyProviderEnum.VOXIMPLANT:
            return VoximplantWebhookAdapter()
        case TelephonyProviderEnum.LIVEKIT:
            return LiveKitWebhookAdapter()
        case _:
            raise ValueError(f"No telephony webhook adapter for {provider!r}")

from fastapi import FastAPI

from src.handlers.call_helpers.telephony import livekit_bridge, livekit_dispatcher

PRODUCT_START_EVENT = livekit_bridge.start_event


class UnprocessedCallerAudio:
    def process_with_voice(self, pcm8k: bytes) -> tuple[bytes, list[bool]]:
        return pcm8k, []


def start_event_without_a_voice_source(stream_id: str) -> dict:
    return {**PRODUCT_START_EVENT(stream_id), "voice_events": False}


def create_provider_turns_app() -> FastAPI:
    livekit_bridge.start_event = start_event_without_a_voice_source
    return livekit_dispatcher.create_app()


def create_provider_raw_app() -> FastAPI:
    livekit_bridge.build_noise_suppressor = UnprocessedCallerAudio
    return create_provider_turns_app()

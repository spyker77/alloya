import base64

from tests.handlers._replay import _lifecycle_audio, _lifecycle_event


async def deliver_native_audio(leg, monkeypatch, response_id, pcm):
    event = _lifecycle_audio(response_id)
    event["delta"] = base64.b64encode(pcm).decode()
    if leg.name != "telephony":
        await _lifecycle_event(leg, event)
        return pcm

    normalize = leg.h._normalize_conversation_event
    converted = []

    async def capture(message):
        result = await normalize(message)
        converted.append(base64.b64decode(result["delta"]))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(leg.h, "_normalize_conversation_event", capture)
        await _lifecycle_event(leg, event)

    assert len(converted) == 1
    assert len(converted[0]) == len(pcm) // 6
    return converted[0]

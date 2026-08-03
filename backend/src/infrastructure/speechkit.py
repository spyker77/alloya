import base64

import httpx2
import orjson

from src.config import CONFIG

TTS_TIMEOUT_SECONDS = 8.0


async def synthesize_speech(text: str, voice: str, role: str, sample_rate: int | None = None) -> bytes:
    # sample_rate set → raw LINEAR16 PCM at that rate (for injecting straight into a live call); else an MP3 container.
    headers = {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}", "x-folder-id": CONFIG.YANDEX_FOLDER_ID}
    output_spec = (
        {"rawAudio": {"audioEncoding": "LINEAR16_PCM", "sampleRateHertz": sample_rate}}
        if sample_rate is not None
        else {"containerAudio": {"containerAudioType": "MP3"}}
    )
    body = {
        "text": text,
        "outputAudioSpec": output_spec,
        "hints": [{"voice": voice}, {"role": role}],
        "loudnessNormalizationType": "LUFS",
        "unsafeMode": True,
    }
    audio = bytearray()
    async with httpx2.AsyncClient(timeout=TTS_TIMEOUT_SECONDS) as client:
        resp = await client.post(CONFIG.SPEECHKIT_TTS_URL, headers=headers, content=orjson.dumps(body))
        if resp.is_error:
            raise RuntimeError(f"SpeechKit HTTP {resp.status_code}: {resp.text[:300]}")
        for line in resp.text.splitlines():
            if not line.strip():
                continue
            event = orjson.loads(line)
            # tts/v3 streams NDJSON; a mid-stream failure arrives as an in-band error frame under an
            # already-sent HTTP 200 — raise so callers see a failure, not a silently-truncated clip.
            if "error" in event:
                raise RuntimeError(f"SpeechKit synthesis error: {event['error']}")
            chunk = event.get("result", {}).get("audioChunk", {}).get("data")
            if chunk:
                audio.extend(base64.b64decode(chunk))
    if not audio:
        raise RuntimeError("SpeechKit returned no audio")
    return bytes(audio)

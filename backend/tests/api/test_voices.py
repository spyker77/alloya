from unittest.mock import AsyncMock

from src.enums.assistant import YandexAmpluaEnum, YandexVoiceEnum
from src.services.voice_preview import MAX_PREVIEW_CHARS, SAMPLE_PHRASE


async def test_voice_sample_returns_audio(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr("src.api.voices.synthesize_preview", AsyncMock(return_value=b"ID3_MP3_BYTES"))
    r = await test_client.get(
        f"/voices/samples/{YandexVoiceEnum.MARINA.value}/{YandexAmpluaEnum.FRIENDLY.value}",
        headers=auth_headers,
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mpeg"
    assert r.content == b"ID3_MP3_BYTES"


async def test_voice_sample_passes_custom_text(test_client, auth_headers, monkeypatch):
    synth = AsyncMock(return_value=b"MP3")
    monkeypatch.setattr("src.api.voices.synthesize_preview", synth)

    r = await test_client.get(
        "/voices/samples/marina/neutral",
        params={"text": "Здравствуйте, доктор"},
        headers=auth_headers,
    )

    assert r.status_code == 200
    assert synth.await_args.args[3] == "Здравствуйте, доктор"  # (workspace_id, voice, amplua, text)


async def test_voice_sample_defaults_to_greeting_when_text_omitted(test_client, auth_headers, monkeypatch):
    synth = AsyncMock(return_value=b"MP3")
    monkeypatch.setattr("src.api.voices.synthesize_preview", synth)

    r = await test_client.get("/voices/samples/marina/neutral", headers=auth_headers)

    assert r.status_code == 200
    assert synth.await_args.args[3] == SAMPLE_PHRASE


async def test_voice_sample_rejects_overlong_text(test_client, auth_headers):
    r = await test_client.get(
        "/voices/samples/marina/neutral",
        params={"text": "а" * (MAX_PREVIEW_CHARS + 1)},
        headers=auth_headers,
    )
    assert r.status_code == 422


async def test_voice_sample_rejects_empty_text(test_client, auth_headers):
    r = await test_client.get("/voices/samples/marina/neutral", params={"text": ""}, headers=auth_headers)
    assert r.status_code == 422


async def test_voice_sample_synthesis_failure_is_502(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr("src.api.voices.synthesize_preview", AsyncMock(return_value=None))
    r = await test_client.get("/voices/samples/marina/neutral", headers=auth_headers)
    assert r.status_code == 502


async def test_voice_sample_rejects_incompatible_amplua(test_client, auth_headers):
    r = await test_client.get("/voices/samples/marina/strict", headers=auth_headers)
    assert r.status_code == 400


async def test_voice_sample_invalid_voice_is_422(test_client, auth_headers):
    r = await test_client.get("/voices/samples/notavoice/neutral", headers=auth_headers)
    assert r.status_code == 422


async def test_voice_sample_requires_auth(test_client):
    r = await test_client.get("/voices/samples/marina/neutral")
    assert r.status_code in (401, 403)

from pathlib import Path
from uuid import uuid4

import httpx2

from src.config import CONFIG
from src.infrastructure.storage import (
    RECORDING_PREFIX,
    delete_file,
    get_file,
    get_file_url,
    get_storage,
    init_storage,
    recording_storage_key,
    save_file,
)


async def test_init_storage_applies_recording_lifecycle():
    await init_storage()

    async with get_storage() as storage:
        config = await storage.get_bucket_lifecycle_configuration(Bucket=CONFIG.STORAGE_BUCKET)

    rules = {rule["ID"]: rule for rule in config.get("Rules", [])}
    assert "DeleteOldRecordings" in rules
    assert rules["DeleteOldRecordings"]["Status"] == "Enabled"
    assert rules["DeleteOldRecordings"]["Expiration"]["Days"] == CONFIG.RETENTION_CALL_DAYS
    assert rules["DeleteOldRecordings"]["Filter"] == {"Prefix": RECORDING_PREFIX}


def test_recording_keys_live_under_the_lifecycle_prefix():
    call_id = uuid4()
    assert recording_storage_key(call_id) == f"recordings/{call_id}.mp3"


async def test_save_and_get_file():
    key = f"{uuid4()}.mp3"
    test_audio_path = Path(__file__).parent.parent / "test-audio.mp3"
    audio_data = test_audio_path.read_bytes()

    # Save file.
    result_key = await save_file(key, audio_data, content_type="audio/mpeg")
    assert result_key == key

    # Get file.
    retrieved = await get_file(key)
    assert retrieved is not None
    assert retrieved == audio_data


async def test_get_file_not_found():
    key = f"{uuid4()}.mp3"

    result = await get_file(key)

    assert result is None


async def test_get_file_url():
    key = f"{uuid4()}.mp3"
    test_audio_path = Path(__file__).parent.parent / "test-audio.mp3"
    audio_data = test_audio_path.read_bytes()

    # Save file first.
    await save_file(key, audio_data, content_type="audio/mpeg")

    # Get URL.
    url = await get_file_url(key, expires_in=3600)

    assert url is not None
    assert key in url
    assert "X-Amz-Signature" in url or "Signature" in url  # presigned URL contains signature


async def test_get_file_url_not_found():
    key = f"{uuid4()}.mp3"

    url = await get_file_url(key, expires_in=3600)

    assert url is None


async def test_delete_file():
    key = f"{uuid4()}.mp3"
    test_audio_path = Path(__file__).parent.parent / "test-audio.mp3"
    audio_data = test_audio_path.read_bytes()

    # Save file first.
    await save_file(key, audio_data, content_type="audio/mpeg")

    # Delete file.
    result = await delete_file(key)
    assert result is True

    # Verify it's deleted.
    retrieved = await get_file(key)
    assert retrieved is None


async def test_delete_file_not_found():
    key = f"{uuid4()}.mp3"

    # Deleting non-existent file should return True (S3 delete is idempotent).
    result = await delete_file(key)

    # S3 delete doesn't return error for non-existent keys.
    assert result is True


async def test_get_file_url_with_custom_expiry():
    key = f"{uuid4()}.mp3"
    test_audio_path = Path(__file__).parent.parent / "test-audio.mp3"
    audio_data = test_audio_path.read_bytes()

    # Save file first.
    await save_file(key, audio_data, content_type="audio/mpeg")

    # Get URL with custom expiry.
    url = await get_file_url(key, expires_in=7200)

    assert url is not None
    assert key in url


async def test_get_file_url_is_direct_and_fetchable():
    key = f"{uuid4()}.mp3"
    audio_data = (Path(__file__).parent.parent / "test-audio.mp3").read_bytes()
    await save_file(key, audio_data, content_type="audio/mpeg")

    url = await get_file_url(key, expires_in=3600)

    assert url is not None
    assert url.startswith(CONFIG.STORAGE_ENDPOINT), f"Expected a direct URL on the storage host: {url}"
    assert not url.startswith("/storage/"), f"No same-origin proxy path expected: {url}"

    # The presigned signature must validate against the real endpoint (proves the host is intact).
    async with httpx2.AsyncClient() as client:
        response = await client.get(url)
    assert response.status_code == 200, response.text
    assert response.content == audio_data


async def test_get_file_url_signs_against_public_endpoint(monkeypatch):
    public = "https://storage.example.com"
    monkeypatch.setattr(CONFIG, "STORAGE_PUBLIC_ENDPOINT", public)
    key = f"{uuid4()}.mp3"
    audio_data = (Path(__file__).parent.parent / "test-audio.mp3").read_bytes()
    await save_file(key, audio_data, content_type="audio/mpeg")  # write goes to the internal endpoint

    url = await get_file_url(key, expires_in=3600)

    assert url is not None
    assert url.startswith(public), f"Presigned URL must use STORAGE_PUBLIC_ENDPOINT: {url}"
    assert CONFIG.STORAGE_ENDPOINT not in url, f"Internal endpoint must not leak into the URL: {url}"
    assert key in url and ("X-Amz-Signature" in url or "Signature" in url)

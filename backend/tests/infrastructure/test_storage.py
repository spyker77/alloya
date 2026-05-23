from pathlib import Path
from uuid import uuid4

from src.config import CONFIG
from src.infrastructure.storage import (
    delete_file,
    get_file,
    get_file_url,
    get_storage,
    init_storage,
    make_absolute_url,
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


async def test_get_file_url_returns_relative_path():
    key = f"{uuid4()}.mp3"
    test_audio_path = Path(__file__).parent.parent / "test-audio.mp3"
    audio_data = test_audio_path.read_bytes()
    await save_file(key, audio_data, content_type="audio/mpeg")

    url = await get_file_url(key, expires_in=3600)

    assert url is not None
    assert url.startswith("/storage/"), f"Expected relative /storage/ path, got: {url}"
    assert not url.startswith("http"), f"URL must be relative, not absolute: {url}"


def test_make_absolute_url():
    relative = "/storage/alloya/test.mp3?X-Amz-Signature=abc123"
    absolute = make_absolute_url(relative)

    assert absolute.startswith(
        f"http://{CONFIG.DOMAIN}" if CONFIG.DOMAIN == "localhost" else f"https://{CONFIG.DOMAIN}"
    )
    assert absolute.endswith(relative)
    assert "X-Amz-Signature=abc123" in absolute

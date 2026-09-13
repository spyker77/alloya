import asyncio
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import botocore.auth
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
from src.utils.time_utils import utcnow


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
    assert "X-Amz-Signature" in url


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
    assert dict(parse_qsl(urlsplit(url).query))["X-Amz-Expires"] == "7200"


async def test_get_file_url_is_direct_and_fetchable():
    key = f"{uuid4()}.mp3"
    audio_data = (Path(__file__).parent.parent / "test-audio.mp3").read_bytes()
    await save_file(key, audio_data, content_type="audio/mpeg")

    url = await get_file_url(key, expires_in=3600)

    assert url is not None
    assert url.startswith(CONFIG.STORAGE_ENDPOINT)
    assert not url.startswith("/storage/")

    # The presigned signature must validate against the real endpoint (proves the host is intact).
    async with httpx2.AsyncClient() as client:
        response = await client.get(url)
    assert response.status_code == 200
    assert response.content == audio_data


async def test_get_file_url_signs_against_public_endpoint(monkeypatch):
    public = "https://storage.example.com"
    monkeypatch.setattr(CONFIG, "STORAGE_PUBLIC_ENDPOINT", public)
    key = f"{uuid4()}.mp3"
    audio_data = (Path(__file__).parent.parent / "test-audio.mp3").read_bytes()
    await save_file(key, audio_data, content_type="audio/mpeg")  # write goes to the internal endpoint

    url = await get_file_url(key, expires_in=3600)

    assert url is not None
    assert url.startswith(public)
    assert CONFIG.STORAGE_ENDPOINT not in url
    assert key in url and "X-Amz-Signature" in url


async def test_presigned_recordings_enforce_signature_expiry_and_method(monkeypatch):
    key = recording_storage_key(uuid4())
    data = b"private recording"
    await save_file(key, data, "audio/mpeg")
    url = await get_file_url(key)
    assert url is not None
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    assert "X-Amz-Signature" in query
    query["X-Amz-Signature"] = "0" * 64
    tampered = urlunsplit(parts._replace(query=urlencode(query)))
    unsigned = urlunsplit(parts._replace(query=""))

    expired_at = utcnow() - timedelta(minutes=2)
    with monkeypatch.context() as patch:
        patch.setattr(botocore.auth, "get_current_datetime", lambda: expired_at)
        expired = await get_file_url(key, expires_in=60)
    assert expired is not None

    async with httpx2.AsyncClient() as client:
        response = await client.get(url)
        assert response.status_code == 200
        assert response.content == data
        for rejected in (unsigned, tampered, expired):
            response = await client.get(rejected)
            assert response.status_code == 403, response.text
        response = await client.put(url, content=b"unauthorized replacement")
        assert response.status_code == 403
    assert await get_file(key) == data


async def test_recording_seek_returns_exact_ranges_and_content_type():
    key = recording_storage_key(uuid4())
    data = (Path(__file__).parent.parent / "test-audio.mp3").read_bytes()
    await save_file(key, data, "audio/mpeg")
    url = await get_file_url(key)
    assert url is not None
    ranges = (("bytes=0-15", 0, 15), ("bytes=-17", len(data) - 17, len(data) - 1), ("bytes=33-", 33, len(data) - 1))
    async with httpx2.AsyncClient() as client:
        for value, start, end in ranges:
            response = await client.get(url, headers={"Range": value})
            assert response.status_code == 206
            assert response.headers["Content-Type"] == "audio/mpeg"
            assert response.headers["Content-Range"] == f"bytes {start}-{end}/{len(data)}"
            assert response.content == data[start : end + 1]
        response = await client.get(url, headers={"Range": f"bytes={len(data)}-"})
        assert response.status_code == 416


async def test_object_replacement_and_deletion_preserve_keys_and_metadata():
    for data in (b"", b"source document"):
        key = f"knowledge/{uuid4()}/Прайс + условия.pdf"
        await save_file(key, data, "application/pdf")
        assert await get_file(key) == data
        async with get_storage() as storage:
            head = await storage.head_object(Bucket=CONFIG.STORAGE_BUCKET, Key=key)
        assert head["ContentLength"] == len(data)
        assert head["ContentType"] == "application/pdf"
        await save_file(key, b"updated", "text/plain")
        assert await get_file(key) == b"updated"
        url = await get_file_url(key)
        assert url is not None
        async with httpx2.AsyncClient() as client:
            response = await client.get(url)
            assert response.status_code == 200
            assert response.content == b"updated"
            assert response.headers["Content-Type"] == "text/plain"
            assert await delete_file(key)
            response = await client.get(url)
            assert response.status_code == 404
        assert await get_file(key) is None
        assert await delete_file(key)


async def test_concurrent_recordings_keep_their_own_bytes():
    async def roundtrip(index: int):
        key = recording_storage_key(uuid4())
        data = bytes([index]) * 8192
        await save_file(key, data, "audio/mpeg")
        assert await get_file(key) == data
        assert await delete_file(key)
        assert await get_file(key) is None

    await asyncio.gather(*(roundtrip(index) for index in range(16)))

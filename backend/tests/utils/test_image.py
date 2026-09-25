import io

import pytest
from PIL import Image

from src.utils.image import AVATAR_TARGET_SIZE, normalize_avatar


def _png(size: tuple[int, int], color: tuple[int, int, int] = (180, 80, 40), mode: str = "RGB") -> bytes:
    buf = io.BytesIO()
    img = Image.new(mode, size, color) if mode == "RGB" else Image.new(mode, size, (*color, 255))
    img.save(buf, format="PNG")
    return buf.getvalue()


async def test_normalize_emits_webp_at_target_size():
    processed = await normalize_avatar(_png((200, 300)))

    with Image.open(io.BytesIO(processed)) as img:
        assert img.format == "WEBP"
        assert img.size == (AVATAR_TARGET_SIZE, AVATAR_TARGET_SIZE)


async def test_normalize_upscales_tiny_input():
    processed = await normalize_avatar(_png((32, 32)))
    with Image.open(io.BytesIO(processed)) as img:
        assert img.size == (AVATAR_TARGET_SIZE, AVATAR_TARGET_SIZE)


async def test_normalize_flattens_rgba_to_rgb():
    buf = io.BytesIO()
    Image.new("RGBA", (128, 128), (255, 0, 0, 128)).save(buf, format="PNG")

    processed = await normalize_avatar(buf.getvalue())

    with Image.open(io.BytesIO(processed)) as img:
        assert img.mode in ("RGB", "RGBX")


async def test_normalize_strips_exif_metadata():
    buf = io.BytesIO()
    img = Image.new("RGB", (128, 128), (10, 20, 30))
    exif_bytes = Image.Exif()
    exif_bytes[0x8825] = {}
    img.save(buf, format="JPEG", exif=exif_bytes.tobytes())

    processed = await normalize_avatar(buf.getvalue())

    with Image.open(io.BytesIO(processed)) as out:
        assert not dict(out.getexif())


async def test_normalize_rejects_garbage_as_value_error():
    with pytest.raises(ValueError, match="decode"):
        await normalize_avatar(b"this is not an image at all, just text")


async def test_normalize_handles_exif_orientation():
    buf = io.BytesIO()
    img = Image.new("RGB", (100, 200), (50, 50, 50))
    exif = Image.Exif()
    exif[0x0112] = 6
    img.save(buf, format="JPEG", exif=exif.tobytes())

    processed = await normalize_avatar(buf.getvalue())

    with Image.open(io.BytesIO(processed)) as out:
        assert out.size == (AVATAR_TARGET_SIZE, AVATAR_TARGET_SIZE)
        assert not dict(out.getexif())

import asyncio
import io
import logging

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

Image.MAX_IMAGE_PIXELS = 50_000_000

AVATAR_TARGET_SIZE = 512
WEBP_QUALITY = 85
AVATAR_MAX_PIXELS = 50_000_000


def _normalize_avatar_sync(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data)) as img:
        width, height = img.size
        if width * height > AVATAR_MAX_PIXELS:
            raise ValueError(f"avatar is {width}x{height}, over the {AVATAR_MAX_PIXELS} pixel budget")
        # Bake orientation into pixels so "portrait taken sideways" survives the crop.
        img = ImageOps.exif_transpose(img)

        # Flatten transparency onto white — avatars don't need alpha, and
        # black corners on a light dashboard are ugly.
        if img.mode in ("RGBA", "LA"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            alpha = img.getchannel("A")
            background.paste(img.convert("RGB"), mask=alpha)
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")

        # ``fit`` centre-crops so a 16:9 selfie doesn't get stretched.
        img = ImageOps.fit(
            img,
            (AVATAR_TARGET_SIZE, AVATAR_TARGET_SIZE),
            method=Image.Resampling.LANCZOS,
        )

        buffer = io.BytesIO()
        # method=6 is slowest/best — acceptable cost at upload time.
        img.save(buffer, format="WEBP", quality=WEBP_QUALITY, method=6)
        return buffer.getvalue()


async def normalize_avatar(data: bytes) -> bytes:
    try:
        return await asyncio.to_thread(_normalize_avatar_sync, data)
    except Exception as e:
        logger.warning(f"Avatar normalization failed: {e}")
        raise ValueError("Could not decode image") from e

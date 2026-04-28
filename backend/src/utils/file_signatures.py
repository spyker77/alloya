# Magic-byte check for user uploads — Content-Type is trivially spoofable.

_PREFIX_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    # Office Open XML (.docx/.xlsx/.pptx) files are ZIP archives.
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (
        b"PK\x03\x04",
        b"PK\x05\x06",
        b"PK\x07\x08",
    ),
}

# Plain-text MIME types have no reliable signature → always pass.
_TEXT_MIMES = {"text/plain", "text/markdown"}


def verify_signature(content_type: str, data: bytes) -> bool:
    if not data:
        return False
    if content_type in _TEXT_MIMES:
        return True

    # WebP (``RIFF…WEBP``) has a 4-byte length between the bookends.
    if content_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"

    prefixes = _PREFIX_SIGNATURES.get(content_type)
    if not prefixes:
        return False
    return any(data.startswith(p) for p in prefixes)

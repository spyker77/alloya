_ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

PREFIX_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": _ZIP_SIGNATURES,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": _ZIP_SIGNATURES,
}

TEXT_MIMES = {"text/plain", "text/markdown"}


def verify_signature(content_type: str, data: bytes) -> bool:
    if not data:
        return False
    if content_type in TEXT_MIMES:
        return True

    # WebP (``RIFF…WEBP``) has a 4-byte length between the bookends.
    if content_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"

    prefixes = PREFIX_SIGNATURES.get(content_type)
    if not prefixes:
        return False
    return any(data.startswith(p) for p in prefixes)

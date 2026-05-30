from src.utils.file_signatures import verify_signature

# Smallest valid signatures for each supported type.
PDF_HEAD = b"%PDF-1.7\nstub content"
PNG_HEAD = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG_HEAD = b"\xff\xd8\xff\xe0\x00\x10" + b"\x00" * 32
WEBP_HEAD = b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 32
DOCX_HEAD = b"PK\x03\x04" + b"\x00" * 32  # ZIP local file header


def test_pdf_accepts_valid_signature():
    assert verify_signature("application/pdf", PDF_HEAD) is True


def test_pdf_rejects_mismatched_bytes():
    assert verify_signature("application/pdf", PNG_HEAD) is False


def test_png_accepts_valid_signature():
    assert verify_signature("image/png", PNG_HEAD) is True


def test_png_rejects_jpeg_bytes():
    assert verify_signature("image/png", JPEG_HEAD) is False


def test_jpeg_accepts_all_three_soi_variants():
    # Any JPEG starts with ``\xff\xd8\xff`` then a marker byte — all are valid.
    for variant in (b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1", b"\xff\xd8\xff\xdb"):
        assert verify_signature("image/jpeg", variant + b"\x00" * 16) is True


def test_webp_requires_both_riff_and_webp_markers():
    assert verify_signature("image/webp", WEBP_HEAD) is True
    # RIFF container with something other than WEBP (e.g. WAV) must fail.
    wav_like = b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 32
    assert verify_signature("image/webp", wav_like) is False
    # Truncated RIFF header (shorter than 12 bytes) must fail.
    assert verify_signature("image/webp", b"RIFF") is False


def test_docx_accepts_zip_headers():
    # DOCX is a ZIP. All three standard ZIP record markers should pass.
    for marker in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        assert (
            verify_signature(
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                marker + b"\x00" * 32,
            )
            is True
        )


def test_xlsx_accepts_zip_headers():
    # XLSX is also a ZIP (OOXML) — it must pass the same way DOCX does (regression: was unregistered).
    for marker in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        assert (
            verify_signature(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                marker + b"\x00" * 32,
            )
            is True
        )


def test_xlsx_rejects_non_zip_bytes():
    assert (
        verify_signature(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            PDF_HEAD,
        )
        is False
    )


def test_docx_rejects_non_zip_bytes():
    assert (
        verify_signature(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            PDF_HEAD,
        )
        is False
    )


def test_text_mimes_always_pass():
    assert verify_signature("text/plain", b"Hello world") is True
    assert verify_signature("text/markdown", b"# Heading\n\nBody") is True
    # Even binary-looking content passes the signature check for text
    # MIMEs — that's by design. Content validation happens later.
    assert verify_signature("text/plain", b"\x00\x01\x02") is True


def test_empty_data_always_rejected_for_signature_bearing_types():
    for mime in (
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/webp",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ):
        assert verify_signature(mime, b"") is False


def test_empty_data_also_rejected_for_text_types():
    # A signature-less text upload of zero bytes isn't useful — reject it.
    assert verify_signature("text/plain", b"") is False


def test_unknown_mime_always_rejected():
    # Callers must opt in to a supported MIME — no implicit trust.
    assert verify_signature("application/zip", b"PK\x03\x04" + b"\x00" * 16) is False
    assert verify_signature("application/octet-stream", PDF_HEAD) is False

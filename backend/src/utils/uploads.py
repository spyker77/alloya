import re
from pathlib import PurePosixPath

from fastapi import HTTPException, UploadFile, status

from src.utils.file_signatures import verify_signature

_UNSAFE_FILENAME_CHARS = re.compile(r"[^\w.\- ]", re.UNICODE)


def sanitize_filename(name: str, fallback: str = "document") -> str:
    # Strip path components (traversal) + restrict to a safe char set before it reaches a storage key.
    base = PurePosixPath(name.replace("\\", "/")).name
    cleaned = _UNSAFE_FILENAME_CHARS.sub("_", base).strip(" .")
    return cleaned[:200] or fallback


def _resolve_content_type(browser_mime: str | None, filename: str | None, allowed: dict[str, str]) -> str | None:
    # Prefer the browser-supplied MIME, fall back to the file extension.
    if browser_mime in allowed.values():
        return browser_mime
    if filename and "." in filename:
        return allowed.get(f".{filename.rsplit('.', 1)[-1].lower()}")
    return None


async def read_validated_upload(
    file: UploadFile,
    allowed: dict[str, str],
    max_size: int,
    type_label: str | None = None,
) -> tuple[bytes, str]:
    content_type = _resolve_content_type(file.content_type, file.filename, allowed)
    if content_type is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Неподдерживаемый тип файла. Разрешены: {type_label or ', '.join(sorted(allowed))}",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Файл пуст")
    if len(data) > max_size:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Файл слишком большой. Максимум: {max_size // 1024 // 1024} МБ",
        )
    if not verify_signature(content_type, data):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Содержимое файла не соответствует заявленному типу.",
        )

    return data, content_type

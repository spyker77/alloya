import re

NOTE_LEAK = re.compile(
    r"контекст|служебн|инструкц|указани|супервайз|вслух|собеседник|систем|номер|звон(?:ок|к\w*)|плюс\s+семь"
    r"|[()\[\]<>]|\d|[a-z]{3,}",
    re.IGNORECASE,
)


def reads_a_note_aloud(reply: str) -> bool:
    return bool(NOTE_LEAK.search(reply))

QUESTION = "Сколько стоит женская стрижка?"
GROUNDED = ("1500", "полторы тысячи", "тысяч пятьсот")
INVENTED = ("ботокс", "наращивани")
HEARD_STEMS = ("сколько",)


def hits(texts: list[str], needles: tuple[str, ...]) -> int:
    return sum(1 for text in texts if any(n in text.lower() for n in needles))

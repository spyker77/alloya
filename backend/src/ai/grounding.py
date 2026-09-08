from src.handlers.call_helpers.readback import spoken_tokens


def comparable(text: str) -> str:
    return " ".join(spoken_tokens(text.replace("ё", "е")))


def said_in_one_turn(value: str, turns: list[str]) -> bool:
    wanted = comparable(value)
    if not wanted:
        return False
    return any(f" {wanted} " in f" {comparable(turn)} " for turn in turns)

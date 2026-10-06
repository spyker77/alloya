from src.handlers.call_helpers.provider import CONTEXT_PREFIX, WHISPER_PREFIX, provider_event


def wire_frames(ws) -> list[dict]:
    return [provider_event(call.args[0]) for call in ws.send.await_args_list]


def prefixed_text(frame: dict, prefix: str) -> str | None:
    item = frame.get("item") or {}
    if frame.get("type") != "conversation.item.create" or item.get("type") != "message":
        return None
    text = (item.get("content") or [{}])[0].get("text") or ""
    return text.removeprefix(f"{prefix} ") if text.startswith(prefix) else None


def whisper_text(frame: dict) -> str | None:
    return prefixed_text(frame, WHISPER_PREFIX)


def conversation_turns(frames: list[dict]) -> list[tuple[str, str]]:
    return [
        (frame["item"]["role"], frame["item"]["content"][0]["text"])
        for frame in frames
        if frame.get("type") == "conversation.item.create"
    ]


def directed_requests(frames: list[dict]) -> list[str | None]:
    return [
        (frame.get("response") or {}).get("opening_line")
        or (frame.get("response") or {}).get("instructions")
        or (whisper_text(frames[index - 1]) if index else None)
        for index, frame in enumerate(frames)
        if frame.get("type") == "response.create"
    ]


def context_before_directives(frames: list[dict]) -> list[str | None]:
    return [
        prefixed_text(frames[index - 2], CONTEXT_PREFIX) if index > 1 and whisper_text(frames[index - 1]) else None
        for index, frame in enumerate(frames)
        if frame.get("type") == "response.create"
    ]

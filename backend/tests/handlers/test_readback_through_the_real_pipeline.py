import base64

from tests.handlers._factories import make_web_handler

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.readback import missing_readbacks
from src.handlers.call_helpers.response_output import CUT_MARKER

BOOK_ARGS = {"service_id": 42, "datetime": "2026-05-01T11:00:00", "phone": "+79991234567"}
READ_BACK = "Записываю: телефон 999 123 45 67, первое мая в 11:00. Верно?"


def _response(text: str) -> dict:
    return {"response": {"output": [{"content": [{"type": "output_audio", "transcript": text}]}], "usage": {}}}


async def _speak(handler, text: str, heard_ms: int | None = None) -> None:
    handler.turn.on_audio_delta("item-1", base64.b64encode(b"\x00" * 48000).decode())
    if heard_ms is not None:
        handler.turn.heard_ms = heard_ms
    await handler._handle_response_done(_response(text))


async def test_the_gate_reads_the_turn_the_pipeline_actually_stored():
    handler = make_web_handler()

    await _speak(handler, READ_BACK)

    stored = [m.content for m in handler.state.messages if m.speaker == SpeakerEnum.ASSISTANT]
    assert stored == [READ_BACK], "the pipeline did not store the turn the gate needs to read"
    assert handler.dispatcher._recent_speech() == READ_BACK, "the gate is not reading the pipeline's output"
    assert missing_readbacks(BOOK_ARGS, handler.dispatcher._recent_speech()) == []


async def test_a_turn_the_caller_cut_into_is_still_readable_by_the_gate():
    handler = make_web_handler()

    await _speak(handler, READ_BACK, heard_ms=100)

    stored = handler.dispatcher._recent_speech()
    assert stored.endswith(CUT_MARKER), "the interruption is not recorded"
    assert missing_readbacks(BOOK_ARGS, stored) == []


async def test_a_turn_the_caller_never_heard_does_not_count_as_a_read_back():
    handler = make_web_handler()

    await handler._handle_response_done(_response(READ_BACK))

    assert handler.dispatcher._recent_speech() == ""
    assert missing_readbacks(BOOK_ARGS, handler.dispatcher._recent_speech()) == ["phone", "datetime"]

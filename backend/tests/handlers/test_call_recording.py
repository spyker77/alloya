import asyncio

from sqlalchemy import select

from src.enums.telephony import AudioSourceEnum
from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.constants import AUDIO
from src.infrastructure.storage import get_file
from src.models.call import Call
from tests.handlers._factories import make_call_handler
from tests.handlers.call_helpers._recording_audio import CALLER_HZ, OURS_HZ, decode_channels, sine, tone_level


async def test_a_finished_call_keeps_a_stereo_recording_and_its_waveform(db_session, create_call):
    call = await create_call()
    handler = make_call_handler(call_id=str(call.id), call=call)
    handler.recorder = CallRecorder()
    handler.recorder.start()
    handler.recorder.enqueue(AudioSourceEnum.CALLER, sine(0.6, CALLER_HZ, 12000))
    handler.recorder.enqueue(AudioSourceEnum.ASSISTANT, sine(0.6, OURS_HZ, 12000))
    await asyncio.sleep(0.7)

    await handler._save_recording()

    saved = (
        await db_session.execute(select(Call).where(Call.id == call.id).execution_options(populate_existing=True))
    ).scalar_one()
    left, right = decode_channels(await get_file(saved.recording_key))
    assert saved.recording_key == f"recordings/{call.id}.mp3"
    assert len(saved.recording_peaks) == AUDIO.WAVEFORM_PEAKS
    assert saved.recording_duration >= 0.6
    assert tone_level(left, CALLER_HZ) > 30 * tone_level(left, OURS_HZ)
    assert tone_level(right, OURS_HZ) > 30 * tone_level(right, CALLER_HZ)

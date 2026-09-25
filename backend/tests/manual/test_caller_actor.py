import io
import wave

from tests.manual._caller_actor import CORPUS, Actor, Line, clip_seconds, lines, source_args


def test_a_mid_script_direction_starts_a_new_line_with_that_style():
    actor = Actor("goodbye", "Aoede", "cheerful", "Спасибо, до свидания! [excited] Ой, стойте, ещё вопрос!")

    assert lines(actor) == [
        Line("Спасибо, до свидания!", "cheerful"),
        Line("Ой, стойте, ещё вопрос!", "cheerful; excited"),
    ]


def test_a_leading_direction_styles_the_whole_line():
    assert lines(Actor("angry", "Fenrir", "furious", "[shouting] Да вы там все!")) == [
        Line("Да вы там все!", "furious; shouting")
    ]


def test_a_pause_becomes_an_inline_tag_inside_one_line():
    assert lines(Actor("hesitant", "Kore", "calm", "Мы занимаемся… [pause] …ремонтом.")) == [
        Line("Мы занимаемся… <long pause> …ремонтом.", "calm")
    ]


def test_no_corpus_script_leaks_a_bracket_direction_into_the_transcript():
    for actor in CORPUS:
        for line in lines(actor):
            assert "[" not in line.text
            assert "]" not in line.text


def test_source_args_follow_the_mime_type():
    assert source_args("audio/L16;codec=pcm;rate=24000") == ["-f", "s16le", "-ar", "24000", "-ac", "1"]
    assert source_args("audio/wav") == []


def test_clip_seconds_reads_raw_pcm_and_wav():
    assert clip_seconds(b"\0" * 48000, "audio/L16;codec=pcm;rate=24000") == 1.0
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(24000)
        clip.writeframes(b"\0" * 12000)

    assert clip_seconds(buffer.getvalue(), "audio/wav") == 0.25

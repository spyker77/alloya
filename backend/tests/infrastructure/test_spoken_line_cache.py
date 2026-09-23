from src.infrastructure.speechkit import SpeechWord, SpokenLineCache, SpokenLineKey, SynthesizedSpeech, join_speech


def key(text: str, rate: int = 24000) -> SpokenLineKey:
    return SpokenLineKey(text, "alena", "neutral", rate)


def test_a_cached_line_comes_back_only_for_the_same_text_voice_role_and_rate():
    cache = SpokenLineCache(1024)
    speech = SynthesizedSpeech(b"\x00" * 100, ())

    cache.put(key("Секунду, уточняю."), speech)

    assert cache.get(key("Секунду, уточняю.")) is speech
    assert cache.get(key("Секунду, уточняю.", 8000)) is None
    assert cache.get(SpokenLineKey("Секунду, уточняю.", "filipp", "neutral", 24000)) is None
    assert cache.get(SpokenLineKey("Секунду, уточняю.", "alena", "friendly", 24000)) is None


def test_the_budget_evicts_the_least_recently_used_line_first():
    cache = SpokenLineCache(250)
    first, second, third = (SynthesizedSpeech(bytes([n]) * 100, ()) for n in range(3))

    cache.put(key("a"), first)
    cache.put(key("b"), second)
    assert cache.get(key("a")) is first
    cache.put(key("c"), third)

    assert cache.get(key("b")) is None
    assert cache.get(key("a")) is first
    assert cache.get(key("c")) is third
    assert cache.size_bytes == 200


def test_a_line_larger_than_the_budget_is_not_kept():
    cache = SpokenLineCache(50)

    cache.put(key("a"), SynthesizedSpeech(b"\x00" * 100, ()))

    assert cache.get(key("a")) is None
    assert cache.size_bytes == 0


def test_replacing_a_line_keeps_the_byte_count_honest():
    cache = SpokenLineCache(1000)

    cache.put(key("a"), SynthesizedSpeech(b"\x00" * 100, ()))
    cache.put(key("a"), SynthesizedSpeech(b"\x00" * 300, ()))

    assert cache.size_bytes == 300
    cache.clear()
    assert cache.size_bytes == 0
    assert cache.get(key("a")) is None


def test_joined_speech_keeps_both_clips_with_a_gap_and_offsets_the_second_words():
    first = SynthesizedSpeech(b"\x01\x01" * 2400, (SpeechWord("раз", 0, 100),))
    second = SynthesizedSpeech(b"\x02\x02" * 2400, (SpeechWord("два", 0, 100),))

    joined = join_speech(first, second, 24000, 200)

    assert joined.data[: len(first.data)] == first.data
    assert joined.data[len(first.data) : len(first.data) + 9600] == bytes(9600)
    assert joined.data[len(first.data) + 9600 :] == second.data
    assert [word.text for word in joined.words] == ["раз", "два"]
    assert joined.words[1].start_ms == 100 + 200
    assert joined.words[1].end_ms == 200 + 200

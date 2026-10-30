from src.infrastructure.speechkit import SpokenLineCache, SpokenLineKey, SynthesizedSpeech


def key(text: str, rate: int = 24000) -> SpokenLineKey:
    return SpokenLineKey(text, "irina", "neutral", rate)


def test_a_cached_line_comes_back_only_for_the_same_text_voice_role_and_rate():
    cache = SpokenLineCache(1024)
    speech = SynthesizedSpeech(b"\x00" * 100, ())

    cache.put(key("Секунду, уточняю."), speech)

    assert cache.get(key("Секунду, уточняю.")) is speech
    assert cache.get(key("Секунду, уточняю.", 8000)) is None
    assert cache.get(SpokenLineKey("Секунду, уточняю.", "filipp", "neutral", 24000)) is None
    assert cache.get(SpokenLineKey("Секунду, уточняю.", "irina", "friendly", 24000)) is None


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

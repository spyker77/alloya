import time


async def test_event_dispatcher_register_and_dispatch(event_dispatcher):
    called_with = []

    async def handler(data):
        called_with.append(data)

    event_dispatcher.register("test_event", handler)
    result = await event_dispatcher.dispatch("test_event", {"key": "value"})

    assert result is True
    assert called_with == [{"key": "value"}]


async def test_event_dispatcher_unregistered_returns_false(event_dispatcher):
    result = await event_dispatcher.dispatch("unknown_event", {})

    assert result is False


async def test_observer_fires_before_handler(event_dispatcher):
    call_order = []

    async def observer(event_type, data, mono_now):
        call_order.append(("observer", event_type, mono_now))

    async def handler(data, **kwargs):
        call_order.append(("handler",))

    event_dispatcher.add_observer(observer)
    event_dispatcher.register("test_event", handler)

    before = time.monotonic()
    await event_dispatcher.dispatch("test_event", {"key": "value"})

    assert len(call_order) == 2
    assert call_order[0][0] == "observer"
    assert call_order[1][0] == "handler"
    assert call_order[0][2] >= before


async def test_multiple_observers_all_fire(event_dispatcher):
    results = []

    async def obs1(event_type, data, mono_now):
        results.append("obs1")

    async def obs2(event_type, data, mono_now):
        results.append("obs2")

    event_dispatcher.add_observer(obs1)
    event_dispatcher.add_observer(obs2)

    await event_dispatcher.dispatch("any_event", {})

    assert results == ["obs1", "obs2"]


async def test_observer_receives_event_type_and_data(event_dispatcher):
    captured = []

    async def observer(event_type, data, mono_now):
        captured.append((event_type, data))

    event_dispatcher.add_observer(observer)
    await event_dispatcher.dispatch("my_event", {"payload": 42})

    assert captured[0] == ("my_event", {"payload": 42})


async def test_observer_fires_even_without_handler(event_dispatcher):
    observed = []

    async def observer(event_type, data, mono_now):
        observed.append(event_type)

    event_dispatcher.add_observer(observer)
    result = await event_dispatcher.dispatch("unregistered_event", {})

    assert result is False
    assert observed == ["unregistered_event"]

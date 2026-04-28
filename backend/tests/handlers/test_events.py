import time

import pytest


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


@pytest.mark.parametrize(
    "response_data,expected_result",
    [
        ({"type": "response.done", "content": "Hello"}, True),
        ({"type": "unknown.event"}, False),
        ({"content": "no_type_key"}, False),
    ],
)
async def test_openai_dispatcher_event_routing(openai_dispatcher, response_data, expected_result):
    async def handler(data):
        pass

    openai_dispatcher.register("response.done", handler)
    result = await openai_dispatcher.dispatch_openai_event(response_data)

    assert result == expected_result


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
    assert call_order[0][2] >= before  # mono_now is a valid timestamp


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

    assert result is False  # no handler matched
    assert observed == ["unregistered_event"]  # but observer still fired

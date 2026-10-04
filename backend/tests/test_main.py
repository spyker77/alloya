import pytest
from pydantic.json_schema import models_json_schema

from src.main import app, verify_voice_model
from src.schemas.live_events import live_event_models


def test_the_shipped_voice_model_passes_boot_validation():
    verify_voice_model()


@pytest.mark.parametrize("model", ["unknown", "gpt-6-sol", "speech-realtime-max-tts-live"])
def test_voice_boot_requires_a_registered_yandex_chat_model(monkeypatch, model):
    monkeypatch.setattr("src.main.VOICE_ANSWER_MODEL", model)
    with pytest.raises(RuntimeError, match="Yandex chat"):
        verify_voice_model()


def test_every_live_socket_event_is_published_in_the_api_contract():
    components = app.openapi()["components"]["schemas"]

    assert [model.__name__ for model in live_event_models() if model.__name__ not in components] == []


def test_a_published_live_event_names_its_type_as_a_constant():
    components = app.openapi()["components"]["schemas"]

    assert [
        model.__name__
        for model in live_event_models()
        if "const" not in components[model.__name__]["properties"]["type"]
    ] == []


def _shape(definition: dict) -> tuple[frozenset[str], tuple[str, ...]]:
    return frozenset(definition.get("properties", {})), tuple(definition.get("enum", ()))


def test_a_live_event_schema_never_shadows_a_different_rest_schema_of_the_same_name():
    _, definitions = models_json_schema(
        [(model, "serialization") for model in live_event_models()],
        ref_template="#/components/schemas/{model}",
    )
    components = app.openapi()["components"]["schemas"]

    assert [
        name for name, definition in definitions["$defs"].items() if _shape(components[name]) != _shape(definition)
    ] == []

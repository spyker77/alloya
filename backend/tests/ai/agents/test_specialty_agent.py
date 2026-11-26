from unittest.mock import AsyncMock, patch

import orjson
from openai.types.chat import ChatCompletion

from src.ai.agents.specialty_agent import SPECIALTY_CHARS, DerivedSpecialty, derive_specialty, specialty_agent
from src.ai.models import SPECIALTY_MODEL
from src.infrastructure.generation import generation_model_name

CONFIGURED_MODEL = specialty_agent.model


async def test_configured_specialty_model_returns_its_scope_through_the_provider_contract():
    requests = []
    scope = "Ошибки входа и настройка приложения"

    async def respond(**request):
        requests.append(request)
        return ChatCompletion.model_validate(
            {
                "id": "chatcmpl-specialty",
                "object": "chat.completion",
                "created": 0,
                "model": request["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call-specialty",
                                    "type": "function",
                                    "function": {
                                        "name": request["tools"][0]["function"]["name"],
                                        "arguments": orjson.dumps({"specialty": scope}).decode(),
                                    },
                                }
                            ],
                        },
                    }
                ],
            }
        )

    with (
        specialty_agent.override(model=CONFIGURED_MODEL),
        patch.object(CONFIGURED_MODEL.client.chat.completions, "create", respond),
    ):
        result = await derive_specialty("Помогай при ошибках входа и настройке приложения. Не продавай тарифы.")

    assert result == scope
    assert len(requests) == 1
    assert requests[0]["model"] == generation_model_name(SPECIALTY_MODEL)
    assert requests[0]["reasoning_effort"] == "none"
    assert requests[0]["tools"][0]["function"]["parameters"]["required"] == ["specialty"]


async def test_empty_prompt_derives_nothing():
    assert await derive_specialty(None) is None
    assert await derive_specialty("   ") is None


async def test_derived_specialty_is_bounded_and_whitespace_normalised():
    long_zone = "запись на приём " * 200
    with patch("src.ai.agents.specialty_agent.specialty_agent.run", new=AsyncMock()) as run:
        run.return_value.output = DerivedSpecialty(specialty=f"  {long_zone}  ")
        specialty = await derive_specialty("Ты — администратор.")
    assert len(specialty) <= SPECIALTY_CHARS
    assert "  " not in specialty


async def test_a_failed_derivation_never_blocks_the_save():
    with patch("src.ai.agents.specialty_agent.specialty_agent.run", new=AsyncMock(side_effect=RuntimeError("down"))):
        assert await derive_specialty("Ты — администратор салона.") is None


async def test_the_bound_never_cuts_mid_word():
    with patch("src.ai.agents.specialty_agent.specialty_agent.run", new=AsyncMock()) as run:
        run.return_value.output = DerivedSpecialty(specialty="запись " * 200)
        specialty = await derive_specialty("Ты — администратор.")
    assert len(specialty) <= SPECIALTY_CHARS
    assert specialty.endswith("запись")

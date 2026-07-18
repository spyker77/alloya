import io
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy import update

from src.enums.assistant import (
    AgentRoleEnum,
    FirstMessageModeEnum,
    OpenAIVoiceEnum,
    YandexAmpluaEnum,
    YandexVoiceEnum,
)
from src.infrastructure.storage import get_file
from src.models.assistant import Assistant as AssistantModel
from src.services.assistant import MAX_AVATAR_SIZE, AssistantService


async def test_create_assistant(test_client, auth_headers, assistant_payload):
    data = assistant_payload(
        first_message="Hello!",
        first_message_mode="assistant-speaks-first",
    )

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    # Assert ALL fields are returned correctly.
    assert result["id"] is not None
    assert result["name"] == data["name"]
    assert result["system_prompt"] == data["system_prompt"]
    assert result["language"] == data["language"]
    assert result["voice"] == data["voice"]
    assert result["first_message"] == "Hello!"
    assert result["first_message_mode"] == "assistant-speaks-first"


async def test_create_assistant_duplicate_name(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    data = {
        "name": assistant.name,
        "system_prompt": "Different prompt",
        "language": "en",
        "voice": OpenAIVoiceEnum.ALLOY.value,
        "llm_model": "gpt-realtime-2.1",
        "first_message_mode": FirstMessageModeEnum.USER_SPEAKS_FIRST.value,
        "recording_enabled": True,
        "recording_consent_message": "This call is recorded.",
    }

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 409
    assert "уже существует" in response.json()["error"]["message"].lower()


async def test_create_assistant_same_name_different_users(
    test_client,
    create_test_user,
    create_assistant,
    auth_headers_for,
):
    assistant = await create_assistant(name="Shared Name")
    other_user = await create_test_user()
    headers = auth_headers_for(other_user)
    data = {
        "name": "Shared Name",
        "system_prompt": "Different user prompt",
        "language": "en",
        "voice": OpenAIVoiceEnum.ALLOY.value,
        "llm_model": "gpt-realtime-2.1",
        "first_message_mode": FirstMessageModeEnum.USER_SPEAKS_FIRST.value,
        "recording_enabled": True,
        "recording_consent_message": "This call is recorded.",
    }

    response = await test_client.post("/assistants", json=data, headers=headers)

    assert response.status_code == 201
    assert response.json()["id"] != str(assistant.id)


@pytest.mark.parametrize(
    "method, path",
    [
        ("POST", "/assistants"),
        ("GET", "/assistants"),
        ("GET", "/assistants/{id}/calls"),
        ("POST", "/assistants/{id}/clone"),
    ],
    ids=["create", "list", "list-calls", "clone"],
)
async def test_unauthenticated(test_client, create_assistant, assistant_payload, method, path):
    assistant = await create_assistant()
    url = path.format(id=assistant.id)
    kwargs = {}
    if method == "POST" and url == "/assistants":
        kwargs["json"] = assistant_payload()

    response = await getattr(test_client, method.lower())(url, **kwargs)

    assert response.status_code == 401


async def test_list_assistants(test_client, auth_headers, create_assistant):
    for _ in range(3):
        await create_assistant()

    response = await test_client.get("/assistants", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert "items" in data
    assert "total" in data
    assert data["total"] >= 3


async def test_list_assistants_survives_a_retired_builtin_tool(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    await db_session.execute(
        update(AssistantModel)
        .where(AssistantModel.id == assistant.id)
        .values(enabled_builtin_tools=["transfer", "send_notification_email"])
    )
    await db_session.commit()

    response = await test_client.get("/assistants", headers=auth_headers)

    assert response.status_code == 200
    row = next(a for a in response.json()["items"] if a["id"] == str(assistant.id))
    assert row["enabled_builtin_tools"] == ["transfer"]  # retired value dropped, the live one intact


async def test_list_assistants_pagination(test_client, auth_headers, create_assistant):
    for _ in range(5):
        await create_assistant()

    response = await test_client.get("/assistants?page=1&page_size=2", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) == 2
    assert data["total"] == 5
    assert data["page"] == 1
    assert data["page_size"] == 2


async def test_list_assistants_search(test_client, auth_headers, create_assistant):
    await create_assistant(name="Alpha Bot")
    await create_assistant(name="Beta Agent")
    await create_assistant(name="Gamma Bot")

    response = await test_client.get("/assistants?search=Bot", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    names = {item["name"] for item in data["items"]}
    assert "Alpha Bot" in names
    assert "Gamma Bot" in names


@pytest.mark.parametrize(
    "filter_param, filter_value, setup_values, expected_count",
    [
        ("voice", "marin", [("marin",), ("alloy",), ("marin",)], 2),
        ("language", "ru", [("en",), ("ru",)], 1),
    ],
    ids=["voice", "language"],
)
async def test_list_assistants_filter(
    test_client, auth_headers, create_assistant, filter_param, filter_value, setup_values, expected_count
):
    for values in setup_values:
        await create_assistant(**{filter_param: values[0]})

    response = await test_client.get(f"/assistants?{filter_param}={filter_value}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == expected_count
    assert all(item[filter_param] == filter_value for item in data["items"])


async def test_list_assistants_invalid_language(test_client, auth_headers):
    response = await test_client.get("/assistants?language=xx", headers=auth_headers)

    assert response.status_code == 422


async def test_list_assistant_calls(test_client, auth_headers, create_assistant, create_call):
    assistant = await create_assistant()
    other_assistant = await create_assistant()

    await create_call(assistant_id=assistant.id)
    await create_call(assistant_id=assistant.id)
    await create_call(assistant_id=other_assistant.id)

    response = await test_client.get(f"/assistants/{assistant.id}/calls", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    assert len(data["items"]) == 2
    assert all(item["assistant_id"] == str(assistant.id) for item in data["items"])


async def test_list_assistant_calls_pagination(test_client, auth_headers, create_assistant, create_call):
    assistant = await create_assistant()
    for _ in range(3):
        await create_call(assistant_id=assistant.id)

    response = await test_client.get(f"/assistants/{assistant.id}/calls?page=1&page_size=2", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 3
    assert len(data["items"]) == 2
    assert data["page"] == 1
    assert data["page_size"] == 2


async def test_get_assistant(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(
        first_message="Test greeting",
    )

    response = await test_client.get(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    # Assert ALL important fields are returned.
    assert data["id"] == str(assistant.id)
    assert data["name"] == assistant.name
    assert data["system_prompt"] == assistant.system_prompt
    assert data["language"] == assistant.language.value
    assert data["voice"] == assistant.voice
    assert data["first_message"] == "Test greeting"


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/assistants/{id}"),
        ("PATCH", "/assistants/{id}"),
        ("DELETE", "/assistants/{id}"),
        ("GET", "/assistants/{id}/calls"),
        ("POST", "/assistants/{id}/clone"),
    ],
    ids=["get", "update", "delete", "list-calls", "clone"],
)
async def test_not_found(test_client, auth_headers, method, path):
    url = path.format(id=uuid4())
    kwargs = {"headers": auth_headers}
    if method == "PATCH":
        kwargs["json"] = {"name": "Ghost"}

    response = await getattr(test_client, method.lower())(url, **kwargs)

    assert response.status_code == 404


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/assistants/{id}"),
        ("PATCH", "/assistants/{id}"),
        ("GET", "/assistants/{id}/calls"),
    ],
    ids=["get", "update", "list-calls"],
)
async def test_wrong_workspace(test_client, auth_headers, create_test_user, create_assistant, method, path):
    other_user = await create_test_user()
    assistant = await create_assistant(owner=other_user)
    url = path.format(id=assistant.id)
    kwargs = {"headers": auth_headers}
    if method == "PATCH":
        kwargs["json"] = {"name": "Hacked"}

    response = await getattr(test_client, method.lower())(url, **kwargs)

    assert response.status_code == 404


async def test_delete_assistant_wrong_user(
    test_client,
    auth_headers,
    create_test_user,
    create_assistant,
    db_session,
):
    assistant_service = AssistantService(db_session)
    other_user = await create_test_user()
    assistant = await create_assistant(owner=other_user)

    response = await test_client.delete(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 404

    existing = await assistant_service.get_assistant_by_id(assistant.id, other_user.workspace_id)
    assert existing is not None


async def test_update_assistant(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    update_data = {"name": "Updated Name", "system_prompt": "Updated prompt"}

    response = await test_client.patch(f"/assistants/{assistant.id}", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Updated Name"
    assert data["system_prompt"] == "Updated prompt"


async def test_update_assistant_partial(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(name="Original Name")
    update_data = {"voice": OpenAIVoiceEnum.CORAL.value}

    response = await test_client.patch(f"/assistants/{assistant.id}", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Original Name"
    assert data["voice"] == OpenAIVoiceEnum.CORAL.value


@pytest.mark.parametrize("field", ["tools", "name", "recording_enabled"])  # JSONB, VARCHAR, BOOLEAN — one per shape
async def test_update_assistant_explicit_null_returns_422(test_client, auth_headers, create_assistant, field):
    assistant = await create_assistant()

    response = await test_client.patch(f"/assistants/{assistant.id}", json={field: None}, headers=auth_headers)

    assert response.status_code == 422


async def test_create_incompatible_voice_amplua_returns_422(test_client, auth_headers, assistant_payload):
    data = assistant_payload(voice=YandexVoiceEnum.ZAHAR.value, amplua=YandexAmpluaEnum.WHISPER.value)
    response = await test_client.post("/assistants", json=data, headers=auth_headers)
    assert response.status_code == 422


async def test_update_amplua_only_incompatible_returns_422(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(voice=YandexVoiceEnum.ZAHAR.value, amplua=YandexAmpluaEnum.NEUTRAL.value)
    response = await test_client.patch(
        f"/assistants/{assistant.id}", json={"amplua": YandexAmpluaEnum.WHISPER.value}, headers=auth_headers
    )
    assert response.status_code == 422


async def test_update_assistant_same_name(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(name="My Assistant")
    update_data = {"name": "My Assistant", "voice": OpenAIVoiceEnum.CORAL.value}

    response = await test_client.patch(f"/assistants/{assistant.id}", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["voice"] == OpenAIVoiceEnum.CORAL.value


async def test_update_assistant_duplicate_name(test_client, auth_headers, create_assistant):
    await create_assistant(name="First Assistant")
    assistant2 = await create_assistant(name="Second Assistant")
    update_data = {"name": "First Assistant"}

    response = await test_client.patch(f"/assistants/{assistant2.id}", json=update_data, headers=auth_headers)

    assert response.status_code == 409
    assert "уже существует" in response.json()["error"]["message"].lower()


async def test_delete_assistant(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.delete(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 204

    verify_response = await test_client.get(f"/assistants/{assistant.id}", headers=auth_headers)
    assert verify_response.status_code == 404


async def test_create_assistant_with_role(test_client, auth_headers, assistant_payload):
    data = assistant_payload(role_type=AgentRoleEnum.SALES_AGENT.value, forward_phone_number="+1234567890")

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    assert result["role_type"] == AgentRoleEnum.SALES_AGENT.value
    assert result["forward_phone_number"] == "+1234567890"


async def test_create_assistant_default_role(test_client, auth_headers, assistant_payload):
    data = assistant_payload()

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    # Should have the default role.
    assert result["role_type"] is not None


async def test_update_assistant_role(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(role_type=AgentRoleEnum.SUPPORT_AGENT)

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        json={"role_type": AgentRoleEnum.SALES_AGENT.value},
        headers=auth_headers,
    )

    assert response.status_code == 200
    result = response.json()
    assert result["role_type"] == AgentRoleEnum.SALES_AGENT.value


async def test_get_assistant_includes_role_fields(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(role_type=AgentRoleEnum.QUALIFICATION_AGENT)

    response = await test_client.get(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 200
    result = response.json()
    assert "role_type" in result
    assert "forward_phone_number" in result
    assert result["role_type"] == AgentRoleEnum.QUALIFICATION_AGENT.value


async def test_list_assistants_includes_role(test_client, auth_headers, create_assistant):
    await create_assistant(role_type=AgentRoleEnum.SALES_AGENT)
    await create_assistant(role_type=AgentRoleEnum.REACTIVATION_AGENT)

    response = await test_client.get("/assistants", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    for item in data["items"]:
        assert "role_type" in item


async def test_clone_assistant(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(
        first_message="Hello!",
        first_message_mode="assistant-speaks-first",
    )

    response = await test_client.post(f"/assistants/{assistant.id}/clone", headers=auth_headers)

    assert response.status_code == 201
    data = response.json()
    assert data["name"] == f"{assistant.name} (clone)"
    assert data["id"] != str(assistant.id)
    assert data["system_prompt"] == assistant.system_prompt
    assert data["first_message"] == "Hello!"
    assert data["first_message_mode"] == "assistant-speaks-first"


async def test_clone_assistant_duplicate_name(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(name="Bot")
    await create_assistant(name="Bot (clone)")

    response = await test_client.post(f"/assistants/{assistant.id}/clone", headers=auth_headers)

    assert response.status_code == 201
    assert response.json()["name"] == "Bot (clone 2)"


async def test_create_assistant_with_recording_consent(test_client, auth_headers, assistant_payload):
    data = assistant_payload(recording_consent_message="Dieser Anruf wird aufgezeichnet.")

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    assert result["recording_enabled"] is True
    assert result["recording_consent_message"] == "Dieser Anruf wird aufgezeichnet."


async def test_create_assistant_recording_enabled_requires_consent_message(
    test_client,
    auth_headers,
    assistant_payload,
):
    data = assistant_payload(recording_enabled=True, recording_consent_message=None)

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 422


async def test_create_assistant_recording_disabled_no_consent_message(test_client, auth_headers, assistant_payload):
    data = assistant_payload(recording_enabled=False, recording_consent_message=None)

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    assert result["recording_enabled"] is False
    assert result["recording_consent_message"] is None


async def test_update_assistant_recording_consent(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        json={"recording_consent_message": "This call is being recorded."},
        headers=auth_headers,
    )

    assert response.status_code == 200
    result = response.json()
    assert result["recording_consent_message"] == "This call is being recorded."


async def test_get_assistant_includes_recording_consent(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(recording_consent_message="Recorded for QA.")

    response = await test_client.get(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 200
    result = response.json()
    assert result["recording_consent_message"] == "Recorded for QA."


async def test_clone_assistant_preserves_recording_consent(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(recording_consent_message="Custom consent message.")

    response = await test_client.post(f"/assistants/{assistant.id}/clone", headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    assert result["recording_consent_message"] == "Custom consent message."


async def test_create_assistant_greeting_enabled_without_message(test_client, auth_headers, assistant_payload):
    data = assistant_payload(first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST.value, first_message=None)

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 422
    assert "first_message is required" in str(response.json()).lower()


async def test_create_assistant_greeting_enabled_with_message(test_client, auth_headers, assistant_payload):
    data = assistant_payload(
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST.value,
        first_message="Hello! How can I help?",
    )

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    assert response.json()["first_message"] == "Hello! How can I help?"
    assert response.json()["first_message_mode"] == "assistant-speaks-first"


async def test_create_assistant_greeting_disabled_without_message(test_client, auth_headers, assistant_payload):
    data = assistant_payload(first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST.value, first_message=None)

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    assert response.json()["first_message"] is None


async def test_update_assistant_greeting_enabled_without_message(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        json={"first_message_mode": FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST.value, "first_message": None},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert "first_message is required" in str(response.json()).lower()


async def test_update_assistant_recording_enabled_without_consent(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        json={"recording_enabled": True, "recording_consent_message": None},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert "recording_consent_message is required" in str(response.json()).lower()


async def test_update_assistant_recording_disabled_without_consent(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        json={"recording_enabled": False, "recording_consent_message": None},
        headers=auth_headers,
    )

    assert response.status_code == 200
    assert response.json()["recording_enabled"] is False


async def test_get_assistant_leaderboard(test_client, auth_headers, create_assistant, create_call):
    assistant1 = await create_assistant(name="Assistant 1")
    assistant2 = await create_assistant(name="Assistant 2")

    # Create calls for each assistant.
    await create_call(assistant_id=assistant1.id)
    await create_call(assistant_id=assistant2.id)

    response = await test_client.get("/assistants/leaderboard", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    # Verify the leaderboard structure.
    assert "busiest" in data
    assert "fastest_resolver" in data
    assert "most_cost_effective" in data


def _make_png(size: tuple[int, int] = (64, 64), color: tuple[int, int, int] = (120, 180, 240)) -> bytes:
    """Generate a small real PNG so the avatar pipeline can decode it.

    The endpoint now re-encodes uploads through Pillow (resize + WebP +
    EXIF strip), so tests need bytes that actually decode. Keeping the
    generator local to this module avoids touching conftest.
    """
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


# A real PNG payload — cached at module load so the many avatar tests
# below don't each pay for PNG encoding.
_FAKE_PNG = _make_png()


async def test_upload_avatar_success(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("avatar.png", _FAKE_PNG, "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(assistant.id)
    assert body["avatar_url"] is not None
    assert body["avatar_url"].startswith("http"), body["avatar_url"]
    assert "Signature" in body["avatar_url"]  # presigned


async def test_upload_avatar_rejects_unsupported_mime(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("avatar.gif", b"GIF89a" + b"x" * 16, "image/gif")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "Неподдерживаемый тип аватара" in response.json()["error"]["message"]


async def test_upload_avatar_rejects_empty_file(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("avatar.png", b"", "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "пуст" in response.json()["error"]["message"].lower()


async def test_upload_avatar_rejects_oversized_file(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("avatar.png", b"x" * (MAX_AVATAR_SIZE + 1), "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "слишком большой" in response.json()["error"]["message"].lower()


async def test_upload_avatar_rejects_undecodable_bytes(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    # Bytes that claim to be PNG but can't decode — mime header matches the
    # allowlist so we get past the content-type check, but normalize_avatar
    # raises ValueError when Pillow tries to open them.
    files = {"file": ("avatar.png", b"not a real png" + b"\x00" * 32, "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "изображение" in response.json()["error"]["message"].lower()


async def test_upload_avatar_normalizes_to_webp(test_client, auth_headers, create_assistant, db_session):
    # Upload a PNG — the stored key should end in .webp.
    assistant = await create_assistant()
    files = {"file": ("portrait.png", _FAKE_PNG, "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 200
    key = (await db_session.get(AssistantModel, assistant.id)).avatar_url
    assert key is not None
    assert key.endswith(".webp"), f"Expected .webp key, got {key!r}"


async def test_upload_avatar_assistant_not_found(test_client, auth_headers):
    files = {"file": ("avatar.png", _FAKE_PNG, "image/png")}

    response = await test_client.post(f"/assistants/{uuid4()}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 404


async def test_upload_avatar_wrong_workspace(test_client, create_test_user, create_assistant, auth_headers_for):
    assistant = await create_assistant()
    other_user = await create_test_user()
    headers = auth_headers_for(other_user)
    files = {"file": ("avatar.png", _FAKE_PNG, "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=headers)

    assert response.status_code == 404


async def test_upload_avatar_unauthenticated(test_client, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("avatar.png", _FAKE_PNG, "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files)

    assert response.status_code == 401


async def test_upload_avatar_replaces_previous(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()

    first = {"file": ("a.png", _FAKE_PNG, "image/png")}
    r1 = await test_client.post(f"/assistants/{assistant.id}/avatar", files=first, headers=auth_headers)
    assert r1.status_code == 200
    first_key = (await db_session.get(AssistantModel, assistant.id)).avatar_url
    assert first_key is not None

    # Use a real WebP this time — the pipeline actually decodes and re-encodes.
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (200, 100, 50)).save(buf, format="WEBP")
    second = {"file": ("b.webp", buf.getvalue(), "image/webp")}
    r2 = await test_client.post(f"/assistants/{assistant.id}/avatar", files=second, headers=auth_headers)
    assert r2.status_code == 200

    await db_session.refresh(await db_session.get(AssistantModel, assistant.id))
    second_key = (await db_session.get(AssistantModel, assistant.id)).avatar_url
    assert second_key != first_key
    assert second_key.endswith(".webp")

    # Previous object should be gone.
    assert await get_file(first_key) is None


async def test_delete_avatar_clears_field(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()

    files = {"file": ("a.png", _FAKE_PNG, "image/png")}
    await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)
    key = (await db_session.get(AssistantModel, assistant.id)).avatar_url
    assert key is not None

    response = await test_client.delete(f"/assistants/{assistant.id}/avatar", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["avatar_url"] is None
    await db_session.refresh(await db_session.get(AssistantModel, assistant.id))
    assert (await db_session.get(AssistantModel, assistant.id)).avatar_url is None
    # S3 object deleted too.
    assert await get_file(key) is None


async def test_delete_avatar_noop_when_none(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.delete(f"/assistants/{assistant.id}/avatar", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["avatar_url"] is None


async def test_delete_avatar_not_found(test_client, auth_headers):
    response = await test_client.delete(f"/assistants/{uuid4()}/avatar", headers=auth_headers)

    assert response.status_code == 404


async def test_get_assistant_surfaces_avatar_url(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("a.png", _FAKE_PNG, "image/png")}
    await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    response = await test_client.get(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["avatar_url"] is not None


async def test_list_assistants_surfaces_avatar_urls(test_client, auth_headers, create_assistant):
    a1 = await create_assistant(name="With avatar")
    await create_assistant(name="Without avatar")

    files = {"file": ("a.png", _FAKE_PNG, "image/png")}
    await test_client.post(f"/assistants/{a1.id}/avatar", files=files, headers=auth_headers)

    response = await test_client.get("/assistants", headers=auth_headers)

    assert response.status_code == 200
    items = {item["name"]: item["avatar_url"] for item in response.json()["items"]}
    assert items["With avatar"] is not None
    assert items["Without avatar"] is None


async def test_delete_assistant_cleans_up_avatar(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    files = {"file": ("a.png", _FAKE_PNG, "image/png")}
    await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)
    key = (await db_session.get(AssistantModel, assistant.id)).avatar_url
    assert key is not None

    r = await test_client.delete(f"/assistants/{assistant.id}", headers=auth_headers)
    assert r.status_code == 204

    # S3 object cascaded with the row.
    assert await get_file(key) is None

from uuid import uuid4

import pytest

from src.enums.telephony import PhoneNumberStatusEnum, PhoneUnavailableReasonEnum
from src.schemas.phone_number import PhoneNumberUpdate
from src.services.phone_number import PhoneNumberService


async def test_get_phone_number_by_id(db_session, create_phone_number, test_user):
    phone_number_service = PhoneNumberService(db_session)
    phone = await create_phone_number(phone_number="+14155551000")

    result = await phone_number_service.get_phone_number_by_id(phone.id, test_user.workspace_id)

    assert result is not None
    assert result.id == phone.id
    assert result.phone_number == "+14155551000"


@pytest.mark.parametrize(
    "method, args_fn, expected",
    [
        ("get_phone_number_by_id", lambda ws_id: (uuid4(), ws_id), None),
        ("get_phone_number_by_number", lambda ws_id: ("+14155559999",), None),
        ("get_phone_number_by_number_any_status", lambda ws_id: ("+14155559998",), None),
        ("update_phone_number", lambda ws_id: (uuid4(), PhoneNumberUpdate(friendly_name="Ghost"), ws_id), None),
        ("delete_phone_number", lambda ws_id: (uuid4(), ws_id), False),
    ],
    ids=["get-by-id", "get-by-number", "get-by-number-any-status", "update", "delete"],
)
async def test_not_found(db_session, test_user, method, args_fn, expected):
    phone_number_service = PhoneNumberService(db_session)
    result = await getattr(phone_number_service, method)(*args_fn(test_user.workspace_id))

    assert result is expected


async def test_get_phone_number_by_id_wrong_workspace(db_session, create_phone_number, create_test_user):
    phone_number_service = PhoneNumberService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()
    phone = await create_phone_number(owner=user1, phone_number="+14155551001")

    result = await phone_number_service.get_phone_number_by_id(phone.id, user2.workspace_id)

    assert result is None


async def test_get_phone_number_by_number(db_session, create_phone_number):
    phone_number_service = PhoneNumberService(db_session)
    phone = await create_phone_number(phone_number="+14155551002")

    result = await phone_number_service.get_phone_number_by_number("+14155551002")

    assert result is not None
    assert result.id == phone.id


async def test_get_phone_number_by_number_inactive(db_session, create_phone_number):
    phone_number_service = PhoneNumberService(db_session)
    await create_phone_number(phone_number="+14155551003", status=PhoneNumberStatusEnum.RELEASED)

    result = await phone_number_service.get_phone_number_by_number("+14155551003")

    assert result is None


async def test_get_phone_number_by_number_any_status(db_session, create_phone_number):
    phone_number_service = PhoneNumberService(db_session)
    active_phone = await create_phone_number(phone_number="+14155551004")
    inactive_phone = await create_phone_number(phone_number="+14155551005", status=PhoneNumberStatusEnum.RELEASED)

    result = await phone_number_service.get_phone_number_by_number_any_status("+14155551004")
    assert result is not None
    assert result.id == active_phone.id

    result = await phone_number_service.get_phone_number_by_number_any_status("+14155551005")
    assert result is not None
    assert result.id == inactive_phone.id


async def test_update_phone_number(db_session, create_phone_number, test_user, test_assistant):
    phone_number_service = PhoneNumberService(db_session)
    phone = await create_phone_number(phone_number="+14155553000", friendly_name="Original")

    data = PhoneNumberUpdate(friendly_name="Updated", assistant_id=test_assistant.id)

    updated = await phone_number_service.update_phone_number(phone.id, data, test_user.workspace_id)

    assert updated is not None
    assert updated.friendly_name == "Updated"
    assert updated.assistant_id == test_assistant.id
    assert updated.phone_number == "+14155553000"


async def test_update_phone_number_partial(db_session, create_phone_number, test_user, test_assistant):
    phone_number_service = PhoneNumberService(db_session)
    phone = await create_phone_number(
        phone_number="+14155553001",
        friendly_name="Original",
        assistant_id=test_assistant.id,
    )

    data = PhoneNumberUpdate(friendly_name="Renamed")

    updated = await phone_number_service.update_phone_number(phone.id, data, test_user.workspace_id)

    assert updated is not None
    assert updated.friendly_name == "Renamed"
    assert updated.assistant_id == test_assistant.id
    assert updated.status == PhoneNumberStatusEnum.ACTIVE


async def test_update_phone_number_wrong_workspace(db_session, create_phone_number, create_test_user):
    phone_number_service = PhoneNumberService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()
    phone = await create_phone_number(owner=user1, phone_number="+14155553002")

    data = PhoneNumberUpdate(friendly_name="Hacked")

    updated = await phone_number_service.update_phone_number(phone.id, data, user2.workspace_id)

    assert updated is None


async def test_delete_phone_number(db_session, create_phone_number, test_user):
    phone_number_service = PhoneNumberService(db_session)
    phone = await create_phone_number(phone_number="+14155554000")

    deleted = await phone_number_service.delete_phone_number(phone.id, test_user.workspace_id)

    assert deleted is True

    # Verify deleted.
    result = await phone_number_service.get_phone_number_by_id(phone.id, test_user.workspace_id)
    assert result is None


async def test_delete_phone_number_wrong_workspace(db_session, create_phone_number, create_test_user):
    phone_number_service = PhoneNumberService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()
    phone = await create_phone_number(owner=user1, phone_number="+14155554001")

    deleted = await phone_number_service.delete_phone_number(phone.id, user2.workspace_id)

    assert deleted is False

    # Verify not deleted.
    result = await phone_number_service.get_phone_number_by_id(phone.id, user1.workspace_id)
    assert result is not None


async def test_list_phone_numbers(db_session, create_phone_number, test_user):
    phone_number_service = PhoneNumberService(db_session)
    for i in range(5):
        await create_phone_number(phone_number=f"+1415555500{i}")

    phones, total = await phone_number_service.list_phone_numbers(test_user.workspace_id, page=1, page_size=3)

    assert len(phones) == 3
    assert total >= 5


async def test_list_phone_numbers_pagination(db_session, create_phone_number, test_user):
    phone_number_service = PhoneNumberService(db_session)
    for i in range(5):
        await create_phone_number(phone_number=f"+1415555600{i}")

    page1, total = await phone_number_service.list_phone_numbers(test_user.workspace_id, page=1, page_size=3)
    page2, _ = await phone_number_service.list_phone_numbers(test_user.workspace_id, page=2, page_size=3)

    assert len(page1) == 3
    assert len(page2) == 2
    assert total == 5

    page1_ids = {p.id for p in page1}
    page2_ids = {p.id for p in page2}
    assert len(page1_ids.intersection(page2_ids)) == 0


async def test_list_phone_numbers_workspace_isolation(db_session, create_phone_number, create_test_user):
    phone_number_service = PhoneNumberService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()

    for i in range(3):
        await create_phone_number(owner=user1, phone_number=f"+1415557000{i}")
    for i in range(2):
        await create_phone_number(owner=user2, phone_number=f"+1415557100{i}")

    _, user1_total = await phone_number_service.list_phone_numbers(user1.workspace_id)
    _, user2_total = await phone_number_service.list_phone_numbers(user2.workspace_id)

    assert user1_total == 3
    assert user2_total == 2


async def test_check_phone_number_exists(db_session, create_phone_number):
    phone_number_service = PhoneNumberService(db_session)
    await create_phone_number(phone_number="+14155558000")

    exists = await phone_number_service.check_phone_number_exists("+14155558000")
    assert exists is True

    exists = await phone_number_service.check_phone_number_exists("+14155559999")
    assert exists is False


async def test_get_available_phone_for_workspace(db_session, create_phone_number, test_user):
    phone_number_service = PhoneNumberService(db_session)
    await create_phone_number(phone_number="+14155559000")
    await create_phone_number(phone_number="+14155559001")

    phone, reason = await phone_number_service.get_available_phone_for_workspace(test_user.workspace_id)

    assert phone is not None
    assert reason is None


async def test_get_available_phone_for_workspace_no_phones(db_session, test_user):
    phone_number_service = PhoneNumberService(db_session)
    phone, reason = await phone_number_service.get_available_phone_for_workspace(test_user.workspace_id)

    assert phone is None
    assert reason == PhoneUnavailableReasonEnum.NO_PHONES_CONFIGURED


async def test_get_available_phone_for_workspace_inactive(db_session, create_phone_number, test_user):
    phone_number_service = PhoneNumberService(db_session)
    await create_phone_number(phone_number="+14155559002", status=PhoneNumberStatusEnum.RELEASED)

    phone, reason = await phone_number_service.get_available_phone_for_workspace(test_user.workspace_id)

    assert phone is None
    assert reason == PhoneUnavailableReasonEnum.NO_PHONES_CONFIGURED

from uuid import uuid4

import pytest
from sqlalchemy import select

from src.models.do_not_call import DoNotCallNumber
from src.services.compliance import ComplianceService
from src.services.dial import DoNotCall, place_outbound_call
from src.services.do_not_call import OPT_OUT_REASON_CALLER_REQUEST, is_do_not_call, record_do_not_call


async def test_a_number_asked_not_to_be_called_is_remembered_once_per_workspace(db_session, test_user):
    workspace_id = test_user.workspace_id
    await record_do_not_call(db_session, workspace_id, "+7 999 123-45-67", None, OPT_OUT_REASON_CALLER_REQUEST)
    await record_do_not_call(db_session, workspace_id, "+79991234567", None, OPT_OUT_REASON_CALLER_REQUEST)
    await db_session.commit()

    assert await is_do_not_call(db_session, workspace_id, "+79991234567") is True
    assert await is_do_not_call(db_session, workspace_id, "+79990000000") is False
    assert await is_do_not_call(db_session, uuid4(), "+79991234567") is False


async def test_dialing_a_number_that_opted_out_is_refused_before_anything_else(
    db_session,
    test_user,
    test_assistant,
    monkeypatch,
):
    async def opted_out(workspace_id, phone):
        return True

    monkeypatch.setattr("src.services.dial.number_opted_out", opted_out)

    with pytest.raises(DoNotCall):
        await place_outbound_call(
            db_session,
            workspace_id=test_user.workspace_id,
            called_number="+79991234567",
            assistant_id=test_assistant.id,
        )


async def test_an_opt_out_survives_the_subjects_own_erasure_request(db_session, test_user, create_call):
    call = await create_call(owner=test_user, called_number="+79995550011")
    await record_do_not_call(
        db_session,
        test_user.workspace_id,
        "+79995550011",
        call.id,
        OPT_OUT_REASON_CALLER_REQUEST,
    )
    await db_session.commit()

    result = await ComplianceService(db_session).erase_by_phone("+79995550011", test_user.workspace_id)

    assert result.do_not_call_retained == 1
    assert await is_do_not_call(db_session, test_user.workspace_id, "+79995550011") is True
    surviving = (
        await db_session.execute(select(DoNotCallNumber).where(DoNotCallNumber.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert surviving.call_id is None

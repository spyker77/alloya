from datetime import timedelta

import pytest
from sqlalchemy import update

from src.enums.consent import ConsentSourceEnum, ConsentTypeEnum
from src.models.consent import Consent
from src.services.consent import CURRENT_CONSENT_VERSION, ConsentService
from src.utils.time_utils import utcnow


async def test_record_consent_requires_subject(db_session):
    # Neither user_id nor subject_email → would be an orphan consent attached to nobody.
    with pytest.raises(ValueError, match="user_id or subject_email"):
        await ConsentService(db_session).record(
            consent_type=ConsentTypeEnum.MARKETING_EMAIL,
            granted=True,
            source=ConsentSourceEnum.REGISTRATION,
        )


async def test_record_consent(db_session, test_user):
    consent = await ConsentService(db_session).record(
        consent_type=ConsentTypeEnum.PD_PROCESSING,
        granted=True,
        source=ConsentSourceEnum.REGISTRATION,
        user_id=test_user.user.id,
    )

    assert consent.id is not None
    assert consent.granted is True
    assert consent.policy_version == CURRENT_CONSENT_VERSION


async def test_record_consent_for_form_subject_without_account(db_session):
    consent = await ConsentService(db_session).record(
        consent_type=ConsentTypeEnum.PD_PROCESSING,
        granted=True,
        source=ConsentSourceEnum.CONTACT_FORM,
        subject_email="lead@example.com",
    )

    assert consent.user_id is None
    assert consent.subject_email == "lead@example.com"


async def test_list_current_for_user_latest_event_wins(db_session, test_user):
    svc = ConsentService(db_session)
    uid = test_user.user.id

    first = await svc.record(
        consent_type=ConsentTypeEnum.MARKETING_EMAIL,
        granted=True,
        source=ConsentSourceEnum.REGISTRATION,
        user_id=uid,
    )
    await db_session.execute(
        update(Consent).where(Consent.id == first.id).values(created_at=utcnow() - timedelta(minutes=1))
    )
    await db_session.commit()
    await svc.record(
        consent_type=ConsentTypeEnum.MARKETING_EMAIL,
        granted=False,
        source=ConsentSourceEnum.PREFERENCE_CENTER,
        user_id=uid,
    )

    state = await svc.list_current_for_user(uid)

    assert state[ConsentTypeEnum.MARKETING_EMAIL] is False  # the withdraw is the latest event

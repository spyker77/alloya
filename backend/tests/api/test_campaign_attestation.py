from sqlalchemy import delete, select

from src.enums.campaign import CampaignStatusEnum
from src.models import CampaignAttestation, User
from src.services import campaign as campaign_service_module
from src.services.campaign import CONSENT_ATTESTATION_VERSION
from src.services.compliance import ComplianceService


async def test_start_refuses_a_campaign_nobody_attested(test_client, auth_headers, create_campaign):
    campaign = await create_campaign()

    response = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)

    assert response.status_code == 409


async def test_rerun_refuses_a_campaign_nobody_attested(test_client, auth_headers, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.COMPLETED)

    response = await test_client.post(f"/campaigns/{campaign.id}/rerun", headers=auth_headers)

    assert response.status_code == 409


async def test_attestation_lets_the_campaign_start(test_client, auth_headers, create_campaign):
    campaign = await create_campaign()

    attested = await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )
    assert attested.status_code == 201
    body = attested.json()
    assert body["text_version"] == CONSENT_ATTESTATION_VERSION
    assert body["contact_count"] == 1

    started = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)
    assert started.status_code == 200


async def test_advertising_campaigns_cannot_be_attested_self_serve(test_client, auth_headers, create_campaign):
    campaign = await create_campaign()

    response = await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "sales"},
        headers=auth_headers,
    )

    assert response.status_code == 400


async def test_unverified_member_cannot_make_the_legal_attestation(
    test_client,
    create_test_user,
    create_campaign,
    auth_headers_for,
):
    member = await create_test_user(email_verified=False)
    campaign = await create_campaign(owner=member)

    response = await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers_for(member),
    )

    assert response.status_code == 403


async def test_attesting_twice_keeps_one_record(test_client, auth_headers, create_campaign):
    campaign = await create_campaign()

    first = await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "service"},
        headers=auth_headers,
    )
    second = await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "service"},
        headers=auth_headers,
    )

    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["id"] == second.json()["id"]


async def test_attestation_is_scoped_to_its_campaign(test_client, auth_headers, create_campaign):
    attested = await create_campaign()
    other = await create_campaign()

    await test_client.post(
        f"/campaigns/{attested.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )

    response = await test_client.post(f"/campaigns/{other.id}/start", headers=auth_headers)

    assert response.status_code == 409


async def test_growing_the_list_after_attesting_reopens_the_gate(
    test_client,
    auth_headers,
    create_campaign,
    db_session,
):
    campaign = await create_campaign(call_list=[{"phone": "+79990000001", "name": "A"}])

    await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )

    campaign.call_list = [{"phone": f"+7999000{i:04d}", "name": f"C{i}"} for i in range(50)]
    await db_session.commit()

    blocked = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)
    assert blocked.status_code == 409

    await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )
    started = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)
    assert started.status_code == 200


async def test_shrinking_the_list_reopens_the_gate(test_client, auth_headers, create_campaign, db_session):
    campaign = await create_campaign(call_list=[{"phone": f"+7999000{i:04d}", "name": f"C{i}"} for i in range(10)])
    await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )

    campaign.call_list = campaign.call_list[:3]
    await db_session.commit()

    blocked = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)
    assert blocked.status_code == 409


async def test_renaming_a_contact_keeps_the_attestation(test_client, auth_headers, create_campaign, db_session):
    campaign = await create_campaign(call_list=[{"phone": "+79990000001", "name": "Иван"}])
    await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )

    campaign.call_list = [{"phone": "+7 999 000-00-01", "name": "Иван Петров", "variables": {"city": "Москва"}}]
    await db_session.commit()

    started = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)
    assert started.status_code == 200


async def test_dnc_erasure_does_not_make_the_customer_reattest(
    test_client,
    auth_headers,
    create_campaign,
    db_session,
    test_user,
):

    campaign = await create_campaign(
        call_list=[
            {"phone": "+79990000001", "name": "A"},
            {"phone": "+79990000002", "name": "B"},
        ]
    )
    await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )

    await ComplianceService(db_session).erase_by_phone("+79990000002", test_user.workspace_id)
    await db_session.refresh(campaign)

    started = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)
    assert started.status_code == 200


async def test_bumping_the_legal_text_version_forces_reattestation(
    test_client,
    auth_headers,
    create_campaign,
    monkeypatch,
):
    campaign = await create_campaign()
    await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )

    monkeypatch.setattr(campaign_service_module, "CONSENT_ATTESTATION_VERSION", "2099-01")

    response = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)

    assert response.status_code == 409


async def test_the_service_purpose_is_reachable_and_recorded(test_client, auth_headers, create_campaign):
    campaign = await create_campaign()

    response = await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "service"},
        headers=auth_headers,
    )

    assert response.status_code == 201
    assert response.json()["call_purpose"] == "service"

    started = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)
    assert started.status_code == 200


async def test_changing_the_declared_purpose_is_recorded_not_ignored(test_client, auth_headers, create_campaign):
    campaign = await create_campaign()

    first = await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )
    second = await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "service"},
        headers=auth_headers,
    )

    assert first.json()["call_purpose"] == "informing"
    assert second.json()["call_purpose"] == "service"
    assert first.json()["id"] != second.json()["id"]


async def test_the_record_outlives_the_person_who_signed_it(db_session, test_user, create_campaign):
    signer_id = test_user.user.id
    campaign = await create_campaign(attested=True)
    signed = select(
        CampaignAttestation.attested_by_id,
        CampaignAttestation.contact_digest,
        CampaignAttestation.text_version,
    ).where(CampaignAttestation.campaign_id == campaign.id)

    before = (await db_session.execute(signed)).one()
    assert before.attested_by_id == signer_id

    await db_session.execute(delete(User).where(User.id == signer_id))
    await db_session.commit()

    after = (await db_session.execute(signed)).one_or_none()
    assert after is not None
    assert after.attested_by_id == signer_id  # immutable UUID evidence; no FK cascade/set-null
    assert (after.contact_digest, after.text_version) == (before.contact_digest, before.text_version)


async def test_re_attestation_appends_and_preserves_the_statement_that_covered_old_calls(
    test_client,
    auth_headers,
    create_campaign,
    db_session,
):
    campaign = await create_campaign(call_list=[{"phone": "+79990000001"}])
    first = await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )
    first_id = first.json()["id"]
    first_record = await db_session.get(CampaignAttestation, first_id)
    assert first_record is not None
    first_digest = first_record.contact_digest
    campaign.call_list = [{"phone": "+79990000002"}]
    await db_session.commit()

    second = await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )

    rows = list(
        (
            await db_session.execute(
                select(CampaignAttestation)
                .where(CampaignAttestation.campaign_id == campaign.id)
                .order_by(CampaignAttestation.attested_at)
            )
        ).scalars()
    )
    assert second.json()["id"] != first.json()["id"]
    assert len(rows) == 2
    assert rows[0].contact_digest == first_digest
    assert rows[1].contact_digest != first_digest

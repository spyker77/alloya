from src.security.jwt import create_access_token, create_reset_token, create_verify_token
from src.services.user import UserService


async def test_registration_sends_a_verification_email(test_client, sent_emails):
    response = await test_client.post(
        "/auth/register",
        json={"email": "fresh@example.com", "password": "newpassword123", "pd_consent": True},
    )

    assert response.status_code == 201
    sent_emails.assert_awaited_once()
    assert sent_emails.await_args.kwargs["to_email"] == "fresh@example.com"


async def test_a_new_account_starts_unverified(test_client, sent_emails):
    response = await test_client.post(
        "/auth/register",
        json={"email": "unverified@example.com", "password": "newpassword123", "pd_consent": True},
    )

    assert response.json()["user"]["email_verified_at"] is None


async def test_registration_survives_a_broker_outage(test_client, sent_emails):
    sent_emails.side_effect = RuntimeError("broker down")

    response = await test_client.post(
        "/auth/register",
        json={"email": "brokerdown@example.com", "password": "newpassword123", "pd_consent": True},
    )

    assert response.status_code == 201


async def test_preview_names_the_address_without_confirming_it(test_client, db_session, create_test_user):
    user = await create_test_user(email_verified=False)
    token = UserService(db_session).create_verification_token(user.user)

    response = await test_client.post("/auth/verify-email/preview", json={"token": token})

    assert response.status_code == 200
    assert response.json()["email"] == user.user.email
    await db_session.refresh(user.user)
    assert user.user.email_verified_at is None


async def test_preview_rejects_a_bad_link(test_client):
    response = await test_client.post("/auth/verify-email/preview", json={"token": "not-a-token"})

    assert response.status_code == 404


async def test_confirming_marks_the_address_verified(test_client, db_session, create_test_user):
    user = await create_test_user(email_verified=False)
    token = UserService(db_session).create_verification_token(user.user)

    response = await test_client.post("/auth/verify-email", json={"token": token})

    assert response.status_code == 200
    await db_session.refresh(user.user)
    assert user.user.email_verified_at is not None


async def test_confirming_twice_is_harmless(test_client, db_session, create_test_user):
    user = await create_test_user(email_verified=False)
    token = UserService(db_session).create_verification_token(user.user)

    first = await test_client.post("/auth/verify-email", json={"token": token})
    await db_session.refresh(user.user)
    stamped_at = user.user.email_verified_at
    second = await test_client.post("/auth/verify-email", json={"token": token})

    assert first.status_code == 200
    assert second.status_code == 200
    await db_session.refresh(user.user)
    assert user.user.email_verified_at == stamped_at


async def test_confirming_never_returns_a_session(test_client, db_session, create_test_user):
    user = await create_test_user(email_verified=False)
    token = UserService(db_session).create_verification_token(user.user)

    response = await test_client.post("/auth/verify-email", json={"token": token})

    body = response.json()
    assert "access_token" not in body
    assert "refresh_token" not in response.cookies


async def test_an_access_token_cannot_confirm_an_address(test_client, create_test_user):
    user = await create_test_user(email_verified=False)
    disguised = create_access_token(user.user.id, user.user.token_version, user.workspace_id)

    response = await test_client.post("/auth/verify-email", json={"token": disguised})

    assert response.status_code == 400


async def test_a_reset_token_cannot_confirm_an_address(test_client, create_test_user):
    user = await create_test_user(email_verified=False)
    disguised = create_reset_token(user.user.id, user.user.token_version)

    response = await test_client.post("/auth/verify-email", json={"token": disguised})

    assert response.status_code == 400


async def test_a_link_dies_when_the_address_changes(test_client, db_session, create_test_user):
    user = await create_test_user(email_verified=False)
    stale = create_verify_token(user.user.id, "old-address@example.com")

    response = await test_client.post("/auth/verify-email", json={"token": stale})

    assert response.status_code == 400
    await db_session.refresh(user.user)
    assert user.user.email_verified_at is None


async def test_an_inactive_user_cannot_be_verified(test_client, db_session, create_test_user):
    user = await create_test_user(email_verified=False, is_active=False)
    token = UserService(db_session).create_verification_token(user.user)

    response = await test_client.post("/auth/verify-email", json={"token": token})

    assert response.status_code == 400


async def test_resend_answers_identically_for_every_address(test_client, create_test_user, sent_emails):
    waiting = await create_test_user(email_verified=False)
    already = await create_test_user()

    responses = [
        await test_client.post("/auth/resend-verification", json={"email": waiting.user.email}),
        await test_client.post("/auth/resend-verification", json={"email": already.user.email}),
        await test_client.post("/auth/resend-verification", json={"email": "nobody@example.com"}),
    ]

    assert [r.status_code for r in responses] == [202, 202, 202]
    assert len({r.json()["message"] for r in responses}) == 1


async def test_resend_only_mails_an_address_that_is_actually_waiting(test_client, create_test_user, sent_emails):
    waiting = await create_test_user(email_verified=False)
    already = await create_test_user()

    await test_client.post("/auth/resend-verification", json={"email": already.user.email})
    await test_client.post("/auth/resend-verification", json={"email": "nobody@example.com"})
    assert sent_emails.await_count == 0

    await test_client.post("/auth/resend-verification", json={"email": waiting.user.email})
    assert sent_emails.await_count == 1


async def test_resend_sends_the_first_letter_then_stops(test_client, create_test_user, sent_emails):
    user = await create_test_user(email_verified=False)

    for _ in range(6):
        await test_client.post("/auth/resend-verification", json={"email": user.user.email})

    assert 1 <= sent_emails.await_count <= 3


async def test_the_limit_is_per_address_not_global(test_client, create_test_user, sent_emails):
    exhausted = await create_test_user(email_verified=False)
    for _ in range(6):
        await test_client.post("/auth/resend-verification", json={"email": exhausted.user.email})
    spent = sent_emails.await_count

    other = await create_test_user(email_verified=False)
    await test_client.post("/auth/resend-verification", json={"email": other.user.email})

    assert sent_emails.await_count == spent + 1


async def test_the_rate_limit_cannot_be_dodged_by_letter_case(test_client, create_test_user, sent_emails):
    user = await create_test_user(email_verified=False)

    await test_client.post("/auth/resend-verification", json={"email": user.user.email})
    baseline = sent_emails.await_count
    for _ in range(5):
        await test_client.post("/auth/resend-verification", json={"email": user.user.email.upper()})

    assert baseline == 1
    assert sent_emails.await_count <= 3

from datetime import timedelta
from uuid import uuid4

import httpx2
import orjson
from sqlalchemy import select, update

from src.enums.billing import BalanceReasonEnum, CostCategoryEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum, TelephonyProviderEnum
from src.models.balance_entry import BalanceEntry
from src.models.billing import Subscription
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.cost_tracking import record_rental_cost
from src.services.ledger import apply_balance_delta
from src.services.phone_number import PhoneNumberService
from src.taskiq.tasks.billing import process_phone_renewal_task, reconcile_provisioning_phones_task
from src.utils.time_utils import utcnow

NUMBER_CODE = 79001234567
SUBSCRIPTION_FEE_MINOR = 21_000
INSTALL_FEE_MINOR = 99_000
ATTACH_TOTAL_MINOR = SUBSCRIPTION_FEE_MINOR + INSTALL_FEE_MINOR
LOCK_UID = 5551


class FakeExolve:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict]] = []
        self.fail_buy_with_500 = False
        self.fail_buy_with_timeout = False
        self.fail_forwarding_with_500 = False
        self.get_free_transient_failures = 0

    def paths(self) -> list[str]:
        return [path for path, _ in self.requests]

    def bodies(self, path: str) -> list[dict]:
        return [body for p, body in self.requests if p == path]

    def purchase_calls(self) -> list[str]:
        return [p for p in self.paths() if p.endswith(("/Lock", "/Buy"))]

    def transport(self) -> httpx2.MockTransport:
        def handler(request: httpx2.Request) -> httpx2.Response:
            path = request.url.path
            body = orjson.loads(request.content) if request.content else {}
            self.requests.append((path, body))

            if path.endswith("reference/v1/GetList"):
                return httpx2.Response(
                    200,
                    json={
                        "categories": [
                            {"type_id": 1, "category_id": 2, "type_name": "Мобильный", "category_name": "Стандарт"}
                        ],
                        "regions": [{"region_id": 77, "description": "Москва"}],
                    },
                )
            if path.endswith("v1/GetFree"):
                if self.get_free_transient_failures > 0:
                    self.get_free_transient_failures -= 1
                    return httpx2.Response(500, json={"error": "transient"})
                return httpx2.Response(
                    200,
                    json={
                        "numbers": [
                            {
                                "number_code": NUMBER_CODE,
                                "subscription_fee": str(SUBSCRIPTION_FEE_MINOR // 100),
                                "install_fee": str(INSTALL_FEE_MINOR // 100),
                            }
                        ]
                    },
                )
            if path.endswith("v1/Lock"):
                return httpx2.Response(200, json={"Id": LOCK_UID})
            if path.endswith("v1/Buy"):
                if self.fail_buy_with_timeout:
                    raise httpx2.ReadTimeout("buy timed out", request=request)
                if self.fail_buy_with_500:
                    return httpx2.Response(500, json={"error": "processing failed"})
                return httpx2.Response(200, json={})
            if path.endswith("v1/Unlock"):
                return httpx2.Response(200, json={})
            if path.endswith("v1/SetCallForwarding"):
                if self.fail_forwarding_with_500:
                    return httpx2.Response(500, json={"error": "forwarding failed"})
                return httpx2.Response(200, json={})
            return httpx2.Response(404, json={"error": f"unexpected path {path}"})

        return httpx2.MockTransport(handler)


def _install_fake_exolve(monkeypatch) -> FakeExolve:
    fake = FakeExolve()
    client = httpx2.AsyncClient(transport=fake.transport())
    monkeypatch.setattr("src.infrastructure.numbers.factory._exolve_http_client_singleton", client)
    monkeypatch.setattr("src.config.CONFIG.EXOLVE_ALLOW_NUMBER_PURCHASE", True)
    monkeypatch.setattr("src.config.CONFIG.EXOLVE_API_TOKEN", "exolve-loop-token")
    monkeypatch.setattr("src.config.CONFIG.LIVEKIT_SIP_STATIC_IP", "203.0.113.10")
    return fake


RENTAL_BODY = {"country_code": "RU", "category_name": "1:2", "region_id": "77"}


async def rent_over_http(test_client, auth_headers):
    return await test_client.post("/phone-numbers/rental", json=RENTAL_BODY, headers=auth_headers)


async def load_subscription(db_session, workspace_id) -> Subscription:
    subscription = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == workspace_id))
    ).scalar_one()
    await db_session.refresh(subscription)
    return subscription


async def rental_cost_events(db_session, workspace_id) -> list[tuple[str, int]]:
    rows = (
        (
            await db_session.execute(
                select(CostEvent)
                .where(
                    CostEvent.workspace_id == workspace_id,
                    CostEvent.category == CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
                )
                .order_by(CostEvent.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [(row.detail["reason"], row.amount_minor) for row in rows]


async def rental_ledger(db_session, workspace_id) -> list[tuple[BalanceReasonEnum, int]]:
    entries = (
        (
            await db_session.execute(
                select(BalanceEntry)
                .where(
                    BalanceEntry.workspace_id == workspace_id,
                    BalanceEntry.reason.in_([BalanceReasonEnum.PHONE_RENTAL, BalanceReasonEnum.PHONE_RENTAL_REFUND]),
                )
                .order_by(BalanceEntry.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [(entry.reason, entry.delta_minor) for entry in entries]


async def test_the_whole_rental_loop_from_browse_to_suspension_and_revival(
    test_client, auth_headers, db_session, test_user, create_subscription, monkeypatch
):
    fake_exolve = _install_fake_exolve(monkeypatch)
    await create_subscription(credit_balance=200_000)
    await db_session.commit()

    listing = await test_client.get(
        "/phone-numbers/rental/numbers",
        params={"country_code": "RU", "category_name": "1:2", "region_id": "77"},
        headers=auth_headers,
    )
    assert listing.status_code == 200
    assert listing.json()[0]["phone_number"] == f"+{NUMBER_CODE}"
    assert listing.json()[0]["monthly_fee_minor"] == SUBSCRIPTION_FEE_MINOR
    assert listing.json()[0]["setup_fee_minor"] == INSTALL_FEE_MINOR

    rented = await rent_over_http(test_client, auth_headers)
    assert rented.status_code == 201
    assert rented.json()["phone_number"] == f"+{NUMBER_CODE}"
    assert rented.json()["status"] == PhoneNumberStatusEnum.ACTIVE.value

    lock_index = fake_exolve.paths().index("/number/v1/Lock")
    buy_index = fake_exolve.paths().index("/number/v1/Buy")
    forwarding_index = fake_exolve.paths().index("/number/v1/SetCallForwarding")
    assert lock_index < buy_index < forwarding_index
    assert fake_exolve.bodies("/number/v1/Buy") == [{"number_code": NUMBER_CODE, "reserve_uid": LOCK_UID}]
    assert fake_exolve.bodies("/number/v1/SetCallForwarding") == [
        {
            "number_code": NUMBER_CODE,
            "call_forwarding_type": 6,
            "call_forwarding_ip_statics": {
                "redirect_type": 1,
                "ip_statics": [{"ip": "203.0.113.10", "port": 5060, "timeout": 60, "did": NUMBER_CODE}],
            },
        }
    ]

    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.credit_balance == 200_000 - ATTACH_TOTAL_MINOR
    assert await rental_ledger(db_session, test_user.workspace_id) == [
        (BalanceReasonEnum.PHONE_RENTAL, -ATTACH_TOTAL_MINOR)
    ]

    assert await rental_cost_events(db_session, test_user.workspace_id) == [
        ("rental_attach_provisional", ATTACH_TOTAL_MINOR)
    ]

    phone_id = rented.json()["id"]
    vendor_calls_after_attach = len(fake_exolve.requests)

    phone = (await db_session.execute(select(PhoneNumber).where(PhoneNumber.id == phone_id))).scalar_one()
    phone.next_charged_at = utcnow() - timedelta(hours=1)
    phone.last_charged_at = utcnow() - timedelta(days=30)
    await db_session.commit()

    renewal = await process_phone_renewal_task(str(phone_id))
    assert renewal["status"] == "renewed"

    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.credit_balance == 200_000 - ATTACH_TOTAL_MINOR - SUBSCRIPTION_FEE_MINOR

    await db_session.refresh(phone)
    assert phone.next_charged_at > utcnow()

    subscription.credit_balance = 0
    phone.next_charged_at = utcnow() - timedelta(hours=1)
    phone.last_charged_at = utcnow() - timedelta(days=30)
    await db_session.commit()

    starved = await process_phone_renewal_task(str(phone_id))
    assert starved["status"] == "suspended"
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.SUSPENDED

    subscription = await load_subscription(db_session, test_user.workspace_id)
    await apply_balance_delta(
        db_session,
        subscription,
        50_000,
        BalanceReasonEnum.TOPUP,
        {"workspace_id": str(test_user.workspace_id)},
    )
    await db_session.commit()

    revived = await PhoneNumberService(db_session).revive_suspended_phones(test_user.workspace_id)
    await db_session.commit()
    assert [p.id for p in revived] == [phone.id]
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE

    assert len(fake_exolve.requests) == vendor_calls_after_attach
    assert fake_exolve.purchase_calls() == ["/number/v1/Lock", "/number/v1/Buy"]


async def test_a_broke_wallet_never_reaches_a_purchase_call(
    test_client, auth_headers, db_session, test_user, create_subscription, monkeypatch
):
    fake_exolve = _install_fake_exolve(monkeypatch)
    await create_subscription(credit_balance=1_000)
    await db_session.commit()

    response = await rent_over_http(test_client, auth_headers)

    assert response.status_code == 402
    assert fake_exolve.purchase_calls() == []
    assert any(path.endswith("v1/GetFree") for path in fake_exolve.paths())

    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.credit_balance == 1_000
    assert await rental_ledger(db_session, test_user.workspace_id) == []


async def test_a_failed_buy_unlocks_the_reservation_and_refunds_the_wallet(
    test_client, auth_headers, db_session, test_user, create_subscription, monkeypatch
):
    fake_exolve = _install_fake_exolve(monkeypatch)
    await create_subscription(credit_balance=200_000)
    await db_session.commit()
    fake_exolve.fail_buy_with_500 = True

    response = await rent_over_http(test_client, auth_headers)

    assert response.status_code == 502
    assert fake_exolve.paths().count("/number/v1/Buy") == 1
    assert fake_exolve.bodies("/number/v1/Unlock") == [{"number_code": NUMBER_CODE, "uid": LOCK_UID}]

    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.credit_balance == 200_000
    assert await rental_ledger(db_session, test_user.workspace_id) == [
        (BalanceReasonEnum.PHONE_RENTAL, -ATTACH_TOTAL_MINOR),
        (BalanceReasonEnum.PHONE_RENTAL_REFUND, ATTACH_TOTAL_MINOR),
    ]
    assert await rental_cost_events(db_session, test_user.workspace_id) == [
        ("rental_attach_provisional", ATTACH_TOTAL_MINOR),
        ("rental_attach_compensation", -ATTACH_TOTAL_MINOR),
    ]

    stranded = (
        (
            await db_session.execute(
                select(PhoneNumber).where(
                    PhoneNumber.workspace_id == test_user.workspace_id,
                    PhoneNumber.status == PhoneNumberStatusEnum.PROVISIONING,
                )
            )
        )
        .scalars()
        .all()
    )
    assert stranded == []


async def test_a_transient_error_retries_reads_but_never_the_purchase(
    test_client, auth_headers, db_session, test_user, create_subscription, monkeypatch
):
    fake_exolve = _install_fake_exolve(monkeypatch)
    await create_subscription(credit_balance=200_000)
    await db_session.commit()
    fake_exolve.get_free_transient_failures = 1

    listing = await test_client.get(
        "/phone-numbers/rental/numbers",
        params={"country_code": "RU", "category_name": "1:2", "region_id": "77"},
        headers=auth_headers,
    )
    assert listing.status_code == 200
    assert sum(1 for p in fake_exolve.paths() if p.endswith("v1/GetFree")) == 2

    fake_exolve.requests.clear()
    fake_exolve.fail_buy_with_timeout = True
    response = await rent_over_http(test_client, auth_headers)
    assert response.status_code == 502
    assert fake_exolve.paths().count("/number/v1/Buy") == 1

    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.credit_balance == 200_000


async def test_releasing_rented_numbers_never_calls_an_exolve_delete(
    test_client, auth_headers, db_session, test_user, create_subscription, monkeypatch
):
    fake_exolve = _install_fake_exolve(monkeypatch)
    await create_subscription(credit_balance=200_000)
    await db_session.commit()

    rented = await rent_over_http(test_client, auth_headers)
    assert rented.status_code == 201
    vendor_calls_after_attach = len(fake_exolve.requests)
    assert vendor_calls_after_attach > 0

    released = await PhoneNumberService(db_session).release_workspace_rented_phones(test_user.workspace_id)
    await db_session.commit()
    assert [str(p.id) for p in released] == [rented.json()["id"]]

    phone = (await db_session.execute(select(PhoneNumber).where(PhoneNumber.id == rented.json()["id"]))).scalar_one()
    await db_session.refresh(phone)
    assert phone.workspace_id is None

    assert len(fake_exolve.requests) == vendor_calls_after_attach


async def test_forwarding_failure_after_a_buy_refunds_and_leaves_the_did_at_exolve(
    test_client, auth_headers, db_session, test_user, create_subscription, monkeypatch
):
    fake_exolve = _install_fake_exolve(monkeypatch)
    await create_subscription(credit_balance=200_000)
    await db_session.commit()
    fake_exolve.fail_forwarding_with_500 = True

    response = await rent_over_http(test_client, auth_headers)

    assert response.status_code == 502
    assert fake_exolve.paths().count("/number/v1/Buy") == 1
    assert fake_exolve.paths().count("/number/v1/SetCallForwarding") == 3
    assert fake_exolve.bodies("/number/v1/Unlock") == []

    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.credit_balance == 200_000
    assert await rental_ledger(db_session, test_user.workspace_id) == [
        (BalanceReasonEnum.PHONE_RENTAL, -ATTACH_TOTAL_MINOR),
        (BalanceReasonEnum.PHONE_RENTAL_REFUND, ATTACH_TOTAL_MINOR),
    ]
    remaining = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert remaining == []


async def test_the_reconciler_refunds_a_crashed_attach_without_calling_exolve(
    db_session, test_user, create_subscription, monkeypatch
):
    fake_exolve = _install_fake_exolve(monkeypatch)
    subscription = await create_subscription(credit_balance=200_000)
    phone_id = uuid4()
    reservation_id = uuid4()
    await apply_balance_delta(
        db_session,
        subscription,
        -ATTACH_TOTAL_MINOR,
        BalanceReasonEnum.PHONE_RENTAL,
        {
            "workspace_id": str(test_user.workspace_id),
            "phone_id": str(phone_id),
            "rental_reservation_id": str(reservation_id),
        },
    )
    record_rental_cost(
        db_session,
        test_user.workspace_id,
        phone_id,
        ATTACH_TOTAL_MINOR,
        "rental_attach_provisional",
        "exolve",
    )
    db_session.add(
        PhoneNumber(
            id=phone_id,
            rental_reservation_id=reservation_id,
            phone_number=f"P-{phone_id.hex[:18]}",
            workspace_id=test_user.workspace_id,
            provider=TelephonyProviderEnum.LIVEKIT,
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            status=PhoneNumberStatusEnum.PROVISIONING,
            country_code="RU",
            monthly_fee_minor=SUBSCRIPTION_FEE_MINOR,
        )
    )
    await db_session.commit()
    await db_session.execute(
        update(PhoneNumber).where(PhoneNumber.id == phone_id).values(updated_at=utcnow() - timedelta(minutes=30))
    )
    await db_session.commit()

    result = await reconcile_provisioning_phones_task()

    assert result["status"] == "success"
    assert result["compensated"] == 1
    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.credit_balance == 200_000
    assert await rental_ledger(db_session, test_user.workspace_id) == [
        (BalanceReasonEnum.PHONE_RENTAL, -ATTACH_TOTAL_MINOR),
        (BalanceReasonEnum.PHONE_RENTAL_REFUND, ATTACH_TOTAL_MINOR),
    ]
    gone = (await db_session.execute(select(PhoneNumber).where(PhoneNumber.id == phone_id))).scalar_one_or_none()
    assert gone is None
    assert fake_exolve.requests == []

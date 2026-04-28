# Source of truth for the BillingPlan catalog. UPSERT by slug, never DELETE.

from dataclasses import asdict, dataclass

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import TRIAL_PLAN_SLUG
from src.enums.common import CurrencyEnum
from src.infrastructure.db import db_context
from src.models.billing import BillingPlan


@dataclass(frozen=True)
class PlanSpec:
    slug: str
    name: str
    tier: str
    description: str
    monthly_price: int  # kopecks
    yearly_price: int
    currency: CurrencyEnum
    included_minutes: int
    price_per_extra_minute: int  # kopecks
    is_active: bool
    sort_order: int


# Trial is hidden (is_active=false) and minute-bounded.
PLAN_CATALOG: tuple[PlanSpec, ...] = (
    PlanSpec(
        slug=TRIAL_PLAN_SLUG,
        name="Trial",
        tier="trial",
        description="Free trial — 50 minutes of voice.",
        monthly_price=0,
        yearly_price=0,
        currency=CurrencyEnum.RUB,
        included_minutes=50,
        price_per_extra_minute=0,
        is_active=False,
        sort_order=-1,
    ),
    PlanSpec(
        slug="sprout",
        name="Sprout",
        tier="sprout",
        description="For small businesses.",
        monthly_price=990_000,
        yearly_price=9_900_000,
        currency=CurrencyEnum.RUB,
        included_minutes=1_000,
        price_per_extra_minute=1_200,
        is_active=True,
        sort_order=0,
    ),
    PlanSpec(
        slug="tree",
        name="Tree",
        tier="tree",
        description="For growing companies.",
        monthly_price=2_990_000,
        yearly_price=29_900_000,
        currency=CurrencyEnum.RUB,
        included_minutes=3_500,
        price_per_extra_minute=1_000,
        is_active=True,
        sort_order=1,
    ),
    PlanSpec(
        slug="oasis",
        name="Oasis",
        tier="oasis",
        description="For large businesses.",
        monthly_price=9_900_000,
        yearly_price=99_000_000,
        currency=CurrencyEnum.RUB,
        included_minutes=15_000,
        price_per_extra_minute=800,
        is_active=True,
        sort_order=2,
    ),
)


_SYNC_FIELDS = (
    "name",
    "tier",
    "description",
    "monthly_price",
    "yearly_price",
    "currency",
    "included_minutes",
    "price_per_extra_minute",
    "is_active",
    "sort_order",
)


async def _reconcile(db: AsyncSession) -> None:
    # Upsert by slug is race-safe under concurrent startup (rolling deploys, xdist).
    for spec in PLAN_CATALOG:
        row_values = asdict(spec)
        row_values["currency"] = spec.currency.value
        stmt = insert(BillingPlan).values(**row_values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["slug"],
            set_={f: getattr(stmt.excluded, f) for f in _SYNC_FIELDS},
        )
        await db.execute(stmt)

    # Retired (not deleted): subscriptions FK with ondelete=RESTRICT.
    catalog_slugs = {spec.slug for spec in PLAN_CATALOG}
    dead = await db.execute(
        select(BillingPlan.slug).where(BillingPlan.slug.notin_(catalog_slugs), BillingPlan.is_active == True)
    )
    dead_slugs = [row[0] for row in dead.all()]
    if dead_slugs:
        await db.execute(update(BillingPlan).where(BillingPlan.slug.in_(dead_slugs)).values(is_active=False))

    await db.commit()


async def reconcile_plan_catalog() -> None:
    async with db_context() as db:
        await _reconcile(db)

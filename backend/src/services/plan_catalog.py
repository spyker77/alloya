from dataclasses import asdict, dataclass

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import TRIAL_PLAN_SLUG, BillingIntervalEnum
from src.enums.common import CurrencyEnum
from src.infrastructure.db import db_context
from src.models.billing import BillingPlan


@dataclass(frozen=True)
class PlanSpec:
    slug: str
    name: str
    tier: str
    description: str
    monthly_price: int
    yearly_price: int
    currency: CurrencyEnum
    included_minutes: int
    price_per_extra_minute: int
    is_active: bool
    sort_order: int


PLAN_CATALOG: tuple[PlanSpec, ...] = (
    PlanSpec(
        slug=TRIAL_PLAN_SLUG,
        name="Trial",
        tier="trial",
        description="Free trial — 60 minutes of voice.",
        monthly_price=0,
        yearly_price=0,
        currency=CurrencyEnum.RUB,
        included_minutes=60,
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
        included_minutes=3_000,
        price_per_extra_minute=1_100,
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
        included_minutes=10_000,
        price_per_extra_minute=1_000,
        is_active=True,
        sort_order=2,
    ),
)


TERM_FIELDS = (
    "monthly_price",
    "yearly_price",
    "currency",
    "included_minutes",
    "price_per_extra_minute",
)

PRESENTATION_FIELDS = ("name", "tier", "description", "is_active", "sort_order")


async def _reconcile(db: AsyncSession) -> None:
    for spec in PLAN_CATALOG:
        values = asdict(spec)
        values["currency"] = spec.currency.value

        await db.execute(
            update(BillingPlan)
            .where(
                BillingPlan.slug == spec.slug,
                BillingPlan.is_current,
                or_(*(getattr(BillingPlan, field) != values[field] for field in TERM_FIELDS)),
            )
            .values(is_current=False, is_active=False)
        )

        next_version = (
            select(func.coalesce(func.max(BillingPlan.version), 0) + 1)
            .where(BillingPlan.slug == spec.slug)
            .scalar_subquery()
        )
        stmt = insert(BillingPlan).values(**values, version=next_version, is_current=True)
        stmt = stmt.on_conflict_do_nothing()
        await db.execute(stmt)

        await db.execute(
            update(BillingPlan)
            .where(BillingPlan.slug == spec.slug, BillingPlan.is_current)
            .values(**{field: values[field] for field in PRESENTATION_FIELDS})
        )

    catalog_slugs = {spec.slug for spec in PLAN_CATALOG}
    dead = await db.execute(
        select(BillingPlan.slug).where(BillingPlan.slug.notin_(catalog_slugs), BillingPlan.is_active)
    )
    dead_slugs = [row[0] for row in dead.all()]
    if dead_slugs:
        await db.execute(update(BillingPlan).where(BillingPlan.slug.in_(dead_slugs)).values(is_active=False))

    await db.commit()


async def reconcile_plan_catalog() -> None:
    async with db_context() as db:
        await _reconcile(db)


PLAN_NAME_RU: dict[str, str] = {
    "sprout": "Росток",
    "tree": "Дерево",
    "oasis": "Оазис",
}


BILLING_INTERVAL_RU: dict[BillingIntervalEnum, str] = {
    BillingIntervalEnum.MONTHLY: "месяц",
    BillingIntervalEnum.YEARLY: "год",
}


def plan_display_name(plan: BillingPlan) -> str:
    return PLAN_NAME_RU.get(plan.tier, plan.name)

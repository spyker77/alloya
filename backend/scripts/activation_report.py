import argparse
import asyncio
from collections import Counter
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select

from src.enums.billing import SubscriptionStatusEnum
from src.infrastructure.db import db_context
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.billing import BillingPlan, Subscription
from src.models.call import Call
from src.models.user import User
from src.models.workspace_membership import WorkspaceMembership
from src.utils.time_utils import utcnow

TRIAL_MINUTES_GRANTED = 60
ENGAGED_TRIAL_MINUTES = 30
MIN_SIGNUPS_TO_INTERPRET = 40


def pct(part: int, whole: int) -> str:
    return f"{part / whole * 100:5.1f}%" if whole else "    — "


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


async def collect(days: int) -> dict:
    cutoff = utcnow() - timedelta(days=days)

    async with db_context() as db:
        users = (await db.execute(select(User).where(User.created_at >= cutoff))).scalars().all()
        user_ids = [u.id for u in users]
        if not user_ids:
            return {"users": [], "cutoff": cutoff}

        memberships = (
            (await db.execute(select(WorkspaceMembership).where(WorkspaceMembership.user_id.in_(user_ids))))
            .scalars()
            .all()
        )
        workspace_of: dict[UUID, UUID] = {m.user_id: m.workspace_id for m in memberships}
        workspace_ids = list(set(workspace_of.values()))

        assistants = (
            await db.execute(
                select(Assistant.workspace_id, func.count(Assistant.id))
                .where(Assistant.workspace_id.in_(workspace_ids))
                .group_by(Assistant.workspace_id)
            )
        ).all()

        with_kb = (
            await db.execute(
                select(Assistant.workspace_id, func.count(func.distinct(Assistant.id)))
                .join(assistant_knowledge_documents, assistant_knowledge_documents.c.assistant_id == Assistant.id)
                .where(Assistant.workspace_id.in_(workspace_ids))
                .group_by(Assistant.workspace_id)
            )
        ).all()

        calls = (
            await db.execute(
                select(
                    Call.workspace_id,
                    func.count(Call.id),
                    func.coalesce(func.sum(Call.duration), 0),
                )
                .where(Call.workspace_id.in_(workspace_ids))
                .group_by(Call.workspace_id)
            )
        ).all()

        subs = (
            await db.execute(
                select(Subscription.workspace_id, Subscription.status, BillingPlan.slug, BillingPlan.included_minutes)
                .join(BillingPlan, Subscription.plan_id == BillingPlan.id)
                .where(Subscription.workspace_id.in_(workspace_ids))
            )
        ).all()

    return {
        "users": users,
        "cutoff": cutoff,
        "workspace_of": workspace_of,
        "assistants": dict(assistants),
        "with_kb": dict(with_kb),
        "calls": {w: (n, secs) for w, n, secs in calls},
        "subs": {w: (status, slug, incl) for w, status, slug, incl in subs},
    }


def report(data: dict, days: int) -> None:
    users = data["users"]
    total = len(users)
    print(f"\nACTIVATION REPORT — signups in the last {days} days (since {data['cutoff']:%Y-%m-%d})")
    print("=" * 72)
    if not total:
        print("no signups in this window — widen --days; this report proves nothing on an empty cohort")
        return

    workspace_of = data["workspace_of"]
    assistants, with_kb, calls, subs = data["assistants"], data["with_kb"], data["calls"], data["subs"]

    made_assistant = made_kb = made_call = paid = 0
    trial_minutes: list[float] = []
    for user in users:
        ws = workspace_of.get(user.id)
        if ws is None:
            continue
        if assistants.get(ws, 0):
            made_assistant += 1
        if with_kb.get(ws, 0):
            made_kb += 1
        count, seconds = calls.get(ws, (0, 0))
        if count:
            made_call += 1
        status = subs.get(ws, (None, None, None))[0]
        if status not in (None, SubscriptionStatusEnum.TRIALING):
            paid += 1
        else:
            trial_minutes.append(seconds / 60)

    print(f"\nFUNNEL  (n={total} signups, one workspace each)")
    print(f"  signed up                       {total:>5}")
    print(f"  created an assistant            {made_assistant:>5}  {pct(made_assistant, total)}")
    print(f"  attached a knowledge document   {made_kb:>5}  {pct(made_kb, total)}   <- decides website->KB")
    print(f"  placed >=1 call                 {made_call:>5}  {pct(made_call, total)}   <- activation vs price")
    print(f"  converted to a paid plan        {paid:>5}  {pct(paid, total)}")

    if trial_minutes:
        engaged = sum(1 for m in trial_minutes if m >= ENGAGED_TRIAL_MINUTES)
        mean = sum(trial_minutes) / len(trial_minutes)
        print(f"\nTRIAL CONSUMPTION  (n={len(trial_minutes)} still on trial, {TRIAL_MINUTES_GRANTED} min granted)")
        print(f"  mean                            {mean:>5.1f} min")
        print(f"  median                          {percentile(trial_minutes, 0.5):>5.1f} min")
        print(f"  p90                             {percentile(trial_minutes, 0.9):>5.1f} min")
        print(
            f"  used >={ENGAGED_TRIAL_MINUTES} min                    {engaged:>5}  {pct(engaged, len(trial_minutes))}"
        )
        print(f"  -> real COGS per trial          {mean * 6.47:>5.0f} RUB   (388 RUB assumes full consumption)")

    utilization = []
    for ws, (status, _slug, included) in subs.items():
        if status == SubscriptionStatusEnum.TRIALING or not included:
            continue
        _, seconds = calls.get(ws, (0, 0))
        utilization.append(seconds / 60 / included)
    if utilization:
        print(f"\nPAID UTILIZATION  (n={len(utilization)} paying workspaces, share of included minutes used)")
        print(f"  median                          {percentile(utilization, 0.5) * 100:>5.1f}%")
        print(f"  p90                             {percentile(utilization, 0.9) * 100:>5.1f}%")
        print("  -> median >60% means the flat bundle is unprofitable at 9.90 RUB/min and the rate must rise")

    domains = Counter(u.email.rsplit("@", 1)[-1].lower() for u in users if "@" in u.email)
    repeats = {d: n for d, n in domains.items() if n > 1}
    if repeats:
        share = sum(repeats.values()) / total
        print(f"\nREPEAT SIGNUPS BY EMAIL DOMAIN  ({share:.0%} of signups share a domain)")
        for domain, n in sorted(repeats.items(), key=lambda kv: -kv[1])[:10]:
            print(f"  {domain:<32} {n:>3}")
        print("  -> free-mail domains are noise; a repeated CORPORATE domain is trial recycling")

    if total < MIN_SIGNUPS_TO_INTERPRET:
        print("\nHOW TO READ THIS")
        print(f"  DO NOT. n={total} is below the {MIN_SIGNUPS_TO_INTERPRET} this report needs to mean anything,")
        print("  and a pre-launch cohort arrived by accident rather than through a funnel, so its behaviour")
        print("  predicts nothing about an acquired one. The counts above are FACTS about what exists;")
        print("  every rate above is noise. Come back when the numbers are real.")
        return

    print("\nHOW TO READ THIS")
    print("  most signups never place a call        -> activation is the wall; build website->KB, do NOT cut price")
    print("  they call, then stall before paying    -> price is the wall; the 4 900 RUB rung is the fix")
    print("  they attach no KB but do call          -> the assistant answers from nothing; KB onboarding is urgent")


async def main() -> None:
    parser = argparse.ArgumentParser(description="Signup -> activation -> paid funnel, read-only.")
    parser.add_argument("--days", type=int, default=90)
    args = parser.parse_args()
    report(await collect(args.days), args.days)


if __name__ == "__main__":
    asyncio.run(main())

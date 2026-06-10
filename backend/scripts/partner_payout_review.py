import argparse
import asyncio
import sys
from collections import defaultdict
from uuid import UUID

from sqlalchemy import select

from src.enums.common import WorkspaceRoleEnum
from src.infrastructure.db import db_context
from src.models.billing import LegalEntityProfile, PaymentMethod
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership

# Free mailbox providers: a partner and a client sharing one of these domains is coincidence,
# not a self-referral signal — only shared corporate domains count.
PUBLIC_EMAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yandex.ru",
        "yandex.com",
        "ya.ru",
        "mail.ru",
        "bk.ru",
        "inbox.ru",
        "list.ru",
        "internet.ru",
        "rambler.ru",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "yahoo.com",
        "icloud.com",
        "me.com",
        "proton.me",
        "protonmail.com",
        "vk.com",
    }
)


def _domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower()


async def _load_signals(db, workspace_ids: set[UUID]):
    owners: dict[UUID, set[str]] = defaultdict(set)
    rows = await db.execute(
        select(WorkspaceMembership.workspace_id, User.email)
        .join(User, User.id == WorkspaceMembership.user_id)
        .where(WorkspaceMembership.workspace_id.in_(workspace_ids))
        .where(WorkspaceMembership.role == WorkspaceRoleEnum.OWNER)
    )
    for ws_id, email in rows:
        owners[ws_id].add(email.lower())

    rows = await db.execute(
        select(LegalEntityProfile.workspace_id, LegalEntityProfile.tax_id).where(
            LegalEntityProfile.workspace_id.in_(workspace_ids)
        )
    )
    tax_ids: dict[UUID, str] = dict(rows.all())

    cards: dict[UUID, set[tuple]] = defaultdict(set)
    rows = await db.execute(
        select(
            PaymentMethod.workspace_id,
            PaymentMethod.card_brand,
            PaymentMethod.card_last_four,
            PaymentMethod.card_expiry_month,
            PaymentMethod.card_expiry_year,
        ).where(PaymentMethod.workspace_id.in_(workspace_ids))
    )
    for ws_id, brand, last4, month, year in rows:
        if brand and last4 and month and year:
            cards[ws_id].add((brand, last4, month, year))

    return owners, tax_ids, cards


def _signals(partner_id: UUID, referred_id: UUID, owners, tax_ids, cards) -> list[str]:
    flags = []
    p_tax, r_tax = tax_ids.get(partner_id), tax_ids.get(referred_id)
    if p_tax and p_tax == r_tax:
        flags.append(f"SAME_TAX_ID (ИНН {p_tax})")
    shared_emails = owners[partner_id] & owners[referred_id]
    if shared_emails:
        flags.append(f"OWNER_EMAIL ({', '.join(sorted(shared_emails))})")
    else:
        shared_domains = {_domain(e) for e in owners[partner_id]} & {_domain(e) for e in owners[referred_id]}
        shared_domains -= PUBLIC_EMAIL_DOMAINS
        if shared_domains:
            flags.append(f"OWNER_DOMAIN ({', '.join(sorted(shared_domains))})")
    shared_cards = cards[partner_id] & cards[referred_id]
    if shared_cards:
        brand, last4, month, year = next(iter(shared_cards))
        flags.append(f"CARD_MATCH ({brand} •{last4} {month:02d}/{year % 100:02d})")
    return flags


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Review partner referrals for self-referral signals (§7.9).")
    parser.add_argument("--partner-workspace-id", type=UUID, default=None, help="Review a single partner only")
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    async with db_context() as db:
        query = select(Workspace).where(Workspace.partner_id.is_not(None))
        if args.partner_workspace_id:
            query = query.where(Workspace.partner_id == args.partner_workspace_id)
        referred = list((await db.execute(query)).scalars())
        if not referred:
            print("No referred workspaces to review.")
            return 0

        by_partner: dict[UUID, list[Workspace]] = defaultdict(list)
        for ws in referred:
            by_partner[ws.partner_id].append(ws)

        partners = {
            ws.id: ws for ws in (await db.execute(select(Workspace).where(Workspace.id.in_(by_partner)))).scalars()
        }
        all_ids = set(by_partner) | {ws.id for ws in referred}
        owners, tax_ids, cards = await _load_signals(db, all_ids)

        flagged = 0
        for partner_id, group in sorted(by_partner.items(), key=lambda kv: str(kv[0])):
            partner = partners[partner_id]
            print(f"\nPartner «{partner.name}» ({partner_id}) — {len(group)} referred workspace(s)")
            clean = 0
            for ws in group:
                flags = _signals(partner_id, ws.id, owners, tax_ids, cards)
                if flags:
                    flagged += 1
                    print(f"  FLAG «{ws.name}» ({ws.id}): {'; '.join(flags)}")
                else:
                    clean += 1
            print(f"  clean: {clean}")

        if flagged:
            print(f"\n{flagged} flagged pair(s). §7.9: self-referral commissions are voidable — review before paying.")
        else:
            print("\nNo self-referral signals found.")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_run(_parse_args())))

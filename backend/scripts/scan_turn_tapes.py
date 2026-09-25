import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

import orjson
from sqlalchemy import select

from src.handlers.call_helpers.turn_tape import TapeAnomaly, tape_anomalies
from src.infrastructure.db import db_context
from src.models.call import Call
from src.utils.time_utils import utcnow

INVARIANT_PREFIX = "invariant_"
REPORTED_CALLS_PER_KIND = 10


@dataclass(frozen=True)
class FlaggedCall:
    call_id: UUID
    anomalies: list[TapeAnomaly]
    tripwires: dict[str, int]


def tripwires_of(cost_details: dict | None) -> dict[str, int]:
    compensations = (cost_details or {}).get("compensations") or {}
    return {kind: count for kind, count in compensations.items() if kind.startswith(INVARIANT_PREFIX)}


async def scan(hours: float) -> tuple[int, list[FlaggedCall]]:
    since = utcnow() - timedelta(hours=hours)
    async with db_context() as db:
        rows = (
            await db.execute(
                select(Call.id, Call.turn_tape, Call.cost_details)
                .where(Call.ended_at >= since, Call.turn_tape.isnot(None))
                .order_by(Call.ended_at)
            )
        ).all()
    flagged = []
    for row in rows:
        anomalies = tape_anomalies(row.turn_tape)
        tripwires = tripwires_of(row.cost_details)
        if anomalies or tripwires:
            flagged.append(FlaggedCall(row.id, anomalies, tripwires))
    return len(rows), flagged


async def call_record(call_id: UUID) -> dict | None:
    async with db_context() as db:
        row = (await db.execute(select(Call.turn_tape, Call.cost_details).where(Call.id == call_id))).one_or_none()
    if row is None or row.turn_tape is None:
        return None
    return {
        "leg": "telephony",
        "call_id": str(call_id),
        "anomalies": sorted({anomaly.kind.value for anomaly in tape_anomalies(row.turn_tape)}),
        "tripwires": tripwires_of(row.cost_details),
        "turn_tape": row.turn_tape,
    }


def report(scanned: int, flagged: list[FlaggedCall], hours: float) -> None:
    kinds: dict[str, list[UUID]] = {}
    for call in flagged:
        for kind in sorted({anomaly.kind.value for anomaly in call.anomalies} | set(call.tripwires)):
            kinds.setdefault(kind, []).append(call.call_id)
    print(f"{scanned} calls with a turn tape in the last {hours:g} h, {len(flagged)} flagged")
    for kind, calls in sorted(kinds.items(), key=lambda item: -len(item[1])):
        shown = ", ".join(str(call_id) for call_id in calls[:REPORTED_CALLS_PER_KIND])
        print(f"{kind}: {len(calls)} — {shown}{' …' if len(calls) > REPORTED_CALLS_PER_KIND else ''}")
    counts = Counter(anomaly.kind.value for call in flagged for anomaly in call.anomalies)
    if counts:
        print("anomalies by occurrence:", ", ".join(f"{kind}={count}" for kind, count in counts.most_common()))


async def run(args: argparse.Namespace) -> None:
    if args.call is not None:
        record = await call_record(args.call)
        if record is None:
            raise SystemExit(f"call {args.call} has no turn tape")
        print(orjson.dumps(record).decode())
        return
    scanned, flagged = await scan(args.hours)
    report(scanned, flagged, args.hours)


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan recent calls' turn tapes for anomalies and engine tripwires")
    parser.add_argument("--hours", type=float, default=24.0, help="How far back to scan")
    parser.add_argument("--call", type=UUID, help="Print one call's tape record as JSON instead of scanning")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()

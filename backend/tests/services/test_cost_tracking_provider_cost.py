import ast
import inspect
from pathlib import Path

from sqlalchemy import select

from src import services
from src.enums.billing import CostCategoryEnum
from src.models.cost_event import CostEvent
from src.services.cost_tracking import record_rental_cost

SRC = Path(inspect.getfile(services)).resolve().parents[1]
COST_PRIMITIVE = "services/cost_tracking.py"


def rental_cost_constructions() -> list[str]:
    found = []
    for path in SRC.rglob("*.py"):
        if str(path).endswith(COST_PRIMITIVE):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "CostEvent"):
                continue
            for kw in node.keywords:
                if kw.arg != "category":
                    continue
                rendered = ast.unparse(kw.value)
                if CostCategoryEnum.PHONE_NUMBER_RENTAL.name in rendered:
                    found.append(f"{path.relative_to(SRC.parent)}:{node.lineno}")
    return found


def test_only_the_cost_primitive_records_a_rental_fee():
    assert rental_cost_constructions() == []


async def test_a_refund_is_recorded_as_a_negative_fee_not_a_missing_row(db_session, test_user):

    phone_id = test_user.workspace_id
    record_rental_cost(db_session, test_user.workspace_id, phone_id, 21_000, "monthly_renewal", "exolve")
    record_rental_cost(db_session, test_user.workspace_id, phone_id, -21_000, "rental_attach_compensation", "exolve")
    await db_session.flush()
    result = await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id))
    events = result.scalars().all()

    assert sorted(e.amount_minor for e in events) == [-21_000, 21_000]
    assert {e.category for e in events} == {CostCategoryEnum.PHONE_NUMBER_RENTAL.value}

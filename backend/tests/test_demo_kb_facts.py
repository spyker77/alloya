import re
from pathlib import Path

from src.integrations.registry import all_providers
from src.services.partner import PARTNER_TIERS, STARTER_BONUS_DAYS, STARTER_BONUS_PCT
from src.services.plan_catalog import PLAN_CATALOG

DEMO_KB = Path(__file__).resolve().parents[2] / "about-alloya.md"
RU_PLAN_NAMES = {"sprout": "Росток", "tree": "Дерево", "oasis": "Оазис"}


def _digits(chunk: str) -> set[int]:
    return {int(n) for n in re.findall(r"\d+", re.sub(r"[  \s](?=\d)", "", chunk))}


def test_the_hand_uploaded_demo_kb_quotes_the_real_prices():
    assert DEMO_KB.exists()
    text = DEMO_KB.read_text(encoding="utf-8")
    flat = re.sub(r"\s+", " ", text)

    active = [spec for spec in PLAN_CATALOG if spec.is_active]
    assert len(active) >= 3

    bullets = [chunk.split("\n\n")[0] for chunk in re.split(r"\n(?=- )", text)]
    checked = []
    for spec in active:
        ru_name = RU_PLAN_NAMES[spec.slug]
        bullet = next((b for b in bullets if f"**{ru_name}**" in b and "₽" in b), None)
        assert bullet
        expected = {spec.monthly_price // 100, spec.included_minutes, spec.price_per_extra_minute // 100}
        assert _digits(bullet) == expected
        checked.append(ru_name)
    assert len(checked) == len(active)

    trial = next(spec for spec in PLAN_CATALOG if spec.slug == "trial")
    assert f"{trial.included_minutes} бесплатных минут" in flat

    overages = sorted(spec.price_per_extra_minute // 100 for spec in active)
    assert f"от {overages[0]} до {overages[-1]}" in flat


def test_the_hand_uploaded_demo_kb_states_the_real_partner_terms():
    text = DEMO_KB.read_text(encoding="utf-8")
    flat = re.sub(r"[\s ]+", " ", text)

    for _key, pct, threshold in PARTNER_TIERS:
        assert f"{pct}%" in flat, f"partner tier {pct}% is missing from the demo KB"
        if threshold:
            rubles = threshold // 100
            assert _digits(flat) & {rubles}, f"the {pct}% tier threshold {rubles} is missing from the demo KB"

    assert f"{STARTER_BONUS_PCT}%" in flat
    assert STARTER_BONUS_DAYS in _digits(flat)


def test_the_hand_uploaded_demo_kb_does_not_claim_unready_integrations():
    text = DEMO_KB.read_text(encoding="utf-8")
    unready = [spec.provider.value for spec in all_providers() if not spec.ready]
    assert unready, "every provider is ready — this guard is now vacuous and must be rewritten"

    claimed = [name for name in ("уже доступн", "уже работа", "подключите прямо сейчас") if name in text.lower()]

    assert claimed == [], f"the demo KB claims shipped integrations while {len(unready)} are gated off"
    assert "на подходе" in text

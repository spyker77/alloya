import re
from pathlib import Path

from src.enums.notification import NotificationChannelKindEnum
from src.integrations.registry import all_providers
from src.services.demo import DEMO_ASSISTANT_SYSTEM_PROMPT
from src.services.knowledge import SUPPORTED_MIMES
from src.services.partner import PARTNER_TIERS, STARTER_BONUS_DAYS, STARTER_BONUS_PCT
from src.services.plan_catalog import PLAN_CATALOG, PLAN_NAME_RU

DEMO_KB = Path(__file__).resolve().parents[3] / "about-alloya.md"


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
        ru_name = PLAN_NAME_RU[spec.tier]
        bullet = next((b for b in bullets if f"**{ru_name}**" in b and ("₽" in b or "рублей" in b)), None)
        assert bullet
        expected = {spec.monthly_price // 100, spec.included_minutes, spec.price_per_extra_minute // 100}
        assert _digits(bullet) == expected
        for sentence in re.split(r"[.!?]\s+", flat):
            if f"«{ru_name}»" in sentence and "в месяц" in sentence:
                assert _digits(sentence) <= expected
        checked.append(ru_name)
    assert len(checked) == len(active)

    trial = next(spec for spec in PLAN_CATALOG if spec.slug == "trial")
    assert f"{trial.included_minutes} бесплатных минут" in flat

    overages = sorted(spec.price_per_extra_minute // 100 for spec in active)
    assert f"от {overages[0]} до {overages[-1]}" in flat


def test_the_hand_uploaded_demo_kb_states_the_real_partner_terms():
    text = DEMO_KB.read_text(encoding="utf-8")
    flat = re.sub(r"[\s ]+", " ", text)

    for tier in PARTNER_TIERS:
        pct, threshold = tier.pct, tier.threshold_minor
        assert f"{pct}%" in flat
        if threshold:
            rubles = threshold // 100
            assert _digits(flat) & {rubles}

    assert f"{STARTER_BONUS_PCT}%" in flat
    assert STARTER_BONUS_DAYS in _digits(flat)


def test_the_hand_uploaded_demo_kb_does_not_claim_unready_integrations():
    text = DEMO_KB.read_text(encoding="utf-8")
    providers = all_providers()
    assert providers

    section = next(part for part in text.lower().split("\n### ") if "коннектор" in part.split("\n", 1)[0])
    sentences = re.split(r"(?<=[.!?])\s+", " ".join(section.split()).replace("битрикс24", "bitrix24"))
    (readiness,) = [sentence for sentence in sentences if sentence.endswith("в разработке.")]
    for spec in providers:
        statements = [s for s in sentences if "коннектор" in s and spec.provider.value in s]
        if spec.ready:
            assert readiness not in statements, spec.provider
        else:
            assert statements == [readiness], spec.provider
    for sentence in sentences:
        if any(claim in sentence for claim in ("уже доступ", "уже работа", "подключите прямо сейчас")):
            assert any(spec.ready and spec.provider.value in sentence for spec in providers), sentence
    assert "ритейл си-ар-эм" in section and "биново" in section


def test_the_demo_kb_explains_both_mcp_directions_and_the_openclaw_first_outcome():
    text = DEMO_KB.read_text(encoding="utf-8")
    assert "Ваш агент → аллоя" in text
    assert "Ассистент аллои → ваша система" in text
    assert "https://alloya.ru/mcp/openclaw" in text
    openclaw = text.split("### Как подключить личного агента OpenClaw", 1)[1].split("\n### ", 1)[0]
    assert "попросить агента показать список ассистентов" in openclaw
    assert "никому не звонит" in openclaw
    assert "API-ключи" in text
    assert "голосовой ассистент аллои" in text
    assert "никому не звонит" in text


def test_the_demo_kb_does_not_exempt_customers_from_personal_data_obligations():
    text = DEMO_KB.read_text(encoding="utf-8")
    assert "регистрация в Роскомнадзоре клиенту не нужны" not in text
    assert "не освобождает" in text
    assert "абсолютной гарантии отсутствия" in text
    assert "Никакой настройки безопасности" not in text


PROVIDER_KB_MARKERS = {
    "yclients": "yclients",
    "amocrm": "amocrm",
    "bitrix24": "битрикс24",
    "retailcrm": "retailcrm",
    "iiko": "iiko",
    "bnovo": "bnovo",
}


def test_the_demo_kb_names_every_integration_provider():
    flat = DEMO_KB.read_text(encoding="utf-8").lower().replace(" ", "")
    registered = {spec.provider.value for spec in all_providers()}
    assert registered == set(PROVIDER_KB_MARKERS)
    for marker in PROVIDER_KB_MARKERS.values():
        assert marker in flat


def test_the_demo_kb_names_every_supported_upload_format():
    flat = DEMO_KB.read_text(encoding="utf-8").lower()
    for ext in SUPPORTED_MIMES:
        assert ext.lstrip(".") in flat


def test_the_demo_kb_names_every_owner_notification_channel():
    flat = DEMO_KB.read_text(encoding="utf-8").lower()
    channel_markers = {
        NotificationChannelKindEnum.EMAIL: "почт",
        NotificationChannelKindEnum.TELEGRAM: "telegram",
        NotificationChannelKindEnum.MAX: "max",
        NotificationChannelKindEnum.PUSH: "на устройство",
    }
    assert set(channel_markers) == set(NotificationChannelKindEnum)
    for marker in channel_markers.values():
        assert marker in flat


def test_the_demo_kb_never_offers_an_annual_plan():
    flat = re.sub(r"\s+", " ", DEMO_KB.read_text(encoding="utf-8"))
    assert "2 месяца бесплатно" not in flat
    assert "при оплате за год" not in flat.lower()
    assert "годов" not in flat.lower()


def test_the_demo_kb_never_overclaims_latency():
    flat = DEMO_KB.read_text(encoding="utf-8").lower()
    for overclaim in (
        "меньше чем за секунду",
        "долю секунды",
        "доли секунды",
        "миллисекунд",
        "мгновенно",
        "без задержек",
    ):
        assert overclaim not in flat
    assert "может занять несколько секунд" in flat


def test_the_demo_corpus_never_hands_the_model_a_masculine_self_reference():
    sources = {
        "about-alloya.md": re.sub(r"\s+", " ", DEMO_KB.read_text(encoding="utf-8")),
        "services/demo.py:DEMO_ASSISTANT_SYSTEM_PROMPT": re.sub(r"\s+", " ", DEMO_ASSISTANT_SYSTEM_PROMPT),
    }
    for text in sources.values():
        assert "ассистент сам" not in text


def test_the_demo_prompt_states_the_brand_names_gender_with_an_example():
    flat = re.sub(r"\s+", " ", DEMO_ASSISTANT_SYSTEM_PROMPT)

    assert "женского рода" in flat
    assert "аллоя сама" in flat

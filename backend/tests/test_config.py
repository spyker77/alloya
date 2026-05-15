from src.config import Config


def _config(**kwargs) -> Config:
    return Config(_env_file=None, **kwargs)


def test_mailboxes_derived_from_email_domain():
    cfg = _config(EMAIL_DOMAIN="alloya.by")
    assert cfg.EMAIL_HELLO == "hello@alloya.by"
    assert cfg.EMAIL_SUPPORT == "support@alloya.by"
    assert cfg.EMAIL_DEMO == "demo@alloya.by"
    assert cfg.EMAIL_BILLING == "billing@alloya.by"
    assert cfg.EMAIL_PRIVACY == "privacy@alloya.by"


def test_privacy_terms_urls_derived_from_base_url():
    cfg = _config(PUBLIC_BASE_URL="https://alloya.by")
    assert cfg.PRIVACY_URL == "https://alloya.by/privacy"
    assert cfg.TERMS_URL == "https://alloya.by/terms"


def test_url_derivation_strips_trailing_slash():
    cfg = _config(PUBLIC_BASE_URL="https://alloya.kz/")
    assert cfg.PRIVACY_URL == "https://alloya.kz/privacy"
    assert cfg.TERMS_URL == "https://alloya.kz/terms"


def test_defaults_are_ru_shaped():
    cfg = _config()
    assert cfg.LEGAL_ENTITY_NAME == "ООО «Аллоя»"
    assert cfg.LEGAL_ENTITY_NAME_LATIN == "OOO Alloya"
    assert cfg.LEGAL_ENTITY_ADDRESS == "Санкт-Петербург"
    assert cfg.EMAIL_DOMAIN == "alloya.ru"
    assert cfg.EMAIL_HELLO == "hello@alloya.ru"

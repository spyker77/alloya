from src.security.disposable_email import is_disposable_email


def test_blocks_known_disposable_domains():
    assert is_disposable_email("abuse@mailinator.com")
    assert is_disposable_email("x@temp-mail.ru")
    assert is_disposable_email("y@yopmail.com")


def test_blocks_wildcard_subdomains():
    assert is_disposable_email("user@anything.mailinator.com")
    assert is_disposable_email("user@me.33mail.com")


def test_case_insensitive():
    assert is_disposable_email("Abuse@MAILINATOR.COM")


def test_allows_regular_providers():
    assert not is_disposable_email("user@gmail.com")
    assert not is_disposable_email("user@yandex.ru")
    assert not is_disposable_email("user@corp-domain.ru")


def test_allows_privacy_relays():
    # Legitimate privacy users — deliberately not screened.
    assert not is_disposable_email("user@simplelogin.io")
    assert not is_disposable_email("user@duck.com")
    assert not is_disposable_email("user@mozmail.com")


def test_no_false_positive_on_lookalike_suffix():
    assert not is_disposable_email("user@notmailinator.ru")
    assert not is_disposable_email("user@mailinator.com.example.org")

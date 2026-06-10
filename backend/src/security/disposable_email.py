# Primary domains of major disposable-email providers — first-line screening, not exhaustive.
# Privacy relays legitimate users choose (SimpleLogin, addy.io, Firefox Relay, duck.com) are NOT listed.
DISPOSABLE_DOMAINS: frozenset[str] = frozenset(
    {
        # mailinator family
        "mailinator.com",
        "mailinator.net",
        "mailinator.org",
        "binkmail.com",
        "devnullmail.com",
        "sogetthis.com",
        "spamherelots.com",
        "suremail.info",
        "zippymail.info",
        # guerrillamail family
        "guerrillamail.com",
        "guerrillamail.net",
        "guerrillamail.org",
        "guerrillamail.biz",
        "guerrillamail.de",
        "guerrillamail.info",
        "guerrillamailblock.com",
        "grr.la",
        "sharklasers.com",
        "pokemail.net",
        "spam4.me",
        # yopmail family
        "yopmail.com",
        "yopmail.fr",
        "yopmail.net",
        # temp-mail family
        "temp-mail.org",
        "temp-mail.ru",
        "temp-mail.io",
        "tempmail.plus",
        "tempmailo.com",
        "tempail.com",
        "tempr.email",
        "tempinbox.com",
        # mail.tm family
        "mail.tm",
        "mail.gw",
        # 1secmail family
        "1secmail.com",
        "1secmail.org",
        "1secmail.net",
        # dropmail family
        "dropmail.me",
        "10mail.org",
        "emltmp.com",
        "emlpro.com",
        # trashmail family
        "trashmail.com",
        "trashmail.de",
        "trashmail.me",
        "trashmail.net",
        "trash-mail.com",
        "kurzepost.de",
        # discard family
        "discard.email",
        "discardmail.com",
        "discardmail.de",
        # getnada family
        "getnada.com",
        "nada.email",
        "abyssmail.com",
        "inboxbear.com",
        "getairmail.com",
        # moakt family
        "moakt.com",
        "moakt.cc",
        "tmail.ws",
        "tmails.net",
        "disbox.net",
        # generator.email family
        "generator.email",
        "emailfake.com",
        "email-fake.com",
        "fakemailgenerator.com",
        # spambog family
        "spambog.com",
        "spambog.de",
        "spambog.ru",
        # standalone
        "10minutemail.com",
        "10minutemail.net",
        "33mail.com",
        "anonbox.net",
        "burnermail.io",
        "crazymailing.com",
        "dispostable.com",
        "disposablemail.com",
        "emailondeck.com",
        "etempmail.com",
        "etempmail.net",
        "fakeinbox.com",
        "harakirimail.com",
        "inboxes.com",
        "inboxkitten.com",
        "mailcatch.com",
        "maildrop.cc",
        "mailforspam.com",
        "mailnesia.com",
        "mailpoof.com",
        "mailsac.com",
        "mintemail.com",
        "mohmal.com",
        "mytemp.email",
        "spamgourmet.com",
        "spoofmail.de",
        "throwawaymail.com",
    }
)


def is_disposable_email(email: str) -> bool:
    domain = email.rsplit("@", 1)[-1].strip().lower().rstrip(".")
    parts = domain.split(".")
    return any(".".join(parts[i:]) in DISPOSABLE_DOMAINS for i in range(len(parts) - 1))

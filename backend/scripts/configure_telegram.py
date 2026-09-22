import argparse
import asyncio
import json
from urllib.parse import urlsplit

import httpx2

from src.config import CONFIG
from src.notifications.base import NotificationConfigError, NotificationError
from src.notifications.telegram.client import TelegramBotClient


async def configure_telegram(base_url: str, apply: bool) -> int:
    parsed = urlsplit(base_url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise NotificationConfigError("Use a public HTTPS origin without credentials, path, query or fragment")
    username = CONFIG.TELEGRAM_BOT_USERNAME.strip().lstrip("@")
    secret = CONFIG.TELEGRAM_WEBHOOK_SECRET
    if (
        not username
        or not secret
        or len(secret) > 256
        or any(not char.isascii() or not (char.isalnum() or char in "_-") for char in secret)
    ):
        raise NotificationConfigError("Configure the bot username and a valid webhook secret")

    client = TelegramBotClient(CONFIG.TELEGRAM_BOT_TOKEN, CONFIG.TELEGRAM_PROXY_URL)
    bot = await client.get_me()
    if bot.get("username", "").lower() != username.lower():
        raise NotificationConfigError("Configured username does not belong to this bot token")

    endpoint = base_url.rstrip("/") + "/api/webhook/notifications/telegram"
    async with httpx2.AsyncClient(timeout=8) as http:
        unsigned = await http.post(endpoint, json={})
        signed = await http.post(endpoint, json={}, headers={"X-Telegram-Bot-Api-Secret-Token": secret})
    if unsigned.status_code != 403 or signed.status_code != 200:
        raise NotificationConfigError(
            f"Webhook authentication check failed: unsigned={unsigned.status_code}, signed={signed.status_code}"
        )

    info = await client.get_webhook_info()
    if info.get("url") not in ("", endpoint):
        raise NotificationConfigError("Another webhook is registered; reconcile its environment before replacing it")
    if apply:
        await client.set_webhook(endpoint, secret)
        info = await client.get_webhook_info()
    allowed_updates = info.get("allowed_updates") or []
    configured = info.get("url") == endpoint and (not allowed_updates or "message" in allowed_updates)
    print(
        json.dumps(
            {
                "bot": username,
                "webhook": info.get("url"),
                "configured": configured,
                "pending_updates": info.get("pending_update_count"),
                "last_error": info.get("last_error_message"),
            }
        )
    )
    return 0 if configured else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify Telegram delivery configuration; registration requires --apply"
    )
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        return asyncio.run(configure_telegram(args.base_url, args.apply))
    except NotificationError as exc:
        print(str(exc))
    except httpx2.HTTPError as exc:
        print(f"Webhook connection check failed: {type(exc).__name__}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

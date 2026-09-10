import argparse
import asyncio
import sys

from src.config import CONFIG
from src.infrastructure.email import send_email
from src.logging_config import setup_logging


async def main():
    parser = argparse.ArgumentParser(description="Check Postbox email submission")
    parser.add_argument("--to", required=True, help="Recipient email address")
    parser.add_argument("--reply-to", default=None, help="Reply-To address (optional)")
    parser.add_argument("--subject", default="Проверка почты — аллоя", help="Email subject")
    args = parser.parse_args()
    setup_logging()

    if not CONFIG.POSTBOX_ACCESS_KEY or not CONFIG.POSTBOX_SECRET_KEY:
        print("POSTBOX_ACCESS_KEY and POSTBOX_SECRET_KEY are required in .env")
        sys.exit(1)

    if not CONFIG.EMAIL_ENABLED:
        print("EMAIL_ENABLED is false; no email submitted")
        sys.exit(1)

    html = """\
    <div style="font-family: sans-serif; max-width: 480px; margin: 0 auto; padding: 24px;">
      <h2 style="color: #1a1a2e;">Почта аллоя работает</h2>
      <p>Это проверочное письмо через Yandex Cloud Postbox. Отвечать на него не нужно.</p>
      <p style="color: #888; font-size: 12px; margin-top: 32px;">
        Sent from the manual test script <code>check_email.py</code>.
      </p>
    </div>
    """

    print(f"📧 Sending test email to {args.to}...")
    if args.reply_to:
        print(f"   Reply-To: {args.reply_to}")

    success = await send_email(
        to=args.to,
        subject=args.subject,
        html=html,
        reply_to=args.reply_to,
    )

    if success:
        print("Postbox accepted the email. Inbox delivery is not yet verified.")
        print("Check inbox/spam and Authentication-Results: SPF, DKIM and DMARC.")
    else:
        print("❌ Failed to send email. Check the logs above for details.")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())

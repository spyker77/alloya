"""Test UniOne email sending locally.

Usage:
    # Requires UNIONE_API_KEY env var (get from https://go1.unisender.ru).
    # No public domain needed — only the sender domain must be verified in UniOne.

    uv run python tests/manual/check_email.py --to your@email.com
    uv run python tests/manual/check_email.py --to your@email.com --reply-to support@example.com
    uv run python tests/manual/check_email.py --to your@email.com --subject "Custom subject"
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

# Ensure the backend package root is on sys.path.
_BACKEND_ROOT = str(Path(__file__).resolve().parents[2])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)


async def main():
    parser = argparse.ArgumentParser(description="Test UniOne email sending")
    parser.add_argument("--to", required=True, help="Recipient email address")
    parser.add_argument("--reply-to", default=None, help="Reply-To address (optional)")
    parser.add_argument("--subject", default="Alloya — Test Email", help="Email subject")
    args = parser.parse_args()

    # Ensure required env vars are set before importing config.
    if not os.environ.get("UNIONE_API_KEY"):
        print("❌ UNIONE_API_KEY env var is required")
        print("   Export it: export UNIONE_API_KEY='your-api-key'")
        sys.exit(1)

    # Force email enabled for this test.
    os.environ.setdefault("EMAIL_ENABLED", "true")

    from src.infrastructure.email import send_email

    html = """\
    <div style="font-family: sans-serif; max-width: 480px; margin: 0 auto; padding: 24px;">
      <h2 style="color: #1a1a2e;">Alloya — Test Email</h2>
      <p>If you see this, UniOne email delivery is working correctly.</p>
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
        print("✅ Email sent successfully! Check your inbox.")
    else:
        print("❌ Failed to send email. Check the logs above for details.")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())

import base64
import os
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile


def main() -> None:
    root = Path(__file__).resolve().parents[2]
    template = (root / ".env.example").read_text(encoding="utf-8")
    keys = {
        "SECRET_KEY": secrets.token_urlsafe(48),
        "INTERNAL_API_KEY": secrets.token_urlsafe(32),
        "INTEGRATION_ENCRYPTION_KEY_V1": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
    }
    for name, value in keys.items():
        blank = f"\n{name}=\n"
        if template.count(blank) != 1:
            raise SystemExit(f"Expected one empty {name} in .env.example")
        template = template.replace(blank, f"\n{name}={value}\n")

    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, prefix=".env.", suffix=".local") as draft:
        draft.write(template)
        draft.flush()
        try:
            os.link(draft.name, root / ".env")
        except FileExistsError:
            print("Using existing .env")
            return
    print("Created .env for the local dashboard")


if __name__ == "__main__":
    main()

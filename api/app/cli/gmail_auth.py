"""One-time Gmail OAuth consent (Desktop client, test mode). Opens a browser.

Usage: python -m app.cli.gmail_auth
Needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in the environment.
"""

from __future__ import annotations

from app.config import Settings
from app.mail.gmail import authorize_interactive


def main() -> None:
    settings = Settings.from_env()
    authorize_interactive(settings)
    print(f"Gmail token stored at {settings.gmail_token_path}")


if __name__ == "__main__":
    main()

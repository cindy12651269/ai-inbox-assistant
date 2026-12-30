"""Sign in to the Outlook mailbox once and store the token at OUTLOOK_TOKEN_PATH.

Usage: python -m app.cli.outlook_auth
"""

from __future__ import annotations

from functools import partial

from app.config import Settings
from app.mail.outlook_auth import OutlookAuthError, authorize_device


def main() -> None:
    settings = Settings.from_env()
    if not settings.outlook_client_id:
        raise SystemExit("error: OUTLOOK_CLIENT_ID is not set")
    try:
        authorize_device(
            settings.outlook_client_id, settings.outlook_token_path, say=partial(print, flush=True)
        )
    except OutlookAuthError as exc:
        raise SystemExit(f"error: {exc}") from None
    print(f"signed in; token stored at {settings.outlook_token_path}")


if __name__ == "__main__":
    main()

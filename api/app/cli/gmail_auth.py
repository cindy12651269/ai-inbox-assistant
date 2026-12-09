"""One-time Gmail OAuth consent (Desktop client, test mode). Opens a browser.

Usage:
    python -m app.cli.gmail_auth           # consent (again); asks for gmail.readonly and gmail.send
    python -m app.cli.gmail_auth --check   # print the granted scope names only, never the token

Needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in the environment.
"""

from __future__ import annotations

import argparse

from app.config import Settings
from app.mail.gmail import SEND_SCOPE, authorize_interactive, granted_scope_names


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="print granted scopes and exit")
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    if args.check:
        scopes = granted_scope_names(settings)
        for scope in scopes:
            print(scope)
        print("gmail.send granted" if SEND_SCOPE in scopes else "gmail.send MISSING: run without --check")
        return
    authorize_interactive(settings)
    print(f"Gmail token stored at {settings.gmail_token_path}")


if __name__ == "__main__":
    main()

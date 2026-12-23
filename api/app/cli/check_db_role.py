"""Check the DATABASE_URL role before anything touches the database. Does nothing unless
APP_ENV=production.

Usage: python -m app.cli.check_db_role
"""

from __future__ import annotations

from app.config import Settings
from app.db.role_check import UnsafeRole, require_safe_role


def main() -> None:
    settings = Settings.from_env()
    if settings.app_env != "production":
        return
    try:
        require_safe_role(settings.database_url)
    except UnsafeRole as exc:
        raise SystemExit(f"error: database role check failed: {exc} (docs/deploy.md)") from None
    print("database role check passed")


if __name__ == "__main__":
    main()

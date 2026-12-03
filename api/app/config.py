"""Runtime settings, read from the process environment only.

Nothing here opens `.env`: Docker Compose injects it via `env_file`, and locally you export it in
your own shell (`set -a; source .env; set +a`).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TOKEN_PATH = Path(__file__).resolve().parent.parent / ".secrets" / "gmail_token.json"


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    google_client_id: str | None
    google_client_secret: str | None
    gmail_token_path: Path
    default_org_id: str

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ) if env is None else env
        return cls(
            database_url=env.get("DATABASE_URL") or None,
            google_client_id=env.get("GOOGLE_CLIENT_ID") or None,
            google_client_secret=env.get("GOOGLE_CLIENT_SECRET") or None,
            gmail_token_path=Path(env.get("GMAIL_TOKEN_PATH") or DEFAULT_TOKEN_PATH),
            default_org_id=env.get("DEFAULT_ORG_ID") or "demo",
        )

    def require_database_url(self) -> str:
        if not self.database_url:
            raise RuntimeError("DATABASE_URL is not set")
        return self.database_url

"""Runtime settings, read from the process environment only.

Nothing here opens `.env`: Docker Compose injects it via `env_file`, and locally you export it in
your own shell (`set -a; source .env; set +a`).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

DEFAULT_TOKEN_PATH = Path(__file__).resolve().parent.parent / ".secrets" / "gmail_token.json"


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    google_client_id: str | None
    google_client_secret: str | None
    gmail_token_path: Path
    default_org_id: str
    # LLM: LLM_PROVIDER=openai|ollama|baseline; unset means the offline keyword baseline.
    llm_provider: str | None = None
    llm_timeout_s: float = 60.0
    openai_api_key: str | None = None
    openai_model: str | None = None
    openai_base_url: str | None = None
    openai_input_usd_per_mtok: Decimal | None = None
    openai_output_usd_per_mtok: Decimal | None = None
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str | None = None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ) if env is None else env
        return cls(
            database_url=env.get("DATABASE_URL") or None,
            google_client_id=env.get("GOOGLE_CLIENT_ID") or None,
            google_client_secret=env.get("GOOGLE_CLIENT_SECRET") or None,
            gmail_token_path=Path(env.get("GMAIL_TOKEN_PATH") or DEFAULT_TOKEN_PATH),
            default_org_id=env.get("DEFAULT_ORG_ID") or "demo",
            llm_provider=(env.get("LLM_PROVIDER") or "").strip().lower() or None,
            llm_timeout_s=_positive_float(env, "LLM_TIMEOUT_SECONDS", 60.0),
            openai_api_key=env.get("OPENAI_API_KEY") or None,
            openai_model=env.get("OPENAI_MODEL") or None,
            openai_base_url=env.get("OPENAI_BASE_URL") or None,
            openai_input_usd_per_mtok=_price(env, "OPENAI_INPUT_USD_PER_MTOK"),
            openai_output_usd_per_mtok=_price(env, "OPENAI_OUTPUT_USD_PER_MTOK"),
            ollama_base_url=env.get("OLLAMA_BASE_URL") or "http://localhost:11434",
            ollama_model=env.get("OLLAMA_MODEL") or None,
        )

    def __repr__(self) -> str:
        # Never print the API key, e.g. in a traceback or a log line.
        key = "set" if self.openai_api_key else None
        return f"Settings(llm_provider={self.llm_provider!r}, openai_api_key={key!r}, ...)"

    def require_database_url(self) -> str:
        if not self.database_url:
            raise RuntimeError("DATABASE_URL is not set")
        return self.database_url


def _positive_float(env: dict[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number of seconds") from None
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _price(env: dict[str, str], name: str) -> Decimal | None:
    raw = env.get(name)
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"{name} must be a decimal USD amount") from None
    if not value.is_finite() or value < 0:
        raise ValueError(f"{name} must be a non-negative USD amount")
    return value

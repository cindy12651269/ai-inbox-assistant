"""Runtime settings, read from the process environment only.

Nothing here opens `.env`: Docker Compose injects it via `env_file`, and locally you export it in
your own shell (`set -a; source .env; set +a`).
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

# One LLM call never needs more than an hour; a bigger value is a typo (and would overflow the claim
# lease derived from it).
_MAX_TIMEOUT_S = 3600.0

DEFAULT_TOKEN_PATH = Path(__file__).resolve().parent.parent / ".secrets" / "gmail_token.json"


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    google_client_id: str | None
    google_client_secret: str | None
    gmail_token_path: Path
    default_org_id: str
    # LLM: LLM_PROVIDER=openai|ollama|baseline. Unset means the offline keyword baseline, unless
    # OPENAI_MODEL or OLLAMA_MODEL is set (then it is an error: see llm.factory.make_llm).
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
            database_url=_env(env, "DATABASE_URL"),
            google_client_id=_env(env, "GOOGLE_CLIENT_ID"),
            google_client_secret=_env(env, "GOOGLE_CLIENT_SECRET"),
            gmail_token_path=Path(_env(env, "GMAIL_TOKEN_PATH") or DEFAULT_TOKEN_PATH),
            default_org_id=_env(env, "DEFAULT_ORG_ID") or "demo",
            llm_provider=(_env(env, "LLM_PROVIDER") or "").lower() or None,
            llm_timeout_s=_positive_float(env, "LLM_TIMEOUT_SECONDS", 60.0),
            openai_api_key=_env(env, "OPENAI_API_KEY"),
            openai_model=_env(env, "OPENAI_MODEL"),
            openai_base_url=_env(env, "OPENAI_BASE_URL"),
            openai_input_usd_per_mtok=_price(env, "OPENAI_INPUT_USD_PER_MTOK"),
            openai_output_usd_per_mtok=_price(env, "OPENAI_OUTPUT_USD_PER_MTOK"),
            ollama_base_url=_env(env, "OLLAMA_BASE_URL") or "http://localhost:11434",
            ollama_model=_env(env, "OLLAMA_MODEL"),
        )

    def __repr__(self) -> str:
        # Never print the API key, e.g. in a traceback or a log line.
        key = "set" if self.openai_api_key else None
        return f"Settings(llm_provider={self.llm_provider!r}, openai_api_key={key!r}, ...)"

    def require_database_url(self) -> str:
        if not self.database_url:
            raise RuntimeError("DATABASE_URL is not set")
        return self.database_url


def _env(env: dict[str, str], name: str) -> str | None:
    """The stripped value, or None when the variable is missing, empty or only whitespace.

    `.env.example` lists every key with a blank value (`KEY=`), so a copied file must behave
    exactly like an unset one.
    """
    value = (env.get(name) or "").strip()
    return value or None


def _positive_float(env: dict[str, str], name: str, default: float) -> float:
    raw = _env(env, name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number of seconds") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number of seconds")
    if value > _MAX_TIMEOUT_S:
        raise ValueError(f"{name} must be at most {_MAX_TIMEOUT_S:.0f} seconds")
    return value


def _price(env: dict[str, str], name: str) -> Decimal | None:
    raw = _env(env, name)
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"{name} must be a decimal USD amount") from None
    if not value.is_finite() or value < 0:
        raise ValueError(f"{name} must be a non-negative USD amount")
    return value

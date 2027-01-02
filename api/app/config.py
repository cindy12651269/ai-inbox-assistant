"""Runtime settings, read from the process environment only.

Nothing here opens `.env`: Docker Compose injects it via `env_file`, and locally you export it in
your own shell (`set -a; source .env; set +a`).
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from app.domain.crm import check_token
from app.domain.extraction_push import signing_key, webhook_host
from app.domain.ids import is_valid_org_id
from app.domain.notices import is_sender
from app.domain.notify import valid_base_url, valid_webhook_url

# One LLM call never needs more than an hour; a bigger value is a typo (and would overflow the claim
# lease derived from it).
_MAX_TIMEOUT_S = 3600.0

MIN_SECRET_CHARS = 32
DEMO_MAX_OUTPUT_TOKENS = 1024
DEFAULT_TOKEN_PATH = Path(__file__).resolve().parent.parent / ".secrets" / "gmail_token.json"
DEFAULT_OUTLOOK_TOKEN_PATH = DEFAULT_TOKEN_PATH.parent / "outlook_token.json"
QUICKBOOKS_TOKEN_PATH = DEFAULT_TOKEN_PATH.parent / "quickbooks_token.json"


@dataclass(frozen=True)
class ImapSmtpSettings:
    """The IMAP/SMTP account. The passwords are SECRETS and are left out of repr."""

    imap_host: str
    imap_port: int
    imap_user: str
    imap_password: str = field(repr=False)
    imap_sent_folder: str | None
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str = field(repr=False)
    smtp_from: str


@dataclass(frozen=True)
class ExtractionWebhook:
    """Where one org's validated extractions go (ADR 0042). Only `host` may be shown."""

    url: str = field(repr=False)
    secret: str = field(repr=False)
    org_id: str
    host: str


@dataclass(frozen=True)
class CrmSettings:
    """The CRM that hears of one org's approved replies (ADR 0046). Only `provider` may be shown."""

    provider: str
    token: str = field(repr=False)
    org_id: str


@dataclass(frozen=True)
class NoticeSettings:
    """Emails to our own members through Resend (ADR 0047). The key is a SECRET."""

    api_key: str = field(repr=False)
    sender: str = field(repr=False)
    digest_hour: int  # UTC
    base_url: str  # of the web app, for the links


@dataclass(frozen=True)
class QuickBooksSettings:
    """One org's QuickBooks Online sandbox company (ADR 0048). The client secret is a SECRET, and so
    is the token file, which only app.accounting.quickbooks_auth reads."""

    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    company_id: str = field(repr=False)
    org_id: str
    token_path: Path = field(default=QUICKBOOKS_TOKEN_PATH, repr=False)


@dataclass(frozen=True)
class VoiceSettings:
    """The voice agent of one org (ADR 0049). The secret is the gateway's too."""

    secret: str = field(repr=False)
    org_id: str


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    google_client_id: str | None
    google_client_secret: str | None
    gmail_token_path: Path
    default_org_id: str
    # LLM: LLM_PROVIDER=openai|anthropic|ollama|baseline. Unset means the offline keyword baseline,
    # unless a provider's model is set (then it is an error: see llm.factory.make_llm).
    llm_provider: str | None = None
    llm_timeout_s: float = 60.0
    openai_api_key: str | None = None
    openai_model: str | None = None
    openai_base_url: str | None = None
    openai_input_usd_per_mtok: Decimal | None = None
    openai_output_usd_per_mtok: Decimal | None = None
    anthropic_api_key: str | None = None
    anthropic_model: str | None = None
    anthropic_base_url: str | None = None
    anthropic_input_usd_per_mtok: Decimal | None = None
    anthropic_output_usd_per_mtok: Decimal | None = None
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str | None = None
    ollama_vision_model: str | None = None  # for app.ocr.vision; no default
    # Tesseract page segmentation mode (ADR 0021). 6 drops large title lines; see the ADR.
    tesseract_psm: int = 4
    # Knowledge-base embeddings: EMBEDDING_PROVIDER=ollama|baseline (app.llm.embeddings).
    embedding_provider: str | None = None
    ollama_embedding_model: str | None = None
    # "production" turns on the database role check and requires SUPABASE_URL (app.main).
    app_env: str = "development"
    # The Supabase project whose sign-ins the review API accepts, e.g. https://abc.supabase.co.
    supabase_url: str | None = None
    # MAIL_PROVIDER=fake|gmail|imap|outlook. A real mailbox must be chosen explicitly.
    mail_provider: str = "fake"
    imap_smtp: ImapSmtpSettings | None = None  # set when the IMAP_* and SMTP_* settings are
    # The app registration's id (not a secret) and where the sign-in's token is kept.
    outlook_client_id: str | None = None
    outlook_token_path: Path = DEFAULT_OUTLOOK_TOKEN_PATH
    # The web form webhook (ADR 0032). The secret is the gateway's too; the org is never taken
    # from a request. Both or neither.
    form_secret: str | None = field(default=None, repr=False)
    form_org_id: str | None = None
    # The customer's webhook for validated extractions (ADR 0042). None in the public demo.
    extraction_webhook: ExtractionWebhook | None = None
    # The customer's CRM (ADR 0046). None in the public demo.
    crm: CrmSettings | None = None
    # Invoice notices and the daily digest for members. None in the public demo.
    notices: NoticeSettings | None = None
    # Invoices to a QuickBooks Online sandbox company. None in the public demo.
    quickbooks: QuickBooksSettings | None = None
    # The voice agent's webhook. None in the public demo, which has no route for it either.
    voice: VoiceSettings | None = None
    # How old a `sending` claim must be before reconcile may act on it (ADR 0007).
    send_lease_s: float = 600.0
    # How long the send layer waits for one provider call before recording send_unknown (ADR 0023).
    send_deadline_s: float = 120.0
    # Per LLM call. Unset means the provider's own limit, except in demo mode.
    llm_max_output_tokens: int | None = None
    llm_reasoning_effort: str | None = None  # low | medium | high, for reasoning models
    # Public demo (ADR 0015). DEMO_SECRET signs visitor cookies; set it on the host only.
    demo_mode: bool = False
    demo_secret: str | None = None
    demo_daily_cap: int = 25
    demo_requests_per_day: int = 75  # 75% of the 100 a day this Groq account allows
    demo_visitor_hourly_cap: int = 5
    demo_ttl_hours: int = 24
    demo_tokens_per_day: int = 140_000  # 70% of Groq's free 200K
    demo_tokens_per_minute: int = 7_500  # the free tier allows 8K
    demo_reserve_tokens: int = 3_500  # measured, see ADR 0015
    # Slack incoming webhook for urgent messages and new tasks (ADR 0022). A SECRET: it comes from
    # the environment only and is never logged. Unset means no notifications.
    slack_webhook_url: str | None = None
    # Where a notice links to, e.g. https://inbox.example.com. Unset means no link.
    app_base_url: str | None = None
    # Stripe, test mode only (task 2.3). The first two are SECRETS. Billing needs all three and
    # APP_BASE_URL; with any unset it answers 503, and the Free cap still applies.
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_price_pro: str | None = None
    # How many reverse proxies in front of the app add to X-Forwarded-For. 0: use the socket address.
    demo_proxy_hops: int = 0

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ) if env is None else env
        demo_mode = (_env(env, "DEMO_MODE") or "").lower() == "true"
        secret = _env(env, "DEMO_SECRET")
        if demo_mode and len(secret or "") < MIN_SECRET_CHARS:
            raise ValueError(f"DEMO_MODE=true needs DEMO_SECRET of at least {MIN_SECRET_CHARS} characters")
        form_secret, form_org_id = _form(env)
        app_env = (_env(env, "APP_ENV") or "development").lower()
        extraction_webhook = _extraction_webhook(env, production=app_env == "production")
        crm = _crm(env, production=app_env == "production")
        notices = _notices(env)
        quickbooks = _quickbooks(env)
        voice = _voice(env)
        mail_provider = _choice(env, "MAIL_PROVIDER", ("fake", "gmail", "imap", "outlook"), "fake")
        max_output = _positive_int(env, "LLM_MAX_OUTPUT_TOKENS", DEMO_MAX_OUTPUT_TOKENS if demo_mode else 0)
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
            anthropic_api_key=_env(env, "ANTHROPIC_API_KEY"),
            anthropic_model=_env(env, "ANTHROPIC_MODEL"),
            anthropic_base_url=_env(env, "ANTHROPIC_BASE_URL"),
            anthropic_input_usd_per_mtok=_price(env, "ANTHROPIC_INPUT_USD_PER_MTOK"),
            anthropic_output_usd_per_mtok=_price(env, "ANTHROPIC_OUTPUT_USD_PER_MTOK"),
            ollama_base_url=_env(env, "OLLAMA_BASE_URL") or "http://localhost:11434",
            ollama_model=_env(env, "OLLAMA_MODEL"),
            ollama_vision_model=_env(env, "OLLAMA_VISION_MODEL"),
            tesseract_psm=_psm(env),
            embedding_provider=(_env(env, "EMBEDDING_PROVIDER") or "").lower() or None,
            ollama_embedding_model=_env(env, "OLLAMA_EMBEDDING_MODEL"),
            app_env=app_env,
            supabase_url=_supabase_url(env),
            mail_provider=mail_provider,
            imap_smtp=_imap_smtp(env, required=mail_provider == "imap"),
            outlook_client_id=_outlook_client_id(env, required=mail_provider == "outlook"),
            outlook_token_path=Path(_env(env, "OUTLOOK_TOKEN_PATH") or DEFAULT_OUTLOOK_TOKEN_PATH),
            send_lease_s=_send_lease(env),
            send_deadline_s=_send_deadline(env),
            llm_max_output_tokens=max_output or None,
            llm_reasoning_effort=_choice(env, "LLM_REASONING_EFFORT", ("", "low", "medium", "high"), "")
            or None,
            form_secret=form_secret,
            form_org_id=form_org_id,
            extraction_webhook=None if demo_mode else extraction_webhook,
            crm=None if demo_mode else crm,
            notices=None if demo_mode else notices,
            quickbooks=None if demo_mode else quickbooks,
            voice=None if demo_mode else voice,
            demo_mode=demo_mode,
            demo_secret=secret,
            demo_daily_cap=_positive_int(env, "DEMO_DAILY_CAP", 25),
            demo_requests_per_day=_positive_int(env, "DEMO_REQUESTS_PER_DAY", 75),
            demo_visitor_hourly_cap=_positive_int(env, "DEMO_VISITOR_HOURLY_CAP", 5),
            demo_ttl_hours=_positive_int(env, "DEMO_TTL_HOURS", 24),
            demo_tokens_per_day=_positive_int(env, "DEMO_TOKENS_PER_DAY", 140_000),
            demo_tokens_per_minute=_positive_int(env, "DEMO_TOKENS_PER_MINUTE", 7_500),
            demo_reserve_tokens=_positive_int(env, "DEMO_RESERVE_TOKENS", 3_500),
            slack_webhook_url=_slack_webhook(env),
            app_base_url=_base_url(env),
            stripe_secret_key=_stripe_key(env),
            stripe_webhook_secret=_env(env, "STRIPE_WEBHOOK_SECRET"),
            stripe_price_pro=_env(env, "STRIPE_PRICE_PRO"),
            demo_proxy_hops=0
            if _env(env, "DEMO_PROXY_HOPS") == "0"
            else _positive_int(env, "DEMO_PROXY_HOPS", 0),
        )

    def __repr__(self) -> str:
        # Never print the API key, e.g. in a traceback or a log line.
        # DEMO_SECRET is left out altogether.
        openai_key = "set" if self.openai_api_key else None
        anthropic_key = "set" if self.anthropic_api_key else None
        return (
            f"Settings(llm_provider={self.llm_provider!r}, openai_api_key={openai_key!r}, "
            f"anthropic_api_key={anthropic_key!r}, ...)"
        )

    def pushes(self, org_id: str) -> bool:
        """Whether this org's validated extractions go to a webhook."""
        return self.extraction_webhook is not None and self.extraction_webhook.org_id == org_id

    def syncs_crm(self, org_id: str) -> bool:
        """Whether a CRM hears of this org's approved replies."""
        return self.crm is not None and self.crm.org_id == org_id

    def makes_invoices(self, org_id: str) -> bool:
        """Whether this org's extractions can become invoices in an accounting program."""
        return self.quickbooks is not None and self.quickbooks.org_id == org_id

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


# The send lease must outlast any provider call, or reconcile could act on a send still in flight.
# Gmail calls time out after GMAIL_HTTP_TIMEOUT_S (app.mail.gmail); this keeps a 5x margin.
MIN_SEND_LEASE_S = 300.0


def _send_lease(env: dict[str, str]) -> float:
    value = _positive_float(env, "SEND_LEASE_SECONDS", 600.0)
    if value < MIN_SEND_LEASE_S:
        raise ValueError(f"SEND_LEASE_SECONDS must be at least {MIN_SEND_LEASE_S:.0f} seconds")
    return value


def _send_deadline(env: dict[str, str]) -> float:
    """SEND_DEADLINE_S: how long to wait for one provider call. It must stay below the minimum
    lease, so the wait always ends while the claim is still fresh."""
    value = _positive_float(env, "SEND_DEADLINE_S", 120.0)
    if value >= MIN_SEND_LEASE_S:
        raise ValueError(f"SEND_DEADLINE_S must be below {MIN_SEND_LEASE_S:.0f} seconds")
    return value


_IMAP_REQUIRED = ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD", "SMTP_HOST")
_IMAP_OPTIONAL = ("IMAP_PORT", "IMAP_SENT_FOLDER", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM")


def _imap_smtp(env: dict[str, str], *, required: bool) -> ImapSmtpSettings | None:
    """All of the required settings or none of the group: a half-set group stops the start. An
    error names settings, never their values."""
    if not required and not any(_env(env, n) for n in _IMAP_REQUIRED + _IMAP_OPTIONAL):
        return None
    if missing := [n for n in _IMAP_REQUIRED if not _env(env, n)]:
        raise ValueError(f"the IMAP/SMTP settings are incomplete: set {', '.join(missing)}")
    imap_user, imap_password = _env(env, "IMAP_USER"), _env(env, "IMAP_PASSWORD")
    smtp_user, smtp_password = _env(env, "SMTP_USER"), _env(env, "SMTP_PASSWORD")
    if bool(smtp_user) != bool(smtp_password):
        raise ValueError("set both SMTP_USER and SMTP_PASSWORD, or neither")
    sender = _env(env, "SMTP_FROM") or imap_user
    if "@" not in sender:
        raise ValueError("SMTP_FROM must be set to the address mail is sent from")
    return ImapSmtpSettings(
        imap_host=_env(env, "IMAP_HOST"),
        imap_port=_positive_int(env, "IMAP_PORT", 993),
        imap_user=imap_user,
        imap_password=imap_password,
        imap_sent_folder=_env(env, "IMAP_SENT_FOLDER"),
        smtp_host=_env(env, "SMTP_HOST"),
        smtp_port=_positive_int(env, "SMTP_PORT", 465),
        smtp_user=smtp_user or imap_user,
        smtp_password=smtp_password or imap_password,
        smtp_from=sender,
    )


def _outlook_client_id(env: dict[str, str], *, required: bool) -> str | None:
    value = _env(env, "OUTLOOK_CLIENT_ID")
    if value is None and (required or _env(env, "OUTLOOK_TOKEN_PATH")):
        raise ValueError("the Outlook settings are incomplete: set OUTLOOK_CLIENT_ID")
    return value


def _form(env: dict[str, str]) -> tuple[str | None, str | None]:
    secret, org_id = _env(env, "GATEWAY_FORM_SECRET"), _env(env, "FORM_ORG_ID")
    if secret is None and org_id is None:
        return None, None
    if secret is None or org_id is None:
        missing = "GATEWAY_FORM_SECRET" if secret is None else "FORM_ORG_ID"
        raise ValueError(f"the form settings are incomplete: set {missing}")
    if len(secret) < MIN_SECRET_CHARS:
        raise ValueError(f"GATEWAY_FORM_SECRET must be at least {MIN_SECRET_CHARS} characters")
    if not is_valid_org_id(org_id):
        raise ValueError("FORM_ORG_ID must be a lowercase slug or a UUID")
    return secret, org_id


def _voice(env: dict[str, str]) -> VoiceSettings | None:
    """Both or neither. An error names settings, never their values."""
    secret, org_id = _env(env, "GATEWAY_VAPI_SECRET"), _env(env, "VOICE_ORG_ID")
    if secret is None and org_id is None:
        return None
    if secret is None or org_id is None:
        missing = "GATEWAY_VAPI_SECRET" if secret is None else "VOICE_ORG_ID"
        raise ValueError(f"the voice settings are incomplete: set {missing}")
    if len(secret) < MIN_SECRET_CHARS:
        raise ValueError(f"GATEWAY_VAPI_SECRET must be at least {MIN_SECRET_CHARS} characters")
    if not is_valid_org_id(org_id):
        raise ValueError("VOICE_ORG_ID must be a lowercase slug or a UUID")
    return VoiceSettings(secret, org_id)


_WEBHOOK = ("EXTRACTION_WEBHOOK_URL", "EXTRACTION_WEBHOOK_SECRET", "EXTRACTION_WEBHOOK_ORG_ID")


def _extraction_webhook(env: dict[str, str], *, production: bool) -> ExtractionWebhook | None:
    """All three or none. An error names a setting, never its value."""
    url, secret, org_id = (_env(env, name) for name in _WEBHOOK)
    if url is None and secret is None and org_id is None:
        return None
    if missing := [name for name in _WEBHOOK if not _env(env, name)]:
        raise ValueError(f"the extraction webhook settings are incomplete: set {', '.join(missing)}")
    try:
        host = webhook_host(url, production=production)
    except ValueError as exc:
        raise ValueError(f"EXTRACTION_WEBHOOK_URL {exc}") from None
    try:
        signing_key(secret)
    except ValueError as exc:
        raise ValueError(f"EXTRACTION_WEBHOOK_SECRET {exc}") from None
    if not is_valid_org_id(org_id):
        raise ValueError("EXTRACTION_WEBHOOK_ORG_ID must be a lowercase slug or a UUID")
    return ExtractionWebhook(url=url, secret=secret, org_id=org_id, host=host)


_CRM = ("CRM_PROVIDER", "CRM_TOKEN", "CRM_ORG_ID")


def _crm(env: dict[str, str], *, production: bool) -> CrmSettings | None:
    """All three or none. An error names a setting, never the token."""
    provider, token, org_id = (_env(env, name) for name in _CRM)
    if provider is None and token is None and org_id is None:
        return None
    if missing := [name for name in _CRM if not _env(env, name)]:
        raise ValueError(f"the CRM settings are incomplete: set {', '.join(missing)}")
    provider = _choice(env, "CRM_PROVIDER", ("hubspot", "fake"), "")
    if provider == "fake" and production:
        raise ValueError("CRM_PROVIDER=fake is refused in production: it keeps nothing")
    try:
        check_token(token)
    except ValueError as exc:
        raise ValueError(f"CRM_TOKEN {exc}") from None
    if not is_valid_org_id(org_id):
        raise ValueError("CRM_ORG_ID must be a lowercase slug or a UUID")
    return CrmSettings(provider=provider, token=token, org_id=org_id)


_NOTICES = ("RESEND_API_KEY", "NOTICE_FROM", "DIGEST_HOUR_UTC")


def _notices(env: dict[str, str]) -> NoticeSettings | None:
    """All three and APP_BASE_URL, or none of the three. An error names a setting, never its value."""
    key, sender, hour = (_env(env, name) for name in _NOTICES)
    if key is None and sender is None and hour is None:
        return None
    if missing := [name for name in (*_NOTICES, "APP_BASE_URL") if not _env(env, name)]:
        raise ValueError(f"the email notice settings are incomplete: set {', '.join(missing)}")
    if not key.startswith("re_") or not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("RESEND_API_KEY must be a Resend API key (re_...)")
    if not is_sender(sender):
        raise ValueError("NOTICE_FROM must be an address, or a name and an address in <>")
    if not (hour.isascii() and hour.isdigit() and int(hour) <= 23):
        raise ValueError("DIGEST_HOUR_UTC must be a whole hour from 0 to 23")
    return NoticeSettings(api_key=key, sender=sender, digest_hour=int(hour), base_url=_base_url(env))


_QUICKBOOKS = (
    "QUICKBOOKS_CLIENT_ID",
    "QUICKBOOKS_CLIENT_SECRET",
    "QUICKBOOKS_COMPANY_ID",
    "QUICKBOOKS_ORG_ID",
)


def _quickbooks(env: dict[str, str]) -> QuickBooksSettings | None:
    """All four or none. An error names a setting, never its value."""
    client_id, client_secret, company_id, org_id = values = [_env(env, name) for name in _QUICKBOOKS]
    if not any(values):
        return None
    if missing := [name for name in _QUICKBOOKS if not _env(env, name)]:
        raise ValueError(f"the QuickBooks settings are incomplete: set {', '.join(missing)}")
    for name, value in (("QUICKBOOKS_CLIENT_ID", client_id), ("QUICKBOOKS_CLIENT_SECRET", client_secret)):
        if not (value.isascii() and value.isalnum()):
            raise ValueError(f"{name} must be the value from the app's Development keys")
    if not (company_id.isascii() and company_id.isdigit() and len(company_id) <= 32):
        raise ValueError("QUICKBOOKS_COMPANY_ID must be the company's number, digits only")
    if not is_valid_org_id(org_id):
        raise ValueError("QUICKBOOKS_ORG_ID must be a lowercase slug or a UUID")
    return QuickBooksSettings(client_id, client_secret, company_id, org_id)


def _choice(env: dict[str, str], name: str, allowed: tuple[str, ...], default: str) -> str:
    value = (_env(env, name) or default).lower()
    if value not in allowed:
        raise ValueError(f"{name} must be one of: {', '.join(allowed)}")
    return value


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


def _positive_int(env: dict[str, str], name: str, default: int) -> int:
    raw = _env(env, name)
    if not raw:
        return default
    if not raw.isascii() or not raw.isdigit() or int(raw) == 0:
        raise ValueError(f"{name} must be a positive whole number")
    return int(raw)


def _psm(env: dict[str, str]) -> int:
    raw = _env(env, "TESSERACT_PSM")
    if not raw:
        return 4
    if raw not in {"3", "4", "6", "11"}:
        raise ValueError("TESSERACT_PSM must be one of 3, 4, 6, 11")
    return int(raw)


def _slack_webhook(env: dict[str, str]) -> str | None:
    value = _env(env, "SLACK_WEBHOOK_URL")
    if value and not valid_webhook_url(value):
        # The value is never echoed: it is a secret.
        raise ValueError("SLACK_WEBHOOK_URL must be an https://hooks.slack.com/services/... URL")
    return value


def _base_url(env: dict[str, str]) -> str | None:
    value = _env(env, "APP_BASE_URL")
    if value and not valid_base_url(value):
        raise ValueError("APP_BASE_URL must be an http(s) URL with no query or fragment")
    return value


def _stripe_key(env: dict[str, str]) -> str | None:
    value = _env(env, "STRIPE_SECRET_KEY")
    if value and not value.startswith(("sk_test_", "rk_test_")):
        # The value is never echoed: it is a secret.
        raise ValueError("STRIPE_SECRET_KEY must be a test-mode key (sk_test_ or rk_test_)")
    return value


def _supabase_url(env: dict[str, str]) -> str | None:
    """https only: the signing keys fetched from here decide who is let in."""
    value = _env(env, "SUPABASE_URL")
    if value is None:
        return None
    parts = urlsplit(value)
    plain = parts.path in ("", "/") and not (parts.query or parts.fragment or parts.username)
    if parts.scheme != "https" or not parts.hostname or not plain:
        raise ValueError("SUPABASE_URL must be the project's https:// address, with no path")
    return value.rstrip("/")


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

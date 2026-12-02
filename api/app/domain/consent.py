"""Send rules shared by every channel: consent, opt-out, quiet hours, frequency."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo


class Channel(StrEnum):
    EMAIL = "email"
    SMS = "sms"
    WHATSAPP = "whatsapp"
    VOICE = "voice"


@dataclass(frozen=True)
class Contact:
    id: str
    timezone: str = "UTC"
    consents: frozenset[Channel] = field(default_factory=frozenset)
    opted_out: bool = False  # an opt-out on any channel stops every channel


@dataclass(frozen=True)
class SendPolicy:
    quiet_start: time = time(21, 0)
    quiet_end: time = time(8, 0)
    max_sends: int = 2
    window: timedelta = timedelta(days=7)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    retry_at: datetime | None = None


def _in_quiet_hours(local: time, start: time, end: time) -> bool:
    if start == end:
        return False
    if start < end:
        return start <= local < end
    return local >= start or local < end  # window crosses midnight


def _next_allowed(local_now: datetime, policy: SendPolicy) -> datetime:
    candidate = local_now.replace(
        hour=policy.quiet_end.hour, minute=policy.quiet_end.minute, second=0, microsecond=0
    )
    if candidate <= local_now:
        candidate += timedelta(days=1)
    return candidate


def decide(
    contact: Contact,
    channel: Channel,
    now: datetime,
    recent_sends: list[datetime],
    policy: SendPolicy | None = None,
) -> Decision:
    """Decide whether a message may go out now. ``now`` and ``recent_sends`` must be timezone-aware."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    policy = policy or SendPolicy()

    if contact.opted_out:
        return Decision(False, "opted_out")
    if channel not in contact.consents:
        return Decision(False, f"no_consent:{channel.value}")

    window_start = now - policy.window
    in_window = [t for t in recent_sends if t >= window_start]
    if len(in_window) >= policy.max_sends:
        oldest = min(in_window)
        return Decision(False, "frequency_limit", retry_at=oldest + policy.window)

    local_now = now.astimezone(ZoneInfo(contact.timezone))
    if _in_quiet_hours(local_now.time(), policy.quiet_start, policy.quiet_end):
        retry = _next_allowed(local_now, policy).astimezone(now.tzinfo)
        return Decision(False, "quiet_hours", retry_at=retry)

    return Decision(True, "ok")

"""Send rules shared by every channel: consent, opt-out, quiet hours, frequency."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from enum import StrEnum
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones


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
    paused: bool = False


@dataclass(frozen=True)
class SendPolicy:
    quiet_start: time = time(21, 0)
    quiet_end: time = time(8, 0)
    max_sends: int = 2
    window: timedelta = timedelta(days=7)

    def __post_init__(self) -> None:
        if self.max_sends < 1:
            raise ValueError("max_sends must be at least 1")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    retry_at: datetime | None = None


def zone(name: str) -> ZoneInfo | None:
    """The time zone, or None when the name is empty, malformed or unknown to this machine."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):  # OSError: a directory, or a name too long
        return None


@lru_cache(maxsize=1)
def zone_names() -> frozenset[str]:
    """Every exact IANA name. `zone` opens a file by name, so where file names ignore case it takes
    "asia/taipei", which then fails on Linux: names from people are checked against this list. The two
    left out are not places: "localtime" is whatever this machine is set to."""
    return frozenset(available_timezones() - {"localtime", "Factory"})


def _in_quiet_hours(local: time, start: time, end: time) -> bool:
    if start == end:
        return False
    if start < end:
        return start <= local < end
    return local >= start or local < end  # window crosses midnight


def _after_quiet_hours(at: datetime, tz: ZoneInfo, policy: SendPolicy) -> datetime:
    """`at` itself, or the end of the quiet hours it falls in. In `at`'s own time zone."""
    local = at.astimezone(tz)
    if not _in_quiet_hours(local.time(), policy.quiet_start, policy.quiet_end):
        return at
    # Wall-clock arithmetic: across a daylight saving change the end is still quiet_end local time.
    end = local.replace(hour=policy.quiet_end.hour, minute=policy.quiet_end.minute, second=0, microsecond=0)
    if end <= local:
        end += timedelta(days=1)
    return end.astimezone(at.tzinfo)


# Someone stopped the sending for now: a reviewer's request waits, and nothing new is queued.
ORG_PAUSED, CONTACT_PAUSED = "org_paused", "contact_paused"
PAUSES = frozenset({ORG_PAUSED, CONTACT_PAUSED})


def pause_of(org_paused: bool, contact: Contact | None) -> Decision | None:
    """The refusal while the org or this contact is paused (ADR 0039), or None. It comes before every
    other rule. It has no ``retry_at``: a pause ends when a person ends it."""
    if org_paused:
        return Decision(False, ORG_PAUSED)
    if contact is not None and contact.paused:
        return Decision(False, CONTACT_PAUSED)
    return None


def may_contact(contact: Contact, channel: Channel) -> Decision:
    """Consent and opt-out only: no clock, no history. Also asked again right before the provider
    call, where the draft's own claim would already count against the frequency limit (ADR 0035)."""
    if contact.opted_out:
        return Decision(False, "opted_out")
    if channel not in contact.consents:
        return Decision(False, f"no_consent:{channel.value}")
    return Decision(True, "ok")


def decide(
    contact: Contact,
    channel: Channel,
    now: datetime,
    recent_sends: list[datetime],
    policy: SendPolicy | None = None,
) -> Decision:
    """Decide whether a message may go out now. ``now`` and ``recent_sends`` must be timezone-aware.

    A refusal with ``retry_at`` is a deferral: by these rules, and if nothing else is sent, the
    message may go out then. A refusal without one needs a person."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    policy = policy or SendPolicy()

    permission = may_contact(contact, channel)
    if not permission.allowed:
        return permission
    tz = zone(contact.timezone)
    if tz is None:  # quiet hours cannot be known, and guessing could send at night
        return Decision(False, "invalid_timezone")

    in_window = sorted(t for t in recent_sends if t > now - policy.window)
    if len(in_window) >= policy.max_sends:
        # Room again once all but max_sends - 1 of them have left the window.
        free_at = in_window[-policy.max_sends] + policy.window
        return Decision(False, "frequency_limit", retry_at=_after_quiet_hours(free_at, tz, policy))

    retry_at = _after_quiet_hours(now, tz, policy)
    if retry_at != now:
        return Decision(False, "quiet_hours", retry_at=retry_at)

    return Decision(True, "ok")

"""The send layer: the only code path that hands a message to a MailProvider (ADR 0007).

    send_draft:  checks → atomic claim (committed) → provider.send → outcome (committed)
    reconcile:   a `send_unknown` draft, or a `sending` claim older than the lease → find_sent
    resolve_send: a human settles a `send_unknown` draft (not_sent only after the lease, and only
                  if find_sent still misses)

Invariants:
(A) A send starts only from a reviewer's explicit call, made now or queued (`send.queue`), on a
    draft a reviewer approved, whose body still hashes to the approved hash (checked by the domain,
    the claim's WHERE clause, and again after the claim).
(B) The claim is a conditional UPDATE (`WHERE version = :v AND status = :from`), committed before
    the provider is called: two callers can never both claim. Every attempt carries the same
    Message-ID, and a draft that was ever claimed is looked up with `find_sent` before it is
    claimed again. An ambiguous provider error is `send_unknown`, which is never claimed again
    directly. A crash leaves `sending`, which only reconcile can move on.
(C) Consent is checked at send time. Missing or revoked consent, or an opt-out, blocks; quiet hours
    and frequency limits queue the reviewer's request (status unchanged, never `send_failed`): the
    worker comes back here with it when it is due, and every check runs again. Consent and opt-out
    are read again after the claim, right before the provider call: revoked by then is `send_failed`,
    because nothing left. A revocation after that read is not seen.
    A pause of the org or of the contact (ADR 0039) is checked with both: nothing leaves and nothing
    is queued, and a request that was queued before stays as it is.
(D) A reply leaves, or is looked up, only through the mailbox that received the message
    (`domain.mailbox`, ADR 0032). This is checked before consent, a claim or a lookup.

The recipient is always the sender of the stored message; no API input can set it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Contact, DraftRecord, Message
from app.domain.consent import (
    PAUSES,
    Channel,
    Decision,
    SendPolicy,
    decide,
    may_contact,
    pause_of,
)
from app.domain.consent import Contact as ConsentContact
from app.domain.drafts import SENDABLE, Action, DraftStatus, InvalidTransition, body_hash
from app.domain.mail import MailProvider, OutboundMessage, SendRejected
from app.domain.mailbox import require_mailbox, same_mailbox
from app.domain.pii import mask_for_log
from app.domain.send_queue import SendRequest, new_request
from app.domain.send_reasons import reason_refs
from app.domain.sending import (
    DEFAULT_SEND_LEASE,
    FOUND,
    THREAD_SEARCH_SKEW,
    claim_is_stale,
    match_thread_candidates,
    may_resolve_not_sent,
    outbound_message_id,
    reply_subject,
)
from app.send.deadline import DeadlineExceeded, call_in_flight, call_with_deadline
from app.send.queue import (
    EXPIRED,
    SYSTEM_DISPATCH,
    clear_request,
    request_refs,
    request_values,
    update_draft,
)
from app.services.automation import hold_org_pause, org_pause
from app.services.review import (
    Conflict,
    InvalidInput,
    apply,
    load_draft,
    load_message,
    transition_refs,
    utc,
)

SYSTEM_SEND = "system:send"
SYSTEM_RECONCILE = "system:reconcile"
SEND_ERROR_MAX = 500

SEND_CHANNEL = Channel.EMAIL  # the only channel with a provider; the rules take any
SENT, BLOCKED, FAILED, UNKNOWN = "sent", "blocked", "send_failed", "send_unknown"
# Quiet hours or the frequency limit: queued by a reviewer's request, deferred when that request is
# dispatched and still may not leave.
QUEUED, DEFERRED = "queued", "deferred"
ALREADY_SENT = "already_sent"
PAUSED = "paused"  # someone stopped the org or this contact; the reason says which


NOT_SENT_UNPROVABLE = (
    "this mailbox cannot show that a message was not sent: check the mailbox (ask the recipient if "
    "needed) and mark it sent, or reply by hand and then mark it sent"
)


class SendRefused(Conflict):
    """The send was refused before any claim (e.g. the body no longer matches the approval)."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class SendResult:
    outcome: str  # sent, already_sent, blocked, paused, queued, deferred, expired, send_failed, send_unknown
    draft: DraftRecord
    reason: str | None = None
    retry_at: datetime | None = None


def _entity(draft: DraftRecord) -> str:
    return f"draft:{draft.id}"


def _error_text(exc: BaseException) -> str:
    """The class name and a bounded, PII-masked message: it is stored on the draft and returned
    by the API, not only audited (audit.record masks its payload again)."""
    return mask_for_log(f"{type(exc).__name__}: {exc}", SEND_ERROR_MAX)


def _mailbox_of(provider: MailProvider) -> str | None:
    """The provider's mailbox identity, or None if it cannot tell. It may use the network the first
    time, so it is asked before the draft is read."""
    try:
        return require_mailbox(provider.mailbox)
    except Exception:
        return None


def _mailbox_refusal(message: Message, mailbox: str | None) -> str | None:
    """Why this message's draft must not go near this mailbox, or None. Fails closed (ADR 0032)."""
    if message.source != "email":
        return "unverified_sender"
    if mailbox is None:
        return "mailbox_unknown"
    return None if same_mailbox(message.provider, mailbox) else "wrong_mailbox"


_REFUSALS = {
    "unverified_sender": "this message did not come from a mailbox and its sender is unverified; "
    "it cannot be sent from here",
    "mailbox_unknown": "the configured mailbox could not be identified; nothing was done",
    "wrong_mailbox": "this message was received by another mailbox than the one configured",
}


def _require_mailbox(
    session: Session, draft: DraftRecord, message: Message, mailbox: str | None, actor: str
) -> None:
    """Before consent, a claim or any call for this draft: reply only from the receiving mailbox."""
    reason = _mailbox_refusal(message, mailbox)
    if reason is None:
        return
    record(
        session,
        actor=actor,
        action="send.refused",
        entity=_entity(draft),
        refs={**transition_refs(draft, draft.status, draft.status, draft.version), **reason_refs(reason)},
    )
    session.commit()
    raise SendRefused(_REFUSALS[reason], reason)


def _contact(session: Session, org_id: str, address: str) -> Contact | None:
    """The recipient's contact row, locked (FOR UPDATE) until the claim commits.

    Sends to one recipient are serialised: of two concurrent sends of different drafts, the second
    waits here, then counts the first's `sending` draft in its frequency check, and sees any
    consent change committed meanwhile. (SQLite ignores FOR UPDATE; its writer lock serialises.)
    """
    return session.scalar(
        select(Contact)
        .where(Contact.org_id == org_id, Contact.email == address.strip().lower())
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _recent_sends(session: Session, org_id: str, address: str, since: datetime) -> list[datetime]:
    """When this org last sent (or may have sent) to this address: sent, sending and unknown drafts."""
    rows = session.execute(
        select(DraftRecord.sent_at, DraftRecord.send_claimed_at)
        .join(Message, Message.id == DraftRecord.message_id)
        .where(
            DraftRecord.org_id == org_id,
            func.lower(Message.sender) == address.strip().lower(),
            DraftRecord.status.in_([DraftStatus.SENT, DraftStatus.SENDING, DraftStatus.SEND_UNKNOWN]),
        )
    ).all()
    times = [utc(sent_at or claimed_at) for sent_at, claimed_at in rows]
    return [t for t in times if t is not None and t >= since]


def _to_domain(
    contact_id: uuid.UUID, timezone: str, consents: list[str], opted_out: bool, paused: bool
) -> ConsentContact:
    return ConsentContact(
        id=str(contact_id),
        timezone=timezone,
        consents=frozenset(Channel(c) for c in consents if c in Channel._value2member_map_),
        opted_out=opted_out,
        paused=paused,
    )


def check_consent(
    session: Session, org_id: str, address: str, now: datetime, policy: SendPolicy, channel: Channel
) -> tuple[Decision, Contact | None]:
    """The first check, with the contact's row and the org's pause locked until the claim commits, in
    that order (`services.automation`). Whoever pauses or opts out comes before it or waits for it."""
    contact = _contact(session, org_id, address)
    domain_contact = contact and _to_domain(
        contact.id, contact.timezone, contact.consents, contact.opted_out, contact.paused
    )
    hold_org_pause(session, org_id)
    pause = pause_of(org_pause(session, org_id).paused, domain_contact)
    if pause is not None:
        return pause, contact
    if contact is None:
        return Decision(False, "no_contact"), None
    recent = _recent_sends(session, org_id, address, now - policy.window)
    return decide(domain_contact, channel, now, recent, policy), contact


def permission_now(session: Session, org_id: str, address: str, channel: Channel) -> Decision:
    """The pauses, consent and opt-out as they are now, with no lock. Reads columns, not entities: the
    session may still hold a contact it loaded before, and would hand that back unchanged."""
    row = session.execute(
        select(Contact.id, Contact.timezone, Contact.consents, Contact.opted_out, Contact.paused).where(
            Contact.org_id == org_id, Contact.email == address.strip().lower()
        )
    ).first()
    contact = row and _to_domain(*row)
    if pause := pause_of(org_pause(session, org_id).paused, contact):
        return pause
    return may_contact(contact, channel) if contact else Decision(False, "no_contact")


def _still_permitted(session: Session, org_id: str, address: str, channel: Channel) -> Decision:
    """The check right before the provider call (ADR 0035). The read has a transaction of its own,
    ended here, so none is open during the call. A contact deleted meanwhile has not agreed to
    anything. If this cannot be read, it raises, and nothing is sent."""
    session.commit()
    decision = permission_now(session, org_id, address, channel)
    session.commit()
    return decision


def _consent_refs(draft: DraftRecord, contact: Contact | None, decision: Decision) -> dict[str, Any]:
    return {
        "org_id": draft.org_id,
        "draft_id": draft.id,
        "message_id": draft.message_id,
        "contact_id": contact.id if contact else None,
        "channel": Channel.EMAIL.value,
        **reason_refs(decision.reason),
        "status": draft.status,
    }


def _via(stage: str, how: str) -> str:
    """`found_by` for the audit row: the stage, plus `+thread` when only the fallback found it."""
    return stage if how == "message_id" else f"{stage}+thread"


def _find_ours(
    session: Session, provider: MailProvider, draft: DraftRecord, now: datetime
) -> tuple[str | None, str]:
    """The provider id of this draft's message if it left, and how it was found. Read-only.

    First by our Message-ID. If Gmail rewrote it, then (only for a draft that was claimed) by the
    thread: a message from us after the claim counts only if its body hash, recipient set and
    subject all match the draft (ADR 0023). A person's own reply in the thread never counts.
    Ambiguity is a miss: the draft stays for a human. Adds an audit row for the fallback; the
    caller owns the transaction.
    """
    if not draft.outbound_message_id:
        return None, "none"
    message = load_message(session, draft)
    # Every caller has checked already; a lookup in another mailbox would prove nothing.
    if (reason := _mailbox_refusal(message, _mailbox_of(provider))) is not None:
        raise SendRefused(_REFUSALS[reason], reason)
    found = provider.find_sent(draft.outbound_message_id)
    if found is not None:
        return found, "message_id"
    claimed_at = utc(draft.send_claimed_at)
    if claimed_at is None or not message.thread_id:
        return None, "none"
    candidates = provider.list_sent_in_thread(message.thread_id, claimed_at - THREAD_SEARCH_SKEW)
    match = match_thread_candidates(
        candidates, to=message.sender, subject=reply_subject(message.subject), body=draft.body
    )
    record(
        session,
        actor=SYSTEM_RECONCILE,
        action="send.reconcile_fallback",
        entity=_entity(draft),
        refs={
            "org_id": draft.org_id,
            "draft_id": draft.id,
            "result": match.result,
            "candidates": match.candidates,
            "similar": match.similar,
        },
    )
    if match.result == FOUND:
        return match.provider_id, "thread_fallback"
    return None, "none"


def _confirm_found(
    session: Session, draft: DraftRecord, provider_id: str, actor: str, now: datetime, via: str
) -> bool:
    """Move a draft to `sent` because the provider has the message. Does not commit."""
    from_status = draft.status
    updated = apply(
        session,
        draft,
        Action.CONFIRM_SENT,
        actor,
        expected_version=draft.version,
        now=now,
        extra={"provider_message_id": provider_id, "sent_at": draft.sent_at or now, "send_error": None},
    )
    if updated is None:
        return False
    record(
        session,
        actor=actor,
        action="send.reconciled",
        entity=_entity(draft),
        payload={"provider_message_id": provider_id},
        refs={
            **transition_refs(draft, from_status, DraftStatus.SENT, draft.version + 1),
            "found_by": via,
            "attempt": draft.send_attempts,
        },
    )
    return True


def send_draft(
    session: Session,
    provider: MailProvider,
    *,
    org_id: str,
    draft_id: uuid.UUID,
    reviewer: str,
    expected_version: int,
    now: datetime,
    policy: SendPolicy | None = None,
    deadline_s: float | None = None,
    request: SendRequest | None = None,
) -> SendResult:
    """Send an approved draft as a reply in its original thread. Triggered only by a reviewer.

    With `request`, the worker is dispatching what that reviewer asked for earlier. The claim still
    names the reviewer, because the domain lets nobody else claim, and it needs the request to be
    there unchanged. The other audit rows name `system:dispatch`.

    Raises NotFound, Conflict (wrong state, stale version, lost race) or SendRefused (hash
    mismatch). Returns a SendResult for every other outcome. A BaseException from the provider
    (a crash) propagates and leaves the draft `sending` for reconcile.

    `deadline_s` bounds how long this call waits for the provider (ADR 0023). Expiry gives
    `send_unknown` and does NOT cancel the provider call: the message may still leave.
    """
    policy = policy or SendPolicy()
    if request is not None and request.requested_by != reviewer:
        raise ValueError("a queued send is dispatched for the reviewer who asked for it")
    actor = reviewer if request is None else SYSTEM_DISPATCH
    asked = {} if request is None else {**request_refs(request), "dispatched_by": "worker"}
    mailbox = _mailbox_of(provider)
    draft = load_draft(session, org_id, draft_id)
    message = load_message(session, draft)
    if draft.status == DraftStatus.SENT:
        raise Conflict("draft was already sent")
    if DraftStatus(draft.status) not in SENDABLE:
        raise Conflict(f"cannot send a draft that is {draft.status}")
    if draft.version != expected_version:
        raise Conflict(f"draft changed (version {draft.version}, expected {expected_version})")
    if request is not None and draft.send_request_id != request.id:
        raise Conflict("this request is not queued any more")
    if draft.approved_body_hash != body_hash(draft.body):
        record(
            session,
            actor=actor,
            action="send.refused",
            entity=_entity(draft),
            refs={
                **transition_refs(draft, draft.status, draft.status, draft.version),
                **reason_refs("hash_mismatch"),
                **asked,
            },
        )
        session.commit()
        raise SendRefused("the body no longer matches the approved text; review it again", "hash_mismatch")

    _require_mailbox(session, draft, message, mailbox, actor)

    if call_in_flight(draft.outbound_message_id):
        raise Conflict("an earlier send of this draft may still be running; reconcile it first")

    # A draft that was claimed before carries the same Message-ID: if that message did leave
    # (a definite failure that was not, or a human error on resolve), never send it again.
    if draft.outbound_message_id is not None:
        found, via = _find_ours(session, provider, draft, now)
        if found is not None:
            if not _confirm_found(session, draft, found, SYSTEM_RECONCILE, now, _via("pre_send_check", via)):
                session.rollback()
                raise Conflict("draft changed meanwhile; reload it")
            session.commit()
            return SendResult(ALREADY_SENT, load_draft(session, org_id, draft_id), "found_before_resend")

    decision, contact = check_consent(session, org_id, message.sender, now, policy, SEND_CHANNEL)
    if not decision.allowed:
        refs = {**_consent_refs(draft, contact, decision), **asked}
        if decision.reason in PAUSES:
            return _paused(session, draft, decision, refs, actor=None if request else reviewer)
        if decision.retry_at is not None:
            if request is None:
                return _queue(session, draft, reviewer, expected_version, decision, now, refs)
            return _defer_again(session, draft, request, decision, refs)
        # Nobody may send this now: a request that was waiting ends too, whoever made it.
        cleared = clear_request(session, draft, request.id if request else None, *_as_read(expected_version))
        if request is not None and not cleared:
            session.rollback()
            raise Conflict("this request is not queued any more")
        record(
            session,
            actor=actor,
            action="send.blocked",
            entity=_entity(draft),
            refs={**refs, "request_cleared": cleared},
        )
        session.commit()
        return SendResult(BLOCKED, load_draft(session, org_id, draft_id), decision.reason)

    # Claim: committed before the provider is called.
    message_id = draft.outbound_message_id or outbound_message_id(draft.id)
    approved_hash = draft.approved_body_hash
    from_status = draft.status
    attempt = draft.send_attempts + 1
    try:
        claimed = apply(
            session,
            draft,
            Action.CLAIM_SEND,
            reviewer,
            expected_version=expected_version,
            now=now,
            extra={
                "outbound_message_id": message_id,
                "send_claimed_at": now,
                "send_attempts": attempt,
                "send_not_before": None,
                "send_error": None,
            },
            extra_where=[DraftRecord.approved_body_hash == approved_hash, *_still_queued(request, now)],
        )
    except InvalidTransition as exc:
        raise Conflict(str(exc)) from exc
    if claimed is None:
        session.rollback()
        raise Conflict("draft changed meanwhile; reload it")
    record(
        session,
        actor=reviewer,
        action="send.claim",
        entity=_entity(draft),
        refs={
            **transition_refs(draft, from_status, DraftStatus.SENDING, expected_version + 1),
            "contact_id": contact.id if contact else None,
            "attempt": attempt,
            "body_hash": approved_hash,
            **asked,
        },
    )
    session.commit()

    # Re-read what was claimed: the text sent is exactly the approved text.
    draft = load_draft(session, org_id, draft_id)
    if body_hash(draft.body) != approved_hash or draft.approved_body_hash != approved_hash:
        return _finish(session, draft, FAILED, now, attempt, error="hash_mismatch_after_claim")
    # This also ends the read transaction: no transaction (or row lock) is held during the provider
    # call, so reconcile can act on this draft if the call outlives the lease.
    permission = _still_permitted(session, org_id, message.sender, SEND_CHANNEL)
    if not permission.allowed:
        return _stopped_after_claim(session, draft, contact, permission, now, attempt)

    outbound = OutboundMessage(
        to=message.sender,
        subject=reply_subject(message.subject),
        body=draft.body,
        in_reply_to=message.rfc_message_id,
        references=message.rfc_message_id,
        thread_id=message.thread_id,
        message_id=message_id,
        in_reply_to_provider_id=message.provider_id,
    )
    try:
        provider_id = call_with_deadline(lambda: provider.send(outbound), deadline_s, message_id)
    except DeadlineExceeded as exc:
        result = _finish(session, draft, UNKNOWN, now, attempt, error=_error_text(exc))
        record(
            session,
            actor=SYSTEM_SEND,
            action="send.deadline_exceeded",
            entity=_entity(draft),
            refs={
                "org_id": draft.org_id,
                "draft_id": draft.id,
                "attempt": attempt,
                "deadline_s": deadline_s,
                "call_may_still_run": True,
            },
        )
        session.commit()
        return result
    except SendRejected as exc:
        return _finish(session, draft, FAILED, now, attempt, error=_error_text(exc))
    except Exception as exc:
        return _finish(session, draft, UNKNOWN, now, attempt, error=_error_text(exc))
    return _finish(session, draft, SENT, now, attempt, provider_id=provider_id)


def _still_queued(request: SendRequest | None, now: datetime) -> list[Any]:
    """What the claim of a queued send needs on top: that very request, unchanged and not expired."""
    if request is None:
        return []
    return [
        DraftRecord.send_request_id == request.id,
        DraftRecord.send_request_version == DraftRecord.version,
        DraftRecord.send_request_hash == DraftRecord.approved_body_hash,
        DraftRecord.send_expires_at > now,
    ]


def _as_read(version: int) -> list[Any]:
    """The draft is still the version that was asked for, and still may be sent."""
    return [DraftRecord.version == version, DraftRecord.status.in_(SENDABLE)]


def _queue(
    session: Session,
    draft: DraftRecord,
    reviewer: str,
    version: int,
    decision: Decision,
    now: datetime,
    refs: dict[str, Any],
) -> SendResult:
    """Keep the reviewer's request for later. It replaces one that was waiting: the newest press of
    Send is the one that counts."""
    request = new_request(
        requested_by=reviewer,
        now=now,
        due=decision.retry_at,
        body_hash=draft.approved_body_hash,
        version=version,
    )
    replaced = draft.send_request_id
    if not update_draft(session, draft, request_values(request, decision.retry_at), *_as_read(version)):
        session.rollback()  # claimed meanwhile: that send decides, not this one
        raise Conflict("draft changed meanwhile; reload it")
    record(
        session,
        actor=reviewer,
        action="send.queued",
        entity=_entity(draft),
        refs={
            **refs,
            "request_id": request.id,
            "replaced_request_id": replaced,
            "version": version,
            "retry_at": decision.retry_at,
            "expires_at": request.expires_at,
        },
    )
    session.commit()
    fresh = load_draft(session, draft.org_id, draft.id)
    return SendResult(QUEUED, fresh, decision.reason, decision.retry_at)


def _defer_again(
    session: Session, draft: DraftRecord, request: SendRequest, decision: Decision, refs: dict[str, Any]
) -> SendResult:
    """A due request still may not leave. It waits for the new time, or ends now if it would expire
    before that. Only if it is still the draft's request: a cancel that came first stands."""
    expires = decision.retry_at >= request.expires_at
    if expires:
        written = clear_request(session, draft, request.id, *_as_read(request.version))
    else:
        due = {"send_not_before": decision.retry_at}
        this = DraftRecord.send_request_id == request.id
        written = update_draft(session, draft, due, this, *_as_read(request.version))
    if not written:
        session.rollback()
        raise Conflict("this request is not queued any more")
    record(
        session,
        actor=SYSTEM_DISPATCH,
        action="send.expired" if expires else "send.deferred",
        entity=_entity(draft),
        refs={**refs, "version": draft.version, "retry_at": decision.retry_at},
    )
    session.commit()
    fresh = load_draft(session, draft.org_id, draft.id)
    return SendResult(EXPIRED if expires else DEFERRED, fresh, decision.reason, decision.retry_at)


def _paused(
    session: Session, draft: DraftRecord, decision: Decision, refs: dict[str, Any], *, actor: str | None
) -> SendResult:
    """Nothing leaves and nothing changes: the draft stays approved, and a request that was queued
    before stays queued with its expiry. Only a reviewer's press is audited (`actor`). The worker does
    not pick a paused draft, so it comes here only if the pause came right after it had."""
    if actor is not None:
        record(
            session,
            actor=actor,
            action="send.blocked",
            entity=_entity(draft),
            refs={**refs, "request_cleared": False},
        )
    session.commit()
    return SendResult(PAUSED, load_draft(session, draft.org_id, draft.id), decision.reason)


def _stopped_after_claim(
    session: Session,
    draft: DraftRecord,
    contact: Contact | None,
    permission: Decision,
    now: datetime,
    attempt: int,
) -> SendResult:
    """Consent went, or someone paused, between the claim and the provider call. The provider was never
    asked, so this is `send_failed` (definitely not sent): a reviewer may send again, with every check."""
    pause = permission.reason in PAUSES
    refs = _consent_refs(draft, contact, permission)
    done = _finish(
        session,
        draft,
        FAILED,
        now,
        attempt,
        error=f"{'paused' if pause else 'consent_revoked'}: {permission.reason}",
        audit=("send.blocked", {**refs, "stage": "after_claim"}),
    )
    return SendResult(PAUSED if pause else BLOCKED, done.draft, permission.reason)


_OUTCOME_ACTION = {SENT: Action.CONFIRM_SENT, FAILED: Action.FAIL_SEND, UNKNOWN: Action.MARK_UNKNOWN}
_OUTCOME_AUDIT = {SENT: "send.success", FAILED: "send.failed", UNKNOWN: "send.unknown"}


def _finish(
    session: Session,
    draft: DraftRecord,
    outcome: str,
    now: datetime,
    attempt: int,
    *,
    provider_id: str | None = None,
    error: str | None = None,
    audit: tuple[str, dict[str, Any]] | None = None,
) -> SendResult:
    """Store the provider's outcome on the draft this call claimed (same attempt, still sending).
    `audit` replaces the usual audit action and adds refs, for an outcome of our own making."""
    extra: dict[str, Any] = {"send_error": error}
    if outcome == SENT:
        extra |= {"provider_message_id": provider_id, "sent_at": now}
    updated = apply(
        session,
        draft,
        _OUTCOME_ACTION[outcome],
        SYSTEM_SEND,
        expected_version=draft.version,
        now=now,
        extra=extra,
        extra_where=[DraftRecord.send_attempts == attempt],
    )
    action, more = audit or (_OUTCOME_AUDIT[outcome], {})
    refs = {
        **more,
        **transition_refs(draft, DraftStatus.SENDING, DraftStatus(outcome), draft.version + 1),
        "attempt": attempt,
        "outcome_stored": updated is not None,
    }
    if updated is None:
        # Reconcile moved the draft on meanwhile (the send outlived the lease). A failure or an
        # unknown outcome leaves their state alone. A known success must not be lost: it is the
        # only proof the message left, so it confirms a send_unknown / send_failed draft.
        session.rollback()
        refs["to_status"] = None
        if outcome == SENT:
            current = load_draft(session, draft.org_id, draft.id)
            from_status, from_version = current.status, current.version
            late = _confirm_late_success(session, current, draft.outbound_message_id, provider_id, now)
            refs["late"] = True
            if late:
                # Record the transition that really happened: send_unknown/send_failed -> sent.
                refs |= {**transition_refs(current, from_status, DraftStatus.SENT, from_version + 1)}
                refs["outcome_stored"] = True
    payload: dict[str, Any] = {}
    if error:
        payload["error"] = error
    if provider_id is not None:
        # In the payload, not typed refs: a provider id can look like a long number, which the
        # refs PII guard refuses, and that must never fail the write after a real send.
        payload["provider_message_id"] = provider_id
    record(
        session,
        actor=SYSTEM_SEND,
        action=action,
        entity=_entity(draft),
        payload=payload or None,
        refs=refs,
    )
    session.commit()
    return SendResult(outcome, load_draft(session, draft.org_id, draft.id), error)


def _confirm_late_success(
    session: Session, draft: DraftRecord, message_id: str | None, provider_id: str | None, now: datetime
) -> bool:
    """Store a provider success that arrived after reconcile moved the draft. Does not commit."""
    if draft.outbound_message_id != message_id or draft.status not in (
        DraftStatus.SEND_UNKNOWN,
        DraftStatus.SEND_FAILED,
    ):
        return False
    updated = apply(
        session,
        draft,
        Action.CONFIRM_SENT,
        SYSTEM_SEND,
        expected_version=draft.version,
        now=now,
        extra={"provider_message_id": provider_id, "sent_at": now, "send_error": None},
    )
    return updated is not None


def reconcile(
    session: Session,
    provider: MailProvider,
    *,
    org_id: str,
    draft_id: uuid.UUID,
    actor: str,
    now: datetime,
    lease: timedelta = DEFAULT_SEND_LEASE,
) -> SendResult:
    """Settle a `send_unknown` draft, or a `sending` one whose claim is older than the lease.

    Never sends. Found by Message-ID → `sent`. Not found → `send_unknown`, left for a human
    (`resolve_send`): a mailbox search can lag, so "not found" is not "not sent".
    """
    mailbox = _mailbox_of(provider)
    draft = load_draft(session, org_id, draft_id)
    status = DraftStatus(draft.status)
    stale = status is DraftStatus.SENDING and claim_is_stale(utc(draft.send_claimed_at), now, lease)
    if status is not DraftStatus.SEND_UNKNOWN and not stale:
        raise Conflict(f"nothing to reconcile: draft is {draft.status}")
    _require_mailbox(session, draft, load_message(session, draft), mailbox, actor)
    found, via = _find_ours(session, provider, draft, now)
    if found is None and status is DraftStatus.SENDING and call_in_flight(draft.outbound_message_id):
        raise Conflict("the provider call is still running; try again later")
    if found is not None:
        if not _confirm_found(session, draft, found, actor, now, _via("reconcile", via)):
            session.rollback()
            raise Conflict("draft changed meanwhile; reload it")
        session.commit()
        return SendResult(SENT, load_draft(session, org_id, draft_id), "found")
    refs = {
        **transition_refs(draft, draft.status, DraftStatus.SEND_UNKNOWN, draft.version),
        "attempt": draft.send_attempts,
        "result": "not_found",
    }
    if status is DraftStatus.SENDING:
        updated = apply(
            session,
            draft,
            Action.MARK_UNKNOWN,
            actor,
            expected_version=draft.version,
            now=now,
            extra={"send_error": "claim expired; not found by Message-ID"},
        )
        if updated is None:
            session.rollback()
            raise Conflict("draft changed meanwhile; reload it")
        refs["version"] = draft.version + 1
    record(session, actor=actor, action="send.reconcile", entity=_entity(draft), refs=refs)
    session.commit()
    return SendResult(UNKNOWN, load_draft(session, org_id, draft_id), "not_found")


def resolve_send(
    session: Session,
    provider: MailProvider,
    *,
    org_id: str,
    draft_id: uuid.UUID,
    reviewer: str,
    expected_version: int,
    outcome: str,
    now: datetime,
    lease: timedelta = DEFAULT_SEND_LEASE,
) -> SendResult:
    """A human settles a `send_unknown` draft.

    - `sent`: the reviewer confirms it left (e.g. seen in the mailbox): → `sent`.
    - `not_sent`: allowed only once the last claim is older than the lease and `find_sent` still
      misses; → `send_failed`, from which a reviewer may send again (same Message-ID, checked
      with `find_sent` once more right before).
    """
    if outcome not in ("sent", "not_sent"):
        raise InvalidInput("outcome must be sent or not_sent")
    mailbox = _mailbox_of(provider)
    draft = load_draft(session, org_id, draft_id)
    if draft.status != DraftStatus.SEND_UNKNOWN:
        raise Conflict(f"only a send_unknown draft can be resolved; this one is {draft.status}")
    if draft.version != expected_version:
        raise Conflict(f"draft changed (version {draft.version}, expected {expected_version})")
    _require_mailbox(session, draft, load_message(session, draft), mailbox, reviewer)
    found, via = _find_ours(session, provider, draft, now)
    if found is not None:
        # Whatever the human said, the provider has it: record the truth.
        if not _confirm_found(session, draft, found, SYSTEM_RECONCILE, now, _via("resolve_check", via)):
            session.rollback()
            raise Conflict("draft changed meanwhile; reload it")
        session.commit()
        return SendResult(SENT, load_draft(session, org_id, draft_id), "found")
    if outcome == "not_sent" and getattr(provider, "miss_proves_not_sent", False) is not True:
        raise Conflict(NOT_SENT_UNPROVABLE)
    if outcome == "not_sent" and call_in_flight(draft.outbound_message_id):
        raise Conflict("the provider call may still be running: it can still succeed; try again later")
    if outcome == "not_sent" and not may_resolve_not_sent(utc(draft.send_claimed_at), now, lease, False):
        raise Conflict("too early to declare it not sent: wait for the send lease to pass, then retry")
    action = Action.CONFIRM_SENT if outcome == "sent" else Action.RESOLVE_NOT_SENT
    extra = {"sent_at": now} if outcome == "sent" else {}
    try:
        updated = apply(
            session, draft, action, reviewer, expected_version=expected_version, now=now, extra=extra
        )
    except InvalidTransition as exc:
        raise Conflict(str(exc)) from exc
    if updated is None:
        session.rollback()
        raise Conflict("draft changed meanwhile; reload it")
    record(
        session,
        actor=reviewer,
        action="send.resolve",
        entity=_entity(draft),
        refs={
            **transition_refs(draft, draft.status, updated.status, expected_version + 1),
            "outcome": outcome,
            "attempt": draft.send_attempts,
        },
    )
    session.commit()
    return SendResult(updated.status.value, load_draft(session, org_id, draft_id), outcome)


def stale_or_unknown(session: Session, org_id: str, now: datetime, lease: timedelta) -> list[uuid.UUID]:
    """Drafts reconcile should look at: `send_unknown`, and `sending` claims older than the lease."""
    rows = session.execute(
        select(DraftRecord.id, DraftRecord.status, DraftRecord.send_claimed_at).where(
            DraftRecord.org_id == org_id,
            DraftRecord.status.in_([DraftStatus.SENDING, DraftStatus.SEND_UNKNOWN]),
        )
    ).all()
    return [
        rid
        for rid, status, claimed in rows
        if status == DraftStatus.SEND_UNKNOWN or claim_is_stale(utc(claimed), now, lease)
    ]

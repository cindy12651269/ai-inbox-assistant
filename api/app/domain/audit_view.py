"""What a reviewer may see of an audit row's payload (task 2.1). Pure.

An allow-list per action. An unknown action, an unknown key and a value of an unexpected shape show
nothing: the payload also holds model output, reasons, error text, contact keys and provider ids,
none of which leaves the database through here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from app.domain.accounting import SyncError
from app.domain.crm import CrmProblem, SkipReason
from app.domain.extraction_push import PushError
from app.domain.notices import CancelReason, NoticeError
from app.domain.send_reasons import SEND_REASONS

_WORD = re.compile(r"[a-z][a-z0-9_]{0,39}")  # a status, category or flag, never free text


def _word(value: Any) -> bool:
    return isinstance(value, str) and _WORD.fullmatch(value) is not None


def _words(value: Any) -> bool:
    return isinstance(value, list) and all(_word(v) for v in value)


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _flag(value: Any) -> bool:
    return isinstance(value, bool)


def _reason_code(value: Any) -> bool:
    return isinstance(value, str) and value in SEND_REASONS


def _error_code(value: Any) -> bool:
    codes = (*PushError, *NoticeError, *CrmProblem, *SkipReason, *SyncError)
    return isinstance(value, str) and value in codes


def _cancel_reason(value: Any) -> bool:
    return isinstance(value, str) and value in tuple(CancelReason)


_KINDS: dict[Callable[[Any], bool], str] = {
    _word: "from_status to_status status draft_status category urgency outcome result step stage "
    "dispatched_by provider via kind type tool",
    _words: "flags guardrail_flags new_flags",
    _count: (
        "attempt attempts of version input_tokens output_tokens inputs chunks replaced_chunks pages "
        "failures candidates similar fetched stored duplicates duplicates_content rejected documents_reused "
        "updated created unchanged invalid kept_opted_out yes_revoked queued_ended "
        "skipped size_bytes text_length title_length old_length new_length used cap backlog seconds "
        "http_status extraction_version queued steps_done waiting"
    ),
    _flag: "valid auto_send_allowed outcome_stored applied request_cleared new_contact push_queued on "
    "address_changed crm_queued name_changed found_earlier total_differs "
    "cost_known",
    _reason_code: "reason_code",
    _error_code: "error_code",
    _cancel_reason: "cancel_reason",
}
_CHECKS = {key: check for check, keys in _KINDS.items() for key in keys.split()}

_TRANSITION = "from_status to_status version"
_MEMORY = "text_length"
_TASK = "urgency"

# action -> the payload keys that are shown
_ALLOWED: dict[str, str] = {
    "llm.call": "provider valid attempt of input_tokens output_tokens",
    "embedding.call": "valid inputs",
    "triage.claim": "from_status to_status",
    "triage.step_reused": "step provider",
    "triage.skipped": "status",
    "triage.capped": "used cap",
    "triage.needs_human": "to_status failures",
    "triage.failed": "from_status to_status",
    "triage.fallback": "attempts",
    "worker.outage_started": "backlog",
    "worker.outage_ended": "backlog seconds",
    "draft.create": "to_status draft_status category urgency auto_send_allowed guardrail_flags",
    "draft.guardrail": "flags auto_send_allowed",
    "draft.flags_acknowledged": "flags",
    "draft.approve": f"{_TRANSITION} guardrail_flags via crm_queued",
    "draft.edit": f"{_TRANSITION} guardrail_flags new_flags via crm_queued",
    "draft.reject": _TRANSITION,
    "send.claim": f"{_TRANSITION} attempt dispatched_by",
    "send.success": f"{_TRANSITION} attempt outcome_stored",
    "send.failed": f"{_TRANSITION} attempt outcome_stored",
    "send.unknown": f"{_TRANSITION} attempt outcome_stored",
    "send.refused": f"{_TRANSITION} reason_code",
    "send.blocked": f"{_TRANSITION} attempt outcome_stored stage request_cleared reason_code",
    "send.queued": "status version reason_code",
    "send.deferred": "status version reason_code",
    "send.cancelled": "version",
    "send.expired": "status version reason_code",
    "send.request_void": "version reason_code",
    "send.reconcile": f"{_TRANSITION} attempt result",
    "send.reconciled": f"{_TRANSITION} attempt",
    "send.reconcile_fallback": "result candidates similar",
    "send.resolve": f"{_TRANSITION} attempt outcome",
    "send.deadline_exceeded": "attempt",
    "extraction.create": "status pages push_queued",
    "extraction.approve": f"{_TRANSITION} push_queued",
    "extraction.correct": f"{_TRANSITION} push_queued",
    "extraction.reject": _TRANSITION,
    "extraction.reopen": _TRANSITION,
    "extraction.repeated_failure": "from_status to_status failures",
    "push.attempt": "extraction_version attempt outcome http_status error_code",
    "push.failed": "extraction_version attempts",
    "push.cancelled": "extraction_version attempts",
    "push.requeued": "extraction_version attempts",
    "crm.attempt": "attempt outcome steps_done http_status error_code",
    "crm.failed": "attempts steps_done",
    "crm.skipped": "attempts error_code",
    "crm.requeued": "attempts",
    "invoice.confirmed": "extraction_version name_changed",
    "invoice.attempt": "extraction_version attempt outcome http_status error_code",
    "invoice.synced": "extraction_version attempts found_earlier total_differs",
    "invoice.failed": "extraction_version attempts",
    "invoice.cancelled": "extraction_version attempts",
    "invoice.requeued": "extraction_version attempts name_changed",
    "invoice.paused": "waiting error_code",
    "document.download": "size_bytes",
    "org.create": "",
    "billing.customer_created": "",
    "billing.checkout_started": "",
    "billing.subscription": "status applied",
    "billing.invoice": "status queued",
    "notice.setting": "kind on address_changed",
    "notice.queued": "type",
    "notice.attempt": "type attempt outcome http_status error_code",
    "notice.cancelled": "type attempts cancel_reason",
    "kb.ingest": "outcome chunks replaced_chunks",
    "kb.delete": "chunks",
    "kb.upload_refused": "size_bytes",
    "contact.import": "created updated unchanged invalid kept_opted_out yes_revoked",
    "contact.pause": "",
    "contact.resume": "",
    "contact.opt_out": "new_contact queued_ended",
    "automation.pause": "version",
    "automation.resume": "version",
    "memory.create": _MEMORY,
    "memory.update": "old_length new_length version",
    "memory.delete": "version",
    "voice.tool_started": "tool",
    "voice.tool_call": "tool outcome",
    "voice.call_ended": "outcome seconds cost_known",
    "task.create": f"{_TASK} status title_length",
    "task.update": f"{_TASK} status from_status version",
    "notify.sent": _TASK,
    "notify.failed": _TASK,
    "mail.fetch": "fetched stored duplicates duplicates_content rejected documents_reused",
    "backfill.rfc_message_id": "updated skipped",
}


def details(action: str, payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """The part of one row's payload that may be shown."""
    shown = {}
    for key in _ALLOWED.get(action, "").split():
        value = (payload or {}).get(key)
        if _CHECKS[key](value):
            shown[key] = value
    return shown

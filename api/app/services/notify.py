"""Notify about a task, once (task 1.9, ADR 0022).

`notify_task` never raises and never blocks the caller: a failure is audited and swallowed. The
notice is claimed first (`notified_at`, committed), then sent, so two runs cannot both send it. A
send that definitely did not arrive releases the claim; one that may have arrived (a timeout)
keeps it, so the same notice is not sent twice. Audit rows hold ids, kind, urgency, channel and the
HTTP status, never the text of the notice or the webhook.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Task
from app.domain.notify import Notifier, NotifyError, notice_text, task_link

ACTOR = "system:notify"


def _audit(session: Session, action: str, task: Task, notifier: Notifier, **extra) -> None:
    record(
        session,
        actor=ACTOR,
        action=action,
        entity=f"task:{task.id}",
        refs={
            "org_id": task.org_id,
            "task_id": task.id,
            "kind": task.kind,
            "urgency": task.urgency,
            "channel": notifier.channel,
            **extra,
        },
    )


def notify_task(session: Session, notifier: Notifier | None, task: Task, *, link_base: str | None) -> bool:
    """Send the task's notice if it was not sent before. True if a notice was sent now."""
    if notifier is None:
        return False
    try:
        return _notify(session, notifier, task, link_base)
    except Exception:
        try:
            session.rollback()
        except Exception:  # the session is unusable; the caller's own work is already committed
            pass
        return False


def _claim(session: Session, task: Task) -> bool:
    won = session.execute(
        update(Task)
        .where(Task.id == task.id, Task.org_id == task.org_id, Task.notified_at.is_(None))
        .values(notified_at=datetime.now(UTC))
    ).rowcount
    session.commit()
    return won == 1


def _release(session: Session, task: Task) -> None:
    session.execute(
        update(Task).where(Task.id == task.id, Task.org_id == task.org_id).values(notified_at=None)
    )


def _notify(session: Session, notifier: Notifier, task: Task, link_base: str | None) -> bool:
    text = notice_text(task.id, task.kind, task.urgency, task_link(link_base, task.id))
    if not _claim(session, task):
        return False
    try:
        status = notifier.post(text)
    except NotifyError as exc:
        if not exc.delivered_unknown:
            _release(session, task)
        _audit(
            session,
            "notify.failed",
            task,
            notifier,
            reason=exc.reason,
            http_status=exc.status,
            delivery_unknown=exc.delivered_unknown,
        )
        session.commit()
        return False
    _audit(session, "notify.sent", task, notifier, http_status=status)
    session.commit()
    return True

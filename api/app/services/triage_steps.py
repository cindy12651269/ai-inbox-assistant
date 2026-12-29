"""Stored step outputs of triage runs that have not stored their outcome yet (task 2.6).

The store only saves a model call: nothing here may fail a run. A read that goes wrong is a miss
and a write that goes wrong is reported, never raised. Both use their own session, so the run's
session is left as it was. No stored output is ever logged.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Select, delete, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session, sessionmaker

from app.db.audit import record
from app.db.models import Message, TriageStep
from app.db.org import bind_org

log = logging.getLogger(__name__)


class Saved(StrEnum):
    STORED = "stored"  # the step and its audit rows are committed
    LOST = "lost"  # another run holds the message now: nothing was written
    # The transaction failed; the caller keeps the audit entries. If it was the commit itself that
    # failed, the database may have applied it all the same: writing the entries again must allow
    # for that.
    FAILED = "failed"


@dataclass(frozen=True)
class StoredStep[S: BaseModel]:
    output: S
    model: str  # as reported by the call that made the output


class StepStore:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def holds_claim(self, org_id: str, message_id: uuid.UUID, claimed_at: datetime) -> bool:
        """Whether the run that claimed at `claimed_at` still holds the message. Asked before a
        model call, so that a run that was taken over makes no more of them. True if the database
        cannot say: the writes check again."""
        try:
            with self._sessions() as session:
                bind_org(session, org_id)
                return session.scalar(_held(org_id, message_id, claimed_at)) is not None
        except Exception as exc:
            log.warning("claim not checked: error=%s", type(exc).__name__)
            return True

    def load[S: BaseModel](
        self, org_id: str, message_id: uuid.UUID, step: str, key_hash: str, schema: type[S]
    ) -> StoredStep[S] | None:
        """The stored output of this very call, validated again as a model's reply is, or None."""
        query = select(TriageStep.output, TriageStep.model).where(
            TriageStep.org_id == org_id,
            TriageStep.message_id == message_id,
            TriageStep.step == step,
            TriageStep.key_hash == key_hash,
        )
        try:
            with self._sessions() as session:
                bind_org(session, org_id)
                row = session.execute(query).one_or_none()
            if row is None:
                return None
            return StoredStep(schema.model_validate_json(json.dumps(row.output)), row.model)
        except Exception as exc:  # the type only: a validation error quotes the output
            log.warning("stored step not usable: step=%s error=%s", step, type(exc).__name__)
            return None

    def save(
        self,
        org_id: str,
        message_id: uuid.UUID,
        claimed_at: datetime,
        step: str,
        key_hash: str,
        output: BaseModel,
        model: str,
        audit: Sequence[dict[str, Any]],
    ) -> Saved:
        """In one transaction: check that the run that claimed at `claimed_at` still holds the
        message, store the step in place of its older row, and write `audit` (keyword arguments for
        `db.audit.record`)."""
        # FOR UPDATE: a takeover waits for this commit, or has already changed the claim.
        held = _held(org_id, message_id, claimed_at).with_for_update()
        try:
            with self._sessions() as session:
                bind_org(session, org_id)
                if session.scalar(held) is None:
                    return Saved.LOST
                _upsert(
                    session,
                    org_id=org_id,
                    message_id=message_id,
                    step=step,
                    key_hash=key_hash,
                    output=output.model_dump(mode="json"),
                    model=model,
                    created_at=datetime.now(UTC),
                )
                for entry in audit:
                    record(session, **entry)
                session.commit()
            return Saved.STORED
        except Exception as exc:
            log.warning("step not stored: step=%s error=%s", step, type(exc).__name__)
            return Saved.FAILED


def _held(org_id: str, message_id: uuid.UUID, claimed_at: datetime) -> Select:
    return select(Message.id).where(
        Message.id == message_id,
        Message.org_id == org_id,
        Message.triage_status == "processing",
        Message.triage_claimed_at == claimed_at,
    )


def _upsert(session: Session, **values: Any) -> None:
    dialect = postgresql if session.get_bind().dialect.name == "postgresql" else sqlite
    statement = dialect.insert(TriageStep).values(**values)
    keys = ["org_id", "message_id", "step"]
    replaced = {k: statement.excluded[k] for k in values if k not in keys}
    session.execute(statement.on_conflict_do_update(index_elements=keys, set_=replaced))


def delete_steps(session: Session, org_id: str, message_id: uuid.UUID) -> None:
    """Drop the message's stored steps, in the caller's transaction: the one that stores its
    outcome."""
    session.execute(
        delete(TriageStep).where(TriageStep.org_id == org_id, TriageStep.message_id == message_id)
    )

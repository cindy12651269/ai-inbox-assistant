"""Set one contact's consent, for the seeds and command line tools. It overwrites what is stored, an
opt-out included, so the CSV import does not use it (`services.contact_import`)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Contact
from app.domain.consent import Channel, zone
from app.domain.ids import is_valid_org_id


def upsert_contact(
    session: Session,
    *,
    org_id: str,
    email: str,
    consents: Iterable[Channel],
    opted_out: bool = False,
    timezone: str = "UTC",
    actor: str,
    now: datetime | None = None,
) -> Contact:
    """Create or update a contact's consent, with an audit row (the address itself is never
    audited: only the contact id). Does not commit."""
    if not is_valid_org_id(org_id):
        raise ValueError("org_id must be a lowercase slug or a UUID")
    if zone(timezone) is None:  # the send layer would block every message to this contact
        raise ValueError("timezone must be a known IANA time zone name")
    now = now or datetime.now(UTC)
    address = email.strip().lower()
    contact = session.scalar(select(Contact).where(Contact.org_id == org_id, Contact.email == address))
    created = contact is None
    if contact is None:
        contact = Contact(org_id=org_id, email=address)
        session.add(contact)
    contact.consents = sorted(c.value for c in consents)
    # Granted by hand, which is the one way to lift a revocation.
    contact.revoked = sorted(set(contact.revoked or ()) - set(contact.consents))
    contact.opted_out = opted_out
    contact.timezone = timezone
    contact.updated_at = now
    session.flush()
    record(
        session,
        actor=actor,
        action="contact.create" if created else "contact.update",
        entity=f"contact:{contact.id}",
        refs={
            "org_id": org_id,
            "contact_id": contact.id,
            "consents": list(contact.consents),
            "opted_out": opted_out,
        },
    )
    return contact

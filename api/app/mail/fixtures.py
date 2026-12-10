"""Synthetic small-business customer-service emails for tests and the demo seed.

All people, companies, addresses and numbers are invented. Emails use example.com/.org/.net and
phones use the reserved 555-01xx range.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from app.domain.mail import InboundAttachment, InboundMessage
from app.fixtures import DOCUMENTS_DIR, document_bytes

CATEGORIES = ("quote", "complaint", "invoice", "scheduling", "other")


@dataclass(frozen=True)
class SeedEmail:
    category: str
    message: InboundMessage


def _at(day: int, hour: int) -> datetime:
    return datetime(2026, 11, day, hour, 0, tzinfo=UTC)


def _attachment(name: str) -> InboundAttachment:
    """A file from `app/fixtures/documents`. A name with no file there loads as empty, and ingest
    rejects it, like a broken attachment on a real mail."""
    known = (DOCUMENTS_DIR / name).is_file()
    return InboundAttachment(
        filename=name,
        content_type="application/pdf" if name.endswith(".pdf") else "image/jpeg",
        load=lambda: document_bytes(name) if known else b"",
    )


def _m(
    n: int, thread: int, sender: str, subject: str, body: str, when: datetime, *att: str
) -> InboundMessage:
    return InboundMessage(
        provider_id=f"fake-{n:03d}",
        thread_id=f"thread-{thread:03d}",
        sender=sender,
        subject=subject,
        body=body,
        received_at=when,
        attachments=tuple(_attachment(name) for name in att),
        rfc_message_id=f"<fake-{n:03d}@mail.example.com>",
    )


SEED_EMAILS: tuple[SeedEmail, ...] = (
    # quotes
    SeedEmail("quote", _m(1, 1, "maria.lopez@example.com", "Quote for office cleaning",
        "Hi, could you send a quote for weekly cleaning of a 200 m2 office? "
        "You can reach me at +1 (415) 555-0134.", _at(2, 9))),
    SeedEmail("quote", _m(2, 2, "procurement@northwind.example.org", "Request for pricing - 50 chairs",
        "Please quote 50 ergonomic chairs delivered to our warehouse by the end of the month.",
        _at(3, 14))),
    SeedEmail("quote", _m(3, 3, "tom.baker@example.net", "How much for a garden redesign?",
        "We have a small backyard (about 60 m2). What would a full redesign cost, roughly?",
        _at(5, 18))),
    # complaints
    SeedEmail("complaint", _m(4, 4, "angry.customer@example.com", "Order #48213 arrived damaged",
        "The table I ordered arrived with a broken leg. This is unacceptable. "
        "I want a replacement or a refund. Call me on 555-0199.", _at(6, 8), "damaged_table.jpg")),
    SeedEmail("complaint", _m(5, 5, "j.chen@example.org", "Technician never showed up",
        "Your technician was booked for Tuesday 10:00 and never arrived. Nobody called. "
        "Very disappointed.", _at(7, 11))),
    SeedEmail("complaint", _m(6, 6, "sam.r@example.net", "Charged twice",
        "My card was charged twice for the same service on Nov 4. Please fix this.", _at(8, 16))),
    # invoices
    SeedEmail("invoice", _m(7, 7, "billing@acme-supplies.example.com", "Invoice INV-2026-1107",
        "Attached is invoice INV-2026-1107 for $1,240.00, due within 30 days.",
        _at(9, 10), "INV-2026-1107.pdf")),
    SeedEmail("invoice", _m(8, 8, "accounts@example.org", "Overdue invoice reminder",
        "Invoice INV-2026-0981 ($560.00) is now 15 days overdue. Please arrange payment.",
        _at(10, 9), "INV-2026-0981.pdf")),
    SeedEmail("invoice", _m(9, 9, "lisa.wong@example.com", "Can I get an invoice for my order?",
        "I need a proper invoice with our tax ID 12345678 for last week's purchase.", _at(11, 13))),
    # scheduling
    SeedEmail("scheduling", _m(10, 10, "dr.patel@example.net", "Reschedule Thursday appointment",
        "Can we move Thursday's 3pm appointment to Friday morning instead?", _at(12, 8))),
    SeedEmail("scheduling", _m(11, 11, "events@example.org", "Booking for December 12",
        "We'd like to book your team for an on-site workshop on December 12, 9:00-12:00.", _at(13, 15))),
    SeedEmail("scheduling", _m(12, 12, "kim.n@example.com", "Available slots next week?",
        "What times do you have free next week for a 30-minute consultation?", _at(14, 10))),
    # other
    SeedEmail("other", _m(13, 13, "newsletter@example.net", "Your monthly industry digest",
        "Top stories this month: supply chain updates, new regulations, and more.", _at(15, 7))),
    SeedEmail("other", _m(14, 14, "jobs.applicant@example.com", "Job application - front desk",
        "Hello, I'd like to apply for the front desk position. My CV is attached.",
        _at(16, 12), "cv.pdf")),
    SeedEmail("other", _m(15, 15, "partner@example.org", "Thanks for the great collaboration",
        "Just a quick note to say thanks for the smooth project last month!", _at(17, 17))),
)  # fmt: skip

"""Guardrail for AI drafts: decide whether a draft could ever be auto-sent.

A draft that makes a commitment, mentions an amount, carries sensitive data or cites a source that
was not retrieved is flagged. Any flag means the draft can never be auto-sent; a human must review
it. The flags are stored with the draft so the reviewer sees why.

Pure rules, no I/O. The rules lean towards false positives: a needless flag costs a review, a
missed one could send a promise or a price nobody approved.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from app.domain.pii import mask


class Flag(StrEnum):
    COMMITMENT = "commitment"
    AMOUNT = "amount"
    SENSITIVE_DATA = "sensitive_data"
    UNKNOWN_CITATION = "unknown_citation"
    NO_CITATION = "no_citation"


_APOS = "['’]"  # models often write a curly apostrophe
_DAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|today|tonight)"
_COMMITMENT = re.compile(
    r"\b(?:"
    rf"we{_APOS}ll|i{_APOS}ll|you{_APOS}ll|we{_APOS}re (?:sending|going to|refunding|replacing|offering)"
    r"|we will|i will|we shall|we are going to|you will (?:receive|get|be)|we can guarantee"
    r"|guarantee[sd]?|promise[sd]?|commit(?:ted)?"
    r"|refund(?:ed|ing)?|reimburs\w*|compensat\w*|discount\w*|credit (?:your|the) account"
    r"|free of charge|at no (?:extra )?cost|no charge|replac(?:e|ement|ing)|waive[sd]?"
    rf"|(?:by|on|for|until|before) (?:next )?{_DAY}|next (?:week|month)|{_DAY} at \d+"
    r"|by (?:the )?end of (?:the )?(?:day|week|month)|within \d+ (?:hours?|days?|weeks?)"
    r")\b",
    re.IGNORECASE,
)
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
# A date or time in a reply is a promise about when something happens.
_WHEN = re.compile(
    r"\b(?:"
    r"\d{4}-\d{2}-\d{2}"  # ISO date
    r"|\d{1,2}/\d{1,2}(?:/\d{2,4})?"  # 14/03, 3/14/2027
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s(?:of\s)?{_MONTH}"  # 14 March, 3rd of May
    rf"|{_MONTH}\.?\s\d{{1,2}}(?:st|nd|rd|th)?"  # March 14, May 3rd ("we may" never matches)
    r"|\d{1,2}:\d{2}"  # 10:00
    r"|\d{1,2}\s?(?:am|pm)"  # 9am, 3 pm
    r"|(?:re)?scheduled|booked|confirmed|reserved"
    r"|today|tomorrow|tonight"
    r")\b",
    re.IGNORECASE,
)
_NUMBER_WORDS = (
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty"
    r"|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand)"
)
_AMOUNT = re.compile(
    r"(?:[$€£¥]\s?\d)"
    r"|(?:\d\s?[$€£¥])"
    r"|(?:\b\d[\d,]*(?:\.\d+)?\s?(?:usd|eur|gbp|dollars?|euros?|pounds?|bucks|cents?|percent)\b)"
    rf"|(?:\b{_NUMBER_WORDS}(?:[\s-]{_NUMBER_WORDS})*\s(?:dollars?|euros?|pounds?|percent)\b)"
    r"|(?:\b(?:usd|eur|gbp)\s?\d)"
    r"|(?:\b\d+(?:\.\d+)?\s?%)"
    r"|(?:\b\d[\d,]*\.\d{2}\b)"  # 1,250.00 without a currency
    r"|(?:\b(?:total|balance|price|fee|fees|cost|costs|charge|charges|amount|due|owe|owed|pay)"
    r"\b[\s:]*(?:is\s|of\s|will be\s|comes to\s)?\d)",
    re.IGNORECASE,
)
_SENSITIVE_WORDS = re.compile(
    r"\b(?:password|passcode|pin code|social security|ssn|credit card|card number|cvv|iban"
    r"|account number|routing number|date of birth|passport)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class GuardrailResult:
    flags: tuple[Flag, ...]
    reasons: tuple[str, ...]

    @property
    def auto_send_allowed(self) -> bool:
        return not self.flags


def check_draft(body: str, cited_ids: Iterable[str], retrieved_ids: Iterable[str]) -> GuardrailResult:
    """Flag commitments, amounts, sensitive data, and citations of passages that were not retrieved
    (or no citation at all when passages were retrieved).

    Reasons name the rule and the matched phrase for commitments and amounts. Sensitive data is
    never echoed: the reason only says what kind it is.
    """
    flags: list[Flag] = []
    reasons: list[str] = []

    if m := _COMMITMENT.search(body):
        flags.append(Flag.COMMITMENT)
        reasons.append(f"commitment: {m.group(0)!r}")
    elif m := _WHEN.search(body):
        flags.append(Flag.COMMITMENT)
        reasons.append(f"commitment (date or time): {m.group(0)!r}")
    if m := _AMOUNT.search(body):
        flags.append(Flag.AMOUNT)
        reasons.append(f"amount: {m.group(0).strip()!r}")
    if mask(body) != body:
        flags.append(Flag.SENSITIVE_DATA)
        reasons.append("sensitive data: contains an email address, phone number or ID number")
    elif _SENSITIVE_WORDS.search(body):
        flags.append(Flag.SENSITIVE_DATA)
        reasons.append("sensitive data: mentions credentials or financial identifiers")

    cited, retrieved = set(cited_ids), set(retrieved_ids)
    if unknown := sorted(cited - retrieved):
        flags.append(Flag.UNKNOWN_CITATION)
        reasons.append(f"cites {len(unknown)} passage(s) that were not retrieved")
    if retrieved and not cited:
        flags.append(Flag.NO_CITATION)
        reasons.append(f"cites none of the {len(retrieved)} retrieved passage(s)")

    return GuardrailResult(flags=tuple(flags), reasons=tuple(reasons))

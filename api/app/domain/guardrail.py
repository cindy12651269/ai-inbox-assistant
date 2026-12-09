"""Guardrail for AI drafts: decide whether a draft could ever be auto-sent.

A draft that makes a commitment, mentions an amount, carries sensitive data, cites a source that
was not retrieved, was written with no source at all, or answers a quote or invoice is flagged.
Any flag means the draft can never be auto-sent; a human must review it. The flags are stored
with the draft so the reviewer sees why.

Pure rules, no I/O. The rules lean towards false positives: a needless flag costs a review, a
missed one could send a promise or a price nobody approved.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from app.domain.pii import mask
from app.domain.triage import Category

# The longest body the guardrail scans: the DraftReply cap and the review API's edit cap. The rules
# (and `pii.mask`) are super-linear on adversarial input, so the length is bounded (ADR 0007).
MAX_BODY_CHARS = 5000


class Flag(StrEnum):
    COMMITMENT = "commitment"
    AMOUNT = "amount"
    SENSITIVE_DATA = "sensitive_data"
    UNKNOWN_CITATION = "unknown_citation"
    NO_CITATION = "no_citation"
    NO_SOURCES = "no_sources"
    RESTRICTED_CATEGORY = "restricted_category"


# Whole categories that never auto-send, whatever the text says: a quote or an invoice reply is
# about money even when the regexes find no amount.
RESTRICTED_CATEGORIES = frozenset({Category.QUOTE, Category.INVOICE})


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
    r"|in full"
    r")\b",
    re.IGNORECASE,
)
# A future tense with an action verb is a promise even without "we" or a date: "A technician will
# arrive", "Your deposit will be returned". Bounded gap (at most two words) keeps it linear.
_ACTION = (
    r"(?:arriv\w*|return\w*|refund\w*|replac\w*|repair\w*|fix\w*|deliver\w*|ship\w*|send|sent"
    r"|dispatch\w*|credit\w*|pay|paid|cover\w*|waive\w*|visit\w*|come|call\w*|ready|done|complet\w*"
    r"|resolv\w*|sort\w*|there|reach\w*|receiv\w*|reimburs\w*|compensat\w*|honou?r\w*|cancel\w*)"
)
_FUTURE_ACTION = re.compile(
    rf"(?:\bwill|\bshall|{_APOS}ll|\bgoing to)\s+(?:\w+\s+){{0,2}}{_ACTION}\b",
    re.IGNORECASE,
)
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_WEEKDAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_NUMBER_WORDS = (
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen"
    r"|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty"
    r"|ninety|hundred|thousand|million|billion|dozen|a few|a couple of|several)"
)
# A date or time in a reply is a promise about when something happens.
_WHEN = re.compile(
    r"\b(?:"
    r"\d{4}-\d{2}-\d{2}"  # ISO date
    r"|\d{1,2}[/.]\d{1,2}(?:[/.]\d{2,4})?"  # 14/03, 3/14/2027, 09.12.2026
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s(?:of\s)?{_MONTH}"  # 14 March, 3rd of May
    rf"|{_MONTH}\.?\s\d{{1,2}}(?:st|nd|rd|th)?"  # March 14, May 3rd ("we may" never matches)
    r"|the\s\d{1,2}(?:st|nd|rd|th)"  # the 14th
    r"|\d{1,2}:\d{2}"  # 10:00
    r"|\d{1,2}\s?[ap]\.?m\.?"  # 9am, 3 pm, 11 a.m.
    r"|(?:at|between|from|around|after|before)\s\d{1,2}"  # at 10, between 9 and 11
    rf"|{_WEEKDAY}s?"  # any weekday
    r"|(?:this|next|coming)\s(?:morning|afternoon|evening|week|weekend|month)"
    rf"|(?:in|within)\s(?:\d+|{_NUMBER_WORDS})\s(?:minutes?|hours?|days?|weeks?|months?)"
    r"|(?:re)?scheduled|booked|confirmed|reserved"
    r"|today|tomorrow|tonight"
    r"|noon|midday|midnight|fortnight|(?:end|close) of (?:the )?business(?: day)?|eod|cob"
    r"|shortly|asap|as soon as possible"
    r")(?!\w)",
    re.IGNORECASE,
)
# A whole number as written in an amount: "250", "1,200", "1.250,00". It ends on a digit, so
# "$250." echoes "$250". Bounded repeat: an unbounded one rescans long digit runs ("1,1,1,...")
# from every start.
_NUM = r"\d(?:[\d,.]{0,20}\d)?"
# Amounts with an explicit currency or unit: echoed in the reason so the reviewer sees them, unless
# they are too long to be a price (see _echoable).
_AMOUNT = re.compile(
    rf"(?:[$€£¥]\s?{_NUM})"
    rf"|(?:{_NUM}\s?[$€£¥])"
    rf"|(?:\b{_NUM}\s?(?:usd|eur|gbp|dollars?|euros?|pounds?|bucks|cents?|percent|k)\b)"
    # Bounded {0,8}: an unbounded repeat is quadratic on a long run of number words.
    rf"|(?:\b{_NUMBER_WORDS}(?:[\s-]{_NUMBER_WORDS}){{0,8}}\s(?:dollars?|euros?|pounds?|bucks|cents?|percent)\b)"
    rf"|(?:\b(?:usd|eur|gbp)\s?{_NUM})"
    rf"|(?:\b{_NUM}\s?%)",
    re.IGNORECASE,
)
# A spelled-out number with no currency ("it's three hundred") is still a possible amount. "one",
# "a few" and the like are left out: "one of our technicians" is not a price.
_SPELLED_NUMBER = re.compile(
    r"\b(?:zero|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen"
    r"|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty"
    r"|ninety|hundred|thousand|million|billion|dozen|half)\b",
    re.IGNORECASE,
)
# Echo at most this many digits ("$9,999,999" or "$99,999.99"). It stays
# below the 8 digits from which `pii.mask` treats a run as a phone number or ID.
_MAX_ECHO_DIGITS = 7
# Characters of context on each side that must also be PII-free before a match is echoed. The
# window is then widened to whole whitespace-delimited tokens (up to _ECHO_TOKEN_MAX more), so an
# email or phone that starts inside it is seen whole.
_ECHO_WINDOW = 24
_ECHO_TOKEN_MAX = 256
# Any other digit at all (after NFKC, which turns "¹⁵⁰" into "150"; _has_number covers the rest).
# Listing every way to write a price, total or date by phrase lost to new wordings in three
# review rounds ("the total was 315", "1.250,00", "1.5k"), so a bare
# number is treated as a possible amount. Not echoed: it could be a date of birth.
_ANY_DIGIT = re.compile(r"\d")
_SENSITIVE_WORDS = re.compile(
    r"\b(?:password|passcode|pin code|social security|ssn|credit card|card number|cvv|iban"
    r"|account number|routing number|date of birth|passport)\b",
    re.IGNORECASE,
)


def _has_number(text: str) -> bool:
    """Any digit, or any character Unicode gives a numeric value: "½", "Ⅻ", "三". Not a regex
    on purpose: `\\d` misses these even after NFKC."""
    return bool(_ANY_DIGIT.search(text)) or any(unicodedata.numeric(c, None) is not None for c in text)


def _echoable(text: str, m: re.Match[str]) -> bool:
    """Whether a match may be shown in a reason: never a digit run longer than an amount, never
    anything `pii.mask` would hide.

    Refused if it has more than _MAX_ECHO_DIGITS digits; if it touches more digits (directly or
    across one separator), i.e. it is a piece of a longer grouped number such as
    "4111 1111 1111 1111" or "$4,111,111,111,111,111,111"; or if masking the match with some
    context around it changes anything ("tomorrow at 415-555-0134").
    """
    if sum(c.isdigit() for c in m.group(0)) > _MAX_ECHO_DIGITS:
        return False
    start, end = max(0, m.start() - _ECHO_WINDOW), min(len(text), m.end() + _ECHO_WINDOW)
    floor, ceiling = max(0, start - _ECHO_TOKEN_MAX), min(len(text), end + _ECHO_TOKEN_MAX)
    while start > floor and not text[start - 1].isspace():
        start -= 1
    while end < ceiling and not text[end].isspace():
        end += 1
    window = text[start:end]
    if mask(window) != window:
        return False
    before = text[max(0, m.start() - 2) : m.start()]
    after = text[m.end() : m.end() + 2]
    for side in (before[::-1], after):
        # Any punctuation counts as a separator ("4111–1111", "4111·1111"), not just ASCII ones.
        if side[:1].isdigit() or (side[:1] and not side[:1].isalnum() and side[1:2].isdigit()):
            return False
    return True


@dataclass(frozen=True)
class GuardrailResult:
    flags: tuple[Flag, ...]
    reasons: tuple[str, ...]

    @property
    def auto_send_allowed(self) -> bool:
        return not self.flags


def check_draft(
    body: str, cited_ids: Iterable[str], retrieved_ids: Iterable[str], *, category: Category
) -> GuardrailResult:
    """Flag commitments, amounts, sensitive data, citations of passages that were not retrieved
    (or no citation at all when passages were retrieved), drafts written with no retrieved
    passage, and quote or invoice drafts.

    The rules run on the NFKC form of the body, so look-alike characters ("¹⁵⁰", "＄") match.
    Any number in the draft raises AMOUNT: a human reviews every number. Reasons echo the matched
    phrase only for promise words and currency amounts, and never a digit run longer than an
    amount. Dates, bare numbers and sensitive data are never echoed; the reason says what kind
    it is.
    """
    if len(body) > MAX_BODY_CHARS:
        raise ValueError(f"draft body is longer than {MAX_BODY_CHARS} characters")
    flags: list[Flag] = []
    reasons: list[str] = []
    text = unicodedata.normalize("NFKC", body)

    promise = _COMMITMENT.search(text) or _FUTURE_ACTION.search(text)
    when = _WHEN.search(text)
    if promise or when:
        flags.append(Flag.COMMITMENT)
        if promise:
            shown = (
                repr(promise.group(0))
                if _echoable(text, promise)
                else "a promise (not shown: long number or personal data nearby)"
            )
            reasons.append(f"commitment: {shown}")
        if when:
            # The matched text is not echoed: a date can be personal (a date of birth).
            reasons.append("commitment: mentions a date, time or day")
    if m := _AMOUNT.search(text):
        flags.append(Flag.AMOUNT)
        if _echoable(text, m):
            reasons.append(f"amount: {m.group(0).strip()!r}")
        else:
            reasons.append(
                "amount: contains a currency amount (not shown: long number or personal data nearby)"
            )
    elif _has_number(body) or _has_number(text):
        flags.append(Flag.AMOUNT)
        reasons.append("amount: contains a number (possible price, total, quantity or date)")
    elif _SPELLED_NUMBER.search(text):
        flags.append(Flag.AMOUNT)
        reasons.append("amount: contains a spelled-out number (possible price, total or quantity)")
    if mask(body) != body or (text != body and mask(text) != text):
        flags.append(Flag.SENSITIVE_DATA)
        reasons.append("sensitive data: contains an email address, phone number or ID number")
    elif _SENSITIVE_WORDS.search(text):
        flags.append(Flag.SENSITIVE_DATA)
        reasons.append("sensitive data: mentions credentials or financial identifiers")

    cited, retrieved = set(cited_ids), set(retrieved_ids)
    if not retrieved:
        flags.append(Flag.NO_SOURCES)
        reasons.append("no passages were retrieved: the draft is not grounded in any source")
    if unknown := sorted(cited - retrieved):
        flags.append(Flag.UNKNOWN_CITATION)
        reasons.append(f"cites {len(unknown)} passage(s) that were not retrieved")
    if retrieved and not cited:
        flags.append(Flag.NO_CITATION)
        reasons.append(f"cites none of the {len(retrieved)} retrieved passage(s)")

    if category in RESTRICTED_CATEGORIES:
        flags.append(Flag.RESTRICTED_CATEGORY)
        reasons.append(f"category {category.value!r} is never auto-sent: quotes and invoices state prices")

    return GuardrailResult(flags=tuple(flags), reasons=tuple(reasons))

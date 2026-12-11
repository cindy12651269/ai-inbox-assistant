"""Read invoice and quote fields from OCR text, by label (ADR 0008). Pure, no model.

Each field gets a value, a confidence and its source page. The confidence is the lowest OCR
confidence among the words of the value. It is capped at AMBIGUOUS, below the review threshold,
unless the text leaves no doubt, so a guess always reaches a human. The rule is strict on purpose,
because a wrong value that looks certain would skip review:

- the label starts the line and the value ends it (nothing before or after);
- the document gives no second, different value for the field;
- the value has one reading: not a bare "$", 03/04/2026 or 1,240. A dotted date such as 11.09.2026
  is read day first, and trusted only in a document with a European signal (ADR 0012);
- a total such as 1,24 may be 1,240 with a digit lost, unless the currency or the arithmetic says no;
- nothing was cut off: no value from a truncated line, no total when a page had too many lines;
- no other amount is larger than the total, and no total-like line was left unread;
- the arithmetic holds where it is printed: line items give the subtotal, subtotal and tax the total;
- the label fits the document type (a quote number on an invoice is doubtful).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from app.domain.extraction import CURRENCIES, FIELD_NAMES, DocType, ExtractedField
from app.domain.ocr import OcrPage, OcrWord

AMBIGUOUS = 0.6
MAX_LINE_CHARS = 300
MAX_LINES_PER_PAGE = 400
MAX_VALUE_CHARS = 200
# Currencies of places that write the day first. Not SEK: Swedish invoices mostly use ISO dates.
DAY_FIRST_CURRENCIES = frozenset({"EUR", "CHF", "PLN", "CZK", "DKK", "NOK", "TRY"})

_I = re.IGNORECASE
_DOC = r"(?:invoice|quotation|quote|estimate)"
_SEP = r"\s*[:#.]?\s*"
_CODE = "(?:" + "|".join(sorted(CURRENCIES)) + r")\b"

_LABEL_NO = r"(?:number|no\b\.?|nr\b\.?|ref\b\.?|#)"
_NUMBER = re.compile(rf"\b({_DOC}|document)\s*{_LABEL_NO}{_SEP}([A-Z0-9][A-Z0-9/\-]{{2,39}})", _I)
# A title line is the document's kind, optionally with its number, and nothing else. A labelled
# number ("Invoice number: ...") is not a title: a receipt can quote one.
_TITLE = re.compile(rf"(?:tax\s+|sales\s+|commercial\s+)?({_DOC})(?:\s+#?[A-Z0-9/\-]*\d[A-Z0-9/\-]*)?", _I)
_MENTION = re.compile(rf"\b({_DOC})\b", _I)
_OTHER_KIND = re.compile(
    r"(?:credit\s+(?:note|memo)|receipt|(?:account\s+)?statement|(?:payment\s+)?reminder|purchase\s+order"
    r"|delivery\s+note|packing\s+(?:list|slip)|pro[\s\-]?forma|order\s+confirmation|remittance)\b",
    _I,
)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_DATE = (
    r"(\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[./\-]\d{1,2}[./\-]\d{4}"
    r"|\d{1,2}(?:st|nd|rd|th)?\s+[a-z]{3,9}\.?,?\s+\d{4}"
    r"|[a-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})(?!\d)"
)
# A bare "Date" counts only at the start of a line, so "Delivery date" is not an issue date.
_ISSUED = re.compile(
    rf"(?:^date|\b{_DOC}\s+date|\bissue\s+date|\bdate\s+of\s+issue|\bissued(?:\s+on)?){_SEP}{_DATE}", _I
)
_DUE = re.compile(rf"\b(?:due\s+date|payment\s+due|due\s+by|due\s+on|due){_SEP}{_DATE}", _I)
_VALID_UNTIL = re.compile(rf"\b(?:valid\s+until|expires(?:\s+on)?){_SEP}{_DATE}", _I)
_AMOUNT = rf"([€$£¥]|{_CODE})?\s*(-?\d[\d.,']{{0,19}})(?:\s*([€$£¥]|{_CODE}))?"
_TOTAL_DUE = re.compile(
    rf"\b(?i:grand\s+total|total\s+due|total\s+amount|amount\s+due|balance\s+due){_SEP}{_AMOUNT}"
)
_TOTAL = re.compile(rf"(?i:(?<!sub )(?<!sub-)\btotal){_SEP}{_AMOUNT}")
# Any of these words on a line with a digit may announce the real total under an unknown label.
_TOTAL_LIKE = re.compile(r"(?<!sub )(?<!sub-)\b(?:total|payable|pay|paid|gross|balance|amount\s+due)\b", _I)
_MONEY = re.compile(r"(?<![\d.,'/\-])\d[\d.,']{0,16}[.,]\d{2}(?![\d.,/\-])")
_SUBTOTAL = re.compile(rf"(?i:\bsub[\s\-]?total){_SEP}{_AMOUNT}")
# The rate may stand before or after the colon ("VAT (20%): 40.00", "VAT: 20% 40.00"), and a number
# followed by "%" is never the tax amount.
_RATE = rf"(?:{_SEP}\(?\s*\d{{1,2}}(?:[.,]\d{{1,2}})?\s?%\s*\)?)?"
_TAX = re.compile(rf"(?i:^(?:sales\s+tax|tax|vat|gst)){_RATE}{_SEP}{_AMOUNT}(?![\d.,']*\s?%)")
# A line item: any line above the subtotal that ends in an amount.
_ITEM = re.compile(rf"(?<![\d.,'/])(-?\d[\d.,']{{0,16}}[.,]\d{{2}})\s*(?:[€$£¥]|{_CODE})?$")
# "1,24": what is left of "1,240" when OCR loses a digit.
_SHORT_COMMA = re.compile(r"-?\d{1,3},\d{2}")
_CURRENCY = re.compile(r"\b(?i:currency)\s*:?\s*([A-Z]{3})\b")
_VENDOR = re.compile(r"^(?:from|vendor|seller|supplier|billed\s+by)\s*:\s*(.+)$", _I)
_VENDOR_END = re.compile(r"\s+(?:bill(?:ed)?\s+to|ship\s+to|to|customer)\s*:.*$", _I)
_SYMBOLS = {"€": ("EUR", False), "£": ("GBP", False), "$": ("USD", True), "¥": ("JPY", True)}


@dataclass(frozen=True)
class _Line:
    page: int
    text: str
    spans: tuple[tuple[int, int, float], ...]  # (start, end, confidence) of each word
    truncated: bool = False  # words past MAX_LINE_CHARS were dropped

    def confidence(self, start: int, end: int) -> float:
        hits = [c for s, e, c in self.spans if s < end and e > start]
        # What was cut off may have changed the meaning of anything on the line.
        return min(min(hits, default=0.0), AMBIGUOUS if self.truncated else 1.0)

    def is_whole(self, match: re.Match[str]) -> bool:
        """Whether the match is all there is on the line. Text before the label may change its
        meaning ("Net total"); text after the value may be the rest of it ("INV-2026-1 107")."""
        return not self.text[: match.start()].strip() and not self.text[match.end() :].strip()


@dataclass(frozen=True)
class _Found:
    value: str
    confidence: float
    page: int
    cut: bool = False  # from a truncated line

    def capped(self, cap: float = AMBIGUOUS) -> _Found:
        return _Found(self.value, min(self.confidence, cap), self.page, self.cut)


@dataclass(frozen=True)
class ParsedDocument:
    doc_type: DocType
    doc_type_certain: bool
    fields: tuple[ExtractedField, ...]  # one per FIELD_NAMES, in that order


def _line(page: int, words: Iterable[OcrWord]) -> _Line:
    text, spans, truncated = "", [], False
    for word in words:
        start = len(text) + (1 if text else 0)
        if start + len(word.text) > MAX_LINE_CHARS:
            truncated = True
            break
        # A tab marks a wide gap. Every pattern treats it as a space, but it shows in a vendor name.
        text += ("\t" if word.after_gap else " ") * bool(text) + word.text
        spans.append((start, len(text), word.confidence))
    return _Line(page, text, tuple(spans), truncated)


def _date(raw: str, european: bool = False) -> tuple[str, bool]:
    """(ISO date, ambiguous). A date that does not exist keeps its raw text and fails validation.

    `european` says the document shows a European signal, which settles a dotted date."""
    text = raw.strip().lower()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text, False
    ambiguous = False
    if m := re.fullmatch(r"(\d{1,2})([./\-])(\d{1,2})[./\-](\d{4})", text):
        first, second, year = int(m[1]), int(m[3]), int(m[4])
        if first > 12 or first == second:
            day, month = first, second
        elif m[2] == ".":
            day, month, ambiguous = first, second, second <= 12 and not european
        elif second > 12:
            day, month = second, first
        else:
            day, month, ambiguous = first, second, True
    else:
        name = re.search(r"[a-z]{3,9}", re.sub(r"(\d)(?:st|nd|rd|th)", r"\1", text))
        numbers = [int(n) for n in re.findall(r"\d+", text)]
        if name is None or name[0][:3] not in _MONTHS or len(numbers) != 2:
            return raw, False
        (day, year), month = numbers, _MONTHS.index(name[0][:3]) + 1
    try:
        return date(year, month, day).isoformat(), ambiguous
    except ValueError:
        return raw, False


_PLAIN = re.compile(r"-?\d+(?:[.,]\d{2})?")
_GROUPED = re.compile(r"-?\d{1,3}(?:([.,'])\d{3})(?:\1\d{3})*(?:([.,])\d{2})?")


def _amount(raw: str) -> tuple[str, bool]:
    """(plain decimal, ambiguous). Clear: 1240, 1240.00, 1,240.00, 1.240,00 and 1,234,567. Any other
    shape is ambiguous: "1,240" may be either, and "1.240.00" has a misread separator."""
    grouped = _GROUPED.fullmatch(raw)
    clear = bool(
        _PLAIN.fullmatch(raw)
        or (grouped and grouped[2] and grouped[1] != grouped[2])
        or (grouped and not grouped[2] and len(re.findall(r"[.,']", raw)) > 1)
    )
    # The last separator is the decimal point unless exactly three digits follow it.
    head, sep, tail = re.fullmatch(r"(.*?)(?:([.,'])(\d*))?", raw).groups()
    if sep and len(tail) == 3 or sep == "'":
        head, tail = head + tail, ""
    digits = re.sub(r"[.,']", "", head)
    try:
        return str(Decimal(f"{digits}.{tail}" if tail else digits)), not clear
    except InvalidOperation:
        return raw, True


def _pick(found: list[_Found], *, last: bool = False) -> _Found | None:
    """One candidate; its confidence is capped when the document gives different values."""
    if not found:
        return None
    choice = found[-1] if last else found[0]
    return choice.capped() if len({f.value for f in found}) > 1 else choice


def _matches(
    lines: list[_Line], pattern: re.Pattern[str], parse: Callable[[str], tuple[str, bool]]
) -> list[_Found]:
    """Every match of `pattern`, whose last group is the value."""
    out = []
    for line in lines:
        for m in pattern.finditer(line.text):
            value, ambiguous = parse(m[m.re.groups])
            found = _Found(value, line.confidence(*m.span(m.re.groups)), line.page, line.truncated)
            out.append(found.capped() if ambiguous or not line.is_whole(m) else found)
    return out


def _kind(word: str) -> DocType:
    return DocType.INVOICE if word.lower() == "invoice" else DocType.QUOTE


def _number(lines: list[_Line], doc_type: DocType) -> _Found | None:
    found = []
    for line in lines:
        for m in _NUMBER.finditer(line.text):
            if not any(c.isdigit() for c in m[2]):
                continue
            f = _Found(m[2].upper(), line.confidence(*m.span(2)), line.page)
            fits = m[1].lower() == "document" or _kind(m[1]) is doc_type
            found.append(f if fits and line.is_whole(m) else f.capped())
    return _pick(found)


def _due(lines: list[_Line], doc_type: DocType, parse: Callable[[str], tuple[str, bool]]) -> _Found | None:
    due, until = _matches(lines, _DUE, parse), _matches(lines, _VALID_UNTIL, parse)
    # On an invoice, "valid until" is usually a discount; on a quote, "due" is not its validity.
    if doc_type is DocType.QUOTE:
        return _pick(until + [f.capped() for f in due])
    return _pick(due + [f.capped() for f in until])


def _totals(lines: list[_Line]) -> tuple[_Found | None, list[_Found]]:
    """The total, and the currency written next to each total."""
    totals: dict[bool, list[_Found]] = {True: [], False: []}
    currencies: list[_Found] = []
    short_commas: set[str] = set()  # values printed like "1,24"
    unread = False
    for line in lines:
        specific = list(_TOTAL_DUE.finditer(line.text))
        matches = specific or list(_TOTAL.finditer(line.text))
        if not matches and _TOTAL_LIKE.search(line.text) and any(c.isdigit() for c in line.text):
            unread = True
        for m in matches:
            value, ambiguous = _amount(m[2])
            if _SHORT_COMMA.fullmatch(m[2]):
                short_commas.add(value)
            found = _Found(value, line.confidence(*m.span(2)), line.page)
            whole = line.is_whole(m)
            totals[bool(specific)].append(found.capped() if ambiguous or not whole else found)
            for group in (1, 3):
                code = m[group]
                if code is None:
                    continue
                currency, unclear = _SYMBOLS.get(code, (code, False))
                seen = _Found(currency, line.confidence(*m.span(group)), line.page, line.truncated)
                currencies.append(seen.capped() if unclear or not whole else seen)
    total = _pick(totals[True] or totals[False], last=True)
    if total is None:
        return None, currencies
    differ = len({f.value for f in totals[True] + totals[False]}) > 1
    lost_digit = (
        total.value in short_commas
        and not _only_day_first(lines, currencies)
        and not _adds_up(lines, total.value)
    )
    if differ or unread or lost_digit or _larger_amount(lines, total.value) or _mismatch(lines, total.value):
        total = total.capped()
    return total, currencies


def _printed_currencies(lines: list[_Line], beside_total: list[_Found]) -> set[str]:
    labelled = _matches(lines, _CURRENCY, lambda raw: (raw, False))
    return {f.value for f in labelled + beside_total if f.value in CURRENCIES}


def _only_day_first(lines: list[_Line], beside_total: list[_Found]) -> bool:
    """Whether the document names a currency, and every one it names writes a decimal comma."""
    codes = _printed_currencies(lines, beside_total)
    return bool(codes) and codes <= DAY_FIRST_CURRENCIES


def _amounts(lines: list[_Line], pattern: re.Pattern[str]) -> list[Decimal]:
    """The amount of every match of `pattern`, whose second group is the number."""
    out = []
    for line in lines:
        for m in pattern.finditer(line.text):
            try:
                out.append(Decimal(_amount(m[2])[0]))
            except InvalidOperation:
                continue
    return out


def _adds_up(lines: list[_Line], total: str) -> bool:
    """Whether a printed subtotal plus a printed tax gives the total. A zero tax proves nothing:
    the subtotal alone may have lost the same digit."""
    taxes = [t for t in _amounts(lines, _TAX) if t > 0]
    return any(str(s + t) == total for s in _amounts(lines, _SUBTOTAL) for t in taxes)


def _items(lines: list[_Line]) -> list[Decimal]:
    """The amounts of the lines above the first subtotal, other than tax and total lines."""
    items: list[Decimal] = []
    for line in lines:
        if _SUBTOTAL.search(line.text):
            return items
        if _TAX.search(line.text) or _TOTAL_LIKE.search(line.text):
            continue
        # Only a well-formed amount: "11.09.26" is a date.
        if (m := _ITEM.search(line.text)) and (_PLAIN.fullmatch(m[1]) or _GROUPED.fullmatch(m[1])):
            try:
                items.append(Decimal(_amount(m[1])[0]))
            except InvalidOperation:
                continue
    return []  # without a subtotal there is nothing to compare them with


def _mismatch(lines: list[_Line], total: str) -> bool:
    """Whether the printed arithmetic fails: items must give the subtotal, and subtotal plus every
    tax line must give the total. A check with a missing part is skipped."""
    subtotals = set(_amounts(lines, _SUBTOTAL))
    if not subtotals:
        return False
    if len(subtotals) > 1:
        return True
    subtotal = subtotals.pop()
    items, taxes = _items(lines), _amounts(lines, _TAX)
    if items and sum(items) != subtotal:
        return True
    try:
        return bool(taxes) and subtotal + sum(taxes) != Decimal(total)
    except InvalidOperation:
        return True


def _comma_decimal(lines: list[_Line]) -> bool:
    """Whether any amount is written with a decimal comma, such as 1.240,00. One like 1,24 does not
    count: it may be 1,240 with a digit lost."""
    return any(
        m[0][-3] == "," and not _SHORT_COMMA.fullmatch(m[0])
        for line in lines
        for m in _MONEY.finditer(line.text)
    )


def _larger_amount(lines: list[_Line], total: str) -> bool:
    """Whether the document shows an amount above the total: then the total may be a net amount."""
    try:
        limit = Decimal(total)
        return any(Decimal(_amount(m[0])[0]) > limit for line in lines for m in _MONEY.finditer(line.text))
    except InvalidOperation:
        return True


def _currency(lines: list[_Line], beside_total: list[_Found]) -> _Found | None:
    """A printed code wins over a symbol; two different codes are ambiguous."""
    labelled = [f for f in _matches(lines, _CURRENCY, lambda raw: (raw, False)) if f.value in CURRENCIES]
    codes = labelled or beside_total
    if not codes:
        return None
    choice = max(codes, key=lambda f: f.confidence)
    # A code on a cut line is capped, but it still contradicts a different one.
    clear = {f.value for f in labelled + beside_total if f.confidence > AMBIGUOUS or f.cut}
    return choice.capped() if len(clear) > 1 else choice


def _vendor(lines: list[_Line]) -> _Found | None:
    found = []
    for line in lines:
        if m := _VENDOR.match(line.text):
            value = _VENDOR_END.sub("", m[1]).strip()[:MAX_VALUE_CHARS]
            if not value:
                continue
            start = m.start(1)
            f = _Found(" ".join(value.split()), line.confidence(start, start + len(value)), line.page)
            # More than a name on the line: a second column, another label, a date or a number.
            doubtful = value != m[1].strip() or re.search(r"[\d:\t]", value) or _MENTION.search(value)
            found.append(f.capped() if doubtful else f)
    if found:
        return _pick(found)
    for line in lines:  # no label: the letterhead is usually the first line, but this is a guess
        if line.text and not _MENTION.search(line.text) and not any(c.isdigit() for c in line.text):
            value = " ".join(line.text[:MAX_VALUE_CHARS].split())
            return _Found(value, line.confidence(0, len(line.text)), line.page).capped()
    return None


def _doc_type(lines: list[_Line]) -> tuple[DocType, bool]:
    """(type, certain). Certain only with one kind of title line. A credit note, receipt and so on
    often quotes an invoice number, so a line that starts with another kind makes it unknown."""
    if any(_OTHER_KIND.match(line.text) for line in lines):
        return DocType.UNKNOWN, False
    found = [(_kind(m[1]), line.truncated) for line in lines if (m := _TITLE.fullmatch(line.text))]
    if found:
        titles = [kind for kind, _ in found]
        return titles[0], len(set(titles)) == 1 and not any(cut for _, cut in found)
    for line in lines:
        if m := _MENTION.search(line.text):
            return _kind(m[1]), False
    return DocType.UNKNOWN, False


def parse_document(pages: Iterable[OcrPage]) -> ParsedDocument:
    pages = list(pages)
    lines = [_line(page.number, words) for page in pages for words in page.lines[:MAX_LINES_PER_PAGE]]
    doc_type, certain = _doc_type(lines)
    total, beside_total = _totals(lines)
    # A second, different total may be in the text that was not read.
    unread_text = any(line.truncated for line in lines) or any(
        len(page.lines) > MAX_LINES_PER_PAGE for page in pages
    )
    if total and unread_text:
        total = total.capped()
    european = _comma_decimal(lines) or bool(_printed_currencies(lines, beside_total) & DAY_FIRST_CURRENCIES)

    def parse_date(raw: str) -> tuple[str, bool]:
        return _date(raw, european)

    found = {
        "vendor": _vendor(lines),
        "document_number": _number(lines, doc_type),
        "issue_date": _pick(_matches(lines, _ISSUED, parse_date)),
        "due_date": _due(lines, doc_type, parse_date),
        "total": total,
        "currency": _currency(lines, beside_total),
    }
    return ParsedDocument(doc_type, certain, tuple(_field(name, found[name]) for name in FIELD_NAMES))


def _field(name: str, found: _Found | None) -> ExtractedField:
    if found is None:
        return ExtractedField(name, None, 0.0)
    return ExtractedField(name, found.value, round(found.confidence, 4), found.page)


def empty_document() -> ParsedDocument:
    """For a document that could not be read: every field is there, none has a value."""
    return ParsedDocument(DocType.UNKNOWN, False, tuple(_field(name, None) for name in FIELD_NAMES))

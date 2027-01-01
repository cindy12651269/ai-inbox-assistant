"""CSV contact import (task 2.8, ADR 0036): which files are read, what a row means, and what an
import would do to the contacts that exist. Pure.

Three steps. `read_table` turns the bytes into cells, `read_rows` turns the cells into values
without looking at any contact, and `plan` compares them with the stored contacts. The preview and
the import run the same three, and `digest` tells whether they came to the same result.

No message and no reason code quotes the file.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from typing import Any

from app.domain.consent import Channel, zone, zone_names
from app.domain.form import EMAIL_PATTERN, MAX_EMAIL

MAX_FILE_BYTES = 500_000
MAX_ROWS = 2_000
MAX_COLUMNS = 50
MAX_CELL_CHARS = 1_000
MAX_NAME = 200
PREVIEW_ROWS = 10
# The version of the sentence a person agrees to before an import. Its words are in ADR 0036.
CONSENT_STATEMENT = "import-v1"

CONSENT_FIELDS = {f"consent_{c.value}": c for c in Channel}
FIELDS = ("email", "name", "phone", "last_interaction", "timezone", "opt_out", *CONSENT_FIELDS)
# Consent for these was given for one number.
PHONE_CHANNELS = frozenset({Channel.SMS, Channel.WHATSAPP, Channel.VOICE})
YES = frozenset({"yes", "y", "true", "1"})
NO = frozenset({"no", "n", "false", "0"})


class InvalidFile(ValueError):
    """The file cannot be read as a contact list. `reason` is a code; neither it nor the message
    quotes the file."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class InvalidMapping(ValueError):
    """The chosen columns or time zone cannot be used."""


# --- the file ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Table:
    header: tuple[str, ...]
    rows: tuple[tuple[int, tuple[str, ...]], ...]  # (row number as a spreadsheet shows it, cells)
    empty_rows: int


def _records(text: str, delimiter: str):
    return csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)


def _delimiter(text: str) -> str:
    """The one that splits the header into the most columns; the comma if none does better."""

    def columns(delimiter: str) -> int:
        try:
            return len(next(_records(text, delimiter), []))
        except csv.Error:  # quotes that only make sense with another delimiter
            return 0

    return max(",;\t", key=columns)  # the first of equals


def read_table(content: bytes) -> Table:
    """The file's cells, or InvalidFile."""
    if len(content) > MAX_FILE_BYTES:
        raise InvalidFile("too_large", f"the file is larger than {MAX_FILE_BYTES} bytes")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InvalidFile(
            "not_utf8", 'the file is not UTF-8 text; in Excel, save it as "CSV UTF-8"'
        ) from None
    if "\x00" in text:
        raise InvalidFile("nul_byte", "the file holds NUL bytes, so it is not a plain CSV file")

    records = _records(text, _delimiter(text))
    rows: list[tuple[int, tuple[str, ...]]] = []
    empty = 0
    try:
        header = _header(next(records, []))
        for number, cells in enumerate(records, 2):
            if not any(cell.strip() for cell in cells):
                empty += 1
                continue
            if len(rows) == MAX_ROWS:
                raise InvalidFile("too_many_rows", f"the file has more than {MAX_ROWS} rows")
            rows.append((number, tuple(cells)))
    except csv.Error:
        raise InvalidFile(
            "bad_quotes",
            "the file is not valid CSV: a quote is not closed, text follows a closing quote, or a cell"
            " is far too long",
        ) from None
    if not rows:
        raise InvalidFile("no_rows", "the file has no rows below the header")
    return Table(header, tuple(rows), empty)


def _header(cells: Sequence[str]) -> tuple[str, ...]:
    header = tuple(_one_line(cell) for cell in cells)
    if not any(header):
        raise InvalidFile("no_header", "the first row must hold the column names")
    if len(header) > MAX_COLUMNS:
        raise InvalidFile("too_many_columns", f"the file has more than {MAX_COLUMNS} columns")
    if any(len(cell) > MAX_CELL_CHARS for cell in header):
        raise InvalidFile("header_too_long", f"a column name is longer than {MAX_CELL_CHARS} characters")
    if any(re.fullmatch(EMAIL_PATTERN, cell) for cell in header):
        raise InvalidFile("no_header", "the first row holds an email address, not the column names")
    return header


def _one_line(cell: str) -> str:
    return " ".join("".join(" " if _is_control(c) else c for c in cell).split())


def _is_control(c: str) -> bool:
    return unicodedata.category(c) in ("Cc", "Zl", "Zp")


# --- the mapping ------------------------------------------------------------------------------

_NAMES = {
    "email": "email|e mail|email address|e mail address",
    "name": "name|full name|contact name",
    "phone": "phone|phone number|mobile|mobile number|mobile phone|telephone|cell phone",
    "last_interaction": "last interaction|last interaction date|last contact|last contact date",
    "timezone": "timezone|time zone",
    "opt_out": "opt out|opted out|unsubscribed|do not contact",
    **{
        name: f"{c.value} consent|consent {c.value}|{c.value} opt in|consent to {c.value}"
        for name, c in CONSENT_FIELDS.items()
    },
}
_FIELD_OF = {alias: name for name, aliases in _NAMES.items() for alias in aliases.split("|")}


def suggest_mapping(header: Sequence[str]) -> dict[str, int]:
    """Field -> column, by exact name. Two columns that could be the same field: neither is taken."""
    fields = [_FIELD_OF.get(" ".join(re.findall(r"[^\W_]+", cell.casefold()))) for cell in header]
    found = Counter(fields)
    return {name: i for i, name in enumerate(fields) if name is not None and found[name] == 1}


def check_mapping(pairs: Sequence[tuple[str, int]], columns: int) -> dict[str, int]:
    """The mapping, if every field and every column is named once and the email is there."""
    mapping = dict(pairs)
    if len(mapping) != len(pairs) or len(set(mapping.values())) != len(pairs):
        raise InvalidMapping("a field takes one column, and a column goes to one field")
    if not mapping.keys() <= set(FIELDS):
        raise InvalidMapping("unknown field")
    if any(not 0 <= column < columns for column in mapping.values()):
        raise InvalidMapping("the file has no such column")
    if "email" not in mapping:
        raise InvalidMapping("choose the email column")
    return mapping


def check_zone(name: str) -> str:
    if name not in zone_names():
        raise InvalidMapping("choose a time zone from the list")
    return name


# --- the rows ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class RowError:
    row: int
    column: int | None  # None: the whole row
    reason: str
    asks_to_stop: bool = False  # the row holds a "no" or an opt-out, which is not imported either
    suggestion: str | None = None  # an exact time zone name, never other text of the file


@dataclass(frozen=True)
class Row:
    number: int
    email: str
    name: str | None = None
    phone: str | None = None
    last_interaction_on: date | None = None
    timezone: str | None = None
    consents: Mapping[Channel, bool] = field(default_factory=dict)  # what the row says, no more
    opt_out: bool = False

    @property
    def asks_to_stop(self) -> bool:
        return self.opt_out or False in self.consents.values()


class _BadCell(ValueError):
    def __init__(self, reason: str, suggestion: str | None = None) -> None:
        super().__init__(reason)
        self.reason, self.suggestion = reason, suggestion


def _email(cell: str) -> str:
    address = cell.strip().lower()  # as the send layer looks a contact up
    if len(address) > MAX_EMAIL or not re.fullmatch(EMAIL_PATTERN, address) or _hidden(address):
        raise _BadCell("bad_email")
    return address


def _hidden(value: str) -> bool:
    return any(unicodedata.category(c) == "Cf" for c in value)


def _name(cell: str) -> str:
    if len(cell) > MAX_NAME:
        raise _BadCell("name_too_long")
    return cell


def _phone(cell: str) -> str:
    # "+44 (0)20 ...": the zero is not dialled after a country code, so removing brackets is wrong.
    number = re.sub(r"[\s.\-()]", "", cell)
    if re.search(r"\(\s*0\s*\)", cell) or not re.fullmatch(r"\+[1-9][0-9]{7,14}", number):
        raise _BadCell("bad_phone")
    return number


_DATE = re.compile(r"([0-9]{4})([-/])([0-9]{1,2})\2([0-9]{1,2})")


def _date(cell: str) -> date:
    """Year first only: 03/04/2026 is two dates, and taking 25/04/2026 would import half a file."""
    try:
        if match := _DATE.fullmatch(cell):
            found = date(int(match[1]), int(match[3]), int(match[4]))
        elif re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ]", cell):
            found = datetime.fromisoformat(cell).date()
        else:
            raise _BadCell("bad_date")
    except _BadCell:
        raise
    except ValueError:
        raise _BadCell("bad_date") from None
    if found.year < 1900:
        raise _BadCell("bad_date")
    return found


def _timezone(cell: str) -> str:
    if cell in zone_names():
        return cell
    same = [name for name in zone_names() if name.casefold() == cell.casefold()]
    raise _BadCell("bad_timezone", same[0] if same else None)


def _said(cell: str) -> bool | None:
    word = cell.strip().casefold()
    return True if word in YES else False if word in NO else None


def _yes_or_no(cell: str) -> bool:
    said = _said(cell)
    if said is None:
        raise _BadCell("bad_yes_no")
    return said


_READERS = {
    "email": _email,
    "name": _name,
    "phone": _phone,
    "last_interaction": _date,
    "timezone": _timezone,
    "opt_out": _yes_or_no,
    **dict.fromkeys(CONSENT_FIELDS, _yes_or_no),
}


def _read_cell(name: str, cell: str) -> Any:
    """The value, or None for an empty cell."""
    cell = cell.strip()
    if any(_is_control(c) for c in cell):
        raise _BadCell("control_character")
    if not cell:
        if name == "email":
            raise _BadCell("no_email")
        return None
    return _READERS[name](cell)


def _stop_words(cells: Sequence[str], mapping: Mapping[str, int], width: int) -> bool:
    """Whether a "no" or an opt-out stands in the row. In a row with too many or too few cells it is
    looked for counting from either end, because a stop request should rather be shown twice."""
    shift = len(cells) - width
    for name, column in mapping.items():
        if name != "opt_out" and name not in CONSENT_FIELDS:
            continue
        for at in {column, column + shift}:
            if 0 <= at < len(cells) and _said(cells[at]) is (name == "opt_out"):
                return True
    return False


@dataclass(frozen=True)
class Reading:
    """What the file says, before any contact is looked at."""

    rows: tuple[Row, ...]  # those without an error so far
    errors: tuple[RowError, ...]
    mapping: Mapping[str, int]
    default_timezone: str
    file_sha256: str


def read_rows(content: bytes, table: Table, mapping: Mapping[str, int], default_timezone: str) -> Reading:
    width = len(table.header)
    good: list[Row] = []
    errors: list[RowError] = []
    emails: dict[str, list[tuple[int, bool]]] = {}  # address -> (row, asks to stop)
    for number, cells in table.rows:
        stop = _stop_words(cells, mapping, width)
        found: list[RowError] = []
        values: dict[str, Any] = {}
        if len(cells) != width:
            # Which cell belongs to which column is not known. Not even when the extra ones are empty:
            # an unquoted comma in a name can push an opt-out's "yes" under a consent.
            errors.append(RowError(number, None, "cell_count", stop))
            continue
        for column, cell in enumerate(cells):
            if len(cell) > MAX_CELL_CHARS:
                found.append(RowError(number, column, "cell_too_long", stop))
        for name, column in mapping.items():
            if len(cells[column]) > MAX_CELL_CHARS:
                continue
            try:
                values[name] = _read_cell(name, cells[column])
            except _BadCell as bad:
                found.append(RowError(number, column, bad.reason, stop, bad.suggestion))
        if "email" in values:
            emails.setdefault(values["email"], []).append((number, stop))
        errors += found
        if not found:
            good.append(_row(number, values))

    # Their consents may differ, and nothing says which row is right.
    repeated = {address: rows for address, rows in emails.items() if len(rows) > 1}
    errors += [
        RowError(number, mapping["email"], "repeated_email", stop)
        for rows in repeated.values()
        for number, stop in rows
    ]
    return Reading(
        rows=tuple(row for row in good if row.email not in repeated),
        errors=tuple(errors),
        mapping=dict(mapping),
        default_timezone=default_timezone,
        file_sha256=hashlib.sha256(content).hexdigest(),
    )


def _row(number: int, values: Mapping[str, Any]) -> Row:
    said = {c: values[name] for name, c in CONSENT_FIELDS.items() if values.get(name) is not None}
    return Row(
        number=number,
        email=values["email"],
        name=values.get("name"),
        phone=values.get("phone"),
        last_interaction_on=values.get("last_interaction"),
        timezone=values.get("timezone"),
        consents=said,
        opt_out=values.get("opt_out") is True,
    )


# --- what an import would do ------------------------------------------------------------------


@dataclass(frozen=True)
class Details:
    """A contact's values, as they are stored or would be."""

    name: str | None
    phone: str | None
    last_interaction_on: date | None
    timezone: str
    consents: frozenset[str]  # Channel values
    opted_out: bool
    revoked: frozenset[str] = frozenset()  # never one that is in `consents`


@dataclass(frozen=True)
class Change:
    row: int
    email: str
    before: Details | None  # None: a new contact
    after: Details
    yes_ignored: bool  # the row says yes, and the contact is or becomes opted out
    yes_revoked: bool  # the row says yes for a channel that the contact took back before
    phone_dropped: bool  # consent went with the old number, and the row says nothing about it

    @property
    def outcome(self) -> str:
        if self.before is None:
            return "new"
        return "unchanged" if self.before == self.after else "updated"

    @property
    def gained(self) -> list[str]:
        return sorted(self.after.consents - (self.before.consents if self.before else frozenset()))

    @property
    def lost(self) -> list[str]:
        return sorted((self.before.consents if self.before else frozenset()) - self.after.consents)

    @property
    def newly_opted_out(self) -> bool:
        return self.after.opted_out and not (self.before and self.before.opted_out)

    @property
    def fields(self) -> list[str]:
        """The names of the values that change."""
        before = asdict(self.before) if self.before else {}
        return [name for name, value in asdict(self.after).items() if before.get(name) != value]


@dataclass(frozen=True)
class Plan:
    changes: tuple[Change, ...]  # one per valid row, unchanged contacts included
    errors: tuple[RowError, ...]  # by row, then column

    @property
    def to_write(self) -> list[Change]:
        return [c for c in self.changes if c.outcome != "unchanged"]

    def counts(self) -> dict[str, int]:
        """Contacts, except for the two that count rows with errors."""
        outcomes = Counter(c.outcome for c in self.changes)
        return {
            "new": outcomes["new"],
            "updated": outcomes["updated"],
            "unchanged": outcomes["unchanged"],
            "invalid": len({e.row for e in self.errors}),
            "invalid_asking_to_stop": len({e.row for e in self.errors if e.asks_to_stop}),
            "gain_consent": sum(bool(c.gained) for c in self.changes),
            "gain_consent_existing": sum(bool(c.gained and c.before) for c in self.changes),
            "lose_consent": sum(bool(c.lost) for c in self.changes),
            "lose_consent_new_phone": sum(c.phone_dropped for c in self.changes),
            "newly_opted_out": sum(c.newly_opted_out for c in self.changes),
            "kept_opted_out": sum(bool(c.before and c.before.opted_out) for c in self.changes),
            "yes_ignored": sum(c.yes_ignored for c in self.changes),
            "yes_revoked": sum(c.yes_revoked for c in self.changes),
        }


def plan(reading: Reading, stored: Mapping[str, Details], now: datetime) -> Plan:
    """What the rows do to the stored contacts (by address). `now` must be timezone-aware."""
    changes: list[Change] = []
    errors = list(reading.errors)
    for row in reading.rows:
        change = _change(row, stored.get(row.email), reading.default_timezone)
        found = _late_errors(row, change, reading.mapping, now)
        errors += found
        if not found:
            changes.append(change)
    errors.sort(key=lambda e: (e.row, -1 if e.column is None else e.column, e.reason))
    return Plan(tuple(changes), tuple(errors))


def _change(row: Row, before: Details | None, default_timezone: str) -> Change:
    base = before or Details(None, None, None, default_timezone, frozenset(), False)
    held, revoked = set(base.consents), set(base.revoked)
    dropped: set[str] = set()
    if base.phone is not None and row.phone is not None and row.phone != base.phone:
        dropped = held & PHONE_CHANNELS  # not revoked: nobody said no
        held -= PHONE_CHANNELS
    opted_out = base.opted_out or row.opt_out  # an import never clears it
    for channel, said_yes in row.consents.items():
        if not said_yes:
            held.discard(channel.value)
            revoked.add(channel.value)
        elif not opted_out and channel.value not in revoked:  # a file never lifts a revocation
            held.add(channel.value)
    dates = [d for d in (base.last_interaction_on, row.last_interaction_on) if d is not None]
    after = replace(
        base,
        name=row.name or base.name,
        phone=row.phone or base.phone,
        last_interaction_on=max(dates, default=None),
        timezone=row.timezone or base.timezone,
        consents=frozenset(held),
        opted_out=opted_out,
        revoked=frozenset(revoked),
    )
    return Change(
        row=row.number,
        email=row.email,
        before=before,
        after=after,
        yes_ignored=opted_out and True in row.consents.values(),
        yes_revoked=not opted_out and any(yes and c.value in revoked for c, yes in row.consents.items()),
        phone_dropped=any(c not in held and row.consents.get(Channel(c)) is None for c in dropped),
    )


def _late_errors(row: Row, change: Change, mapping: Mapping[str, int], now: datetime) -> list[RowError]:
    """The two that depend on the stored contact."""
    found = []
    tz = zone(change.after.timezone)
    today = (now.astimezone(tz) if tz else now).date()
    if row.last_interaction_on is not None and row.last_interaction_on > today:
        found.append(RowError(row.number, mapping["last_interaction"], "future_date", row.asks_to_stop))
    if change.after.phone is None and not change.after.opted_out:
        found += [
            RowError(row.number, mapping[f"consent_{c.value}"], "consent_without_phone", row.asks_to_stop)
            for c, said_yes in row.consents.items()
            if said_yes and c in PHONE_CHANNELS and c.value not in change.after.revoked
        ]
    return found


def digest(reading: Reading, plan: Plan) -> str:
    """Over the file, the choices and the result for each row, so an import that would do anything
    but what was previewed is refused. Derived from personal data: never logged or audited."""

    def details(d: Details | None) -> list | None:
        if d is None:
            return None
        date_ = d.last_interaction_on and d.last_interaction_on.isoformat()
        return [d.name, d.phone, date_, d.timezone, sorted(d.consents), d.opted_out, sorted(d.revoked)]

    result = [
        reading.file_sha256,
        sorted(reading.mapping.items()),
        reading.default_timezone,
        [[c.row, c.email, details(c.before), details(c.after)] for c in plan.changes],
        [[e.row, e.column, e.reason] for e in plan.errors],
    ]
    return hashlib.sha256(json.dumps(result).encode()).hexdigest()

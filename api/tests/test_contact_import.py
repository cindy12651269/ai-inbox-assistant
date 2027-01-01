"""The rules of the CSV contact import (task 2.8, ADR 0036). Synthetic data only."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain import contact_import as rules
from app.domain.consent import Channel, zone_names
from app.domain.contact_import import Details, InvalidFile, InvalidMapping

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
SAMPLE = Path(__file__).resolve().parents[2] / "testdata" / "contacts.csv"
STORED = Details("Ana", "+14155550101", date(2026, 11, 3), "Europe/Paris", frozenset({"email", "sms"}), False)


def read(text: str | bytes, zone: str = "Asia/Taipei", mapping=None) -> rules.Reading:
    content = text if isinstance(text, bytes) else text.encode()
    table = rules.read_table(content)
    return rules.read_rows(content, table, mapping or rules.suggest_mapping(table.header), zone)


def plan(text, stored: Details | None = None, email="ana@example.com", **kwargs) -> rules.Plan:
    return rules.plan(read(text, **kwargs), {email: stored} if stored else {}, NOW)


def one(header: str, cells: str, stored: Details | None = None) -> rules.Change:
    result = plan(f"email,{header}\nana@example.com,{cells}\n", stored)
    assert result.errors == ()
    [change] = result.changes
    return change


def reasons(header: str, cells: str, stored: Details | None = None) -> list[str]:
    result = plan(f"email,{header}\nana@example.com,{cells}\n", stored)
    assert not result.changes or not result.errors
    return [e.reason for e in result.errors]


def refused(content: bytes) -> str:
    with pytest.raises(InvalidFile) as error:
        rules.read_table(content)
    return error.value.reason


# --- the file


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
@pytest.mark.parametrize("bom", ["", "\ufeff"])
@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_delimiters_byte_order_mark_and_line_ends(delimiter, bom, newline):
    lines = [delimiter.join(cells) for cells in (("Email", "Name"), ("ana@example.com", '"Li, ""A""; B"'))]
    table = rules.read_table((bom + newline.join(lines) + newline).encode())
    assert table.header == ("Email", "Name")
    assert table.rows == ((2, ("ana@example.com", 'Li, "A"; B')),)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("email,name\na@example.com,王小明".encode("big5"), "not_utf8"),
        ("email\na@example.com".encode("utf-16"), "not_utf8"),
        ("email\na@example.com".encode("utf-16-le"), "nul_byte"),
        (b"email\na@example.com\x00", "nul_byte"),
        (b"", "no_header"),
        (b"\nemail\na@example.com", "no_header"),
        (b"a@example.com,Ana\nb@example.com,Ben", "no_header"),
        (b"email,name\n", "no_rows"),
        (b"email,name\n,\n  , \n", "no_rows"),
        (b'email,name\na@example.com,"Ana\nb@example.com,Ben', "bad_quotes"),
        (b'email,name\na@example.com,"' + b"x" * 200_000, "bad_quotes"),
        (b'email,name\na@example.com,"Ana" B', "bad_quotes"),
        (b"," * rules.MAX_COLUMNS + b"\nx", "too_many_columns"),
        (b"email," + b"x" * 1001 + b"\na@example.com,", "header_too_long"),
        (b"email\n" + b"a@example.com\n" * (rules.MAX_ROWS + 1), "too_many_rows"),
        (b"x" * (rules.MAX_FILE_BYTES + 1), "too_large"),
    ],
)
def test_files_that_are_refused(content, reason):
    if reason == "too_many_columns":
        content = b"a" + content
    assert refused(content) == reason


def test_the_limits_themselves_are_allowed():
    header = ",".join(f"c{i}" for i in range(rules.MAX_COLUMNS))
    assert len(rules.read_table(f"{header}\nx{',' * 49}".encode()).header) == rules.MAX_COLUMNS
    rows = "".join(f"p{i}@example.com\n" for i in range(rules.MAX_ROWS))
    assert len(plan(f"email\n{rows}").changes) == rules.MAX_ROWS
    assert one("name", "x" * rules.MAX_NAME).after.name == "x" * rules.MAX_NAME


def test_row_numbers_are_those_of_a_spreadsheet():
    text = 'email,notes\na@example.com,"two\nlines"\n\n,\nnobody,\n'
    table = rules.read_table(text.encode())
    assert [number for number, _ in table.rows] == [2, 5] and table.empty_rows == 2
    [error] = plan(text).errors
    assert (error.row, error.column, error.reason) == (5, 0, "bad_email")


@pytest.mark.parametrize(
    ("cells", "expected"),
    [
        ("ana@example.com", ["cell_count"]),
        ("ana@example.com,A,B", ["cell_count"]),
        ("ana@example.com,A,,", ["cell_count"]),
    ],
)
def test_uneven_rows(cells, expected):
    assert [e.reason for e in plan(f"email,name\n{cells}\n").errors] == expected


# --- the mapping


def test_columns_are_mapped_by_exact_names_and_never_when_two_could_be_the_same():
    header = ("E-Mail", "Full_Name", "MOBILE", "Email consent", "consent (voice)", "Unsubscribed", "Notes")
    assert rules.suggest_mapping(header) == {
        **{"email": 0, "name": 1, "phone": 2, "consent_email": 3, "consent_voice": 4, "opt_out": 5}
    }
    assert rules.suggest_mapping(("email", "Email", "name")) == {"name": 2}
    assert rules.suggest_mapping(("phone", "mobile")) == {}
    # These mean the opposite of an opt-out, or nothing certain.
    assert rules.suggest_mapping(("subscribed", "status", "consent")) == {}


@pytest.mark.parametrize(
    "pairs",
    [
        [("email", 0), ("email", 1)],
        [("email", 0), ("name", 0)],
        [("name", 0)],
        [("email", 2)],
        [("email", 0), ("salary", 1)],
        [],
    ],
)
def test_mappings_that_are_refused(pairs):
    with pytest.raises(InvalidMapping):
        rules.check_mapping(pairs, 2)


# --- time zones


@pytest.mark.parametrize("name", ["asia/taipei", "ASIA/TAIPEI", "", "Mars", "localtime", "../etc", "UTC "])
def test_only_exact_time_zone_names_are_accepted(name):
    with pytest.raises(InvalidMapping):
        rules.check_zone(name)
    assert name not in zone_names()
    assert rules.check_zone("Asia/Taipei") == "Asia/Taipei"


def test_a_wrong_case_zone_in_a_row_is_an_error_that_suggests_only_the_real_name():
    [error] = plan("email,timezone\nana@example.com,asia/TAIPEI\n").errors
    assert (error.reason, error.suggestion) == ("bad_timezone", "Asia/Taipei")
    [error] = plan("email,timezone\nana@example.com,Ana's secret\n").errors
    assert (error.reason, error.suggestion) == ("bad_timezone", None)


def test_the_default_zone_is_for_new_contacts_only():
    assert one("timezone", "").after.timezone == "Asia/Taipei"
    assert one("timezone", "Africa/Nairobi").after.timezone == "Africa/Nairobi"
    assert one("timezone", "", STORED).after.timezone == "Europe/Paris"
    assert one("timezone", "Africa/Nairobi", STORED).after.timezone == "Africa/Nairobi"


# --- cells


@pytest.mark.parametrize(
    ("cell", "stored"),
    [
        ("+886 912-345-678", "+886912345678"),
        ("+1 (415) 555.0101", "+14155550101"),
        ("0912345678", None),
        ("8.86912E+11", None),
        ("+44 (0)20 5550 0101", None),
        ("+0123456789", None),
        ("+1234567", None),
        ("+1234567890123456", None),
        ("+٨٨٦٩١٢٣٤٥٦٧٨", None),
    ],
)
def test_phone_numbers(cell, stored):
    if stored:
        assert one("phone", cell).after.phone == stored
    else:
        assert reasons("phone", cell) == ["bad_phone"]


@pytest.mark.parametrize(
    ("cell", "stored"),
    [
        ("2026-04-03", date(2026, 4, 3)),
        ("2026/4/3", date(2026, 4, 3)),
        ("2026-04-03T23:30:00+08:00", date(2026, 4, 3)),
        ("2026-04-03 08:00", date(2026, 4, 3)),
        ("03/04/2026", None),
        ("25/04/2026", None),
        ("2026-02-30", None),
        ("2026-04/03", None),
        ("0026-04-03", None),
        ("46115", None),
    ],
)
def test_dates_are_year_first_only(cell, stored):
    if stored:
        assert one("last interaction", cell).after.last_interaction_on == stored
    else:
        assert reasons("last interaction", cell) == ["bad_date"]


def test_a_date_is_in_the_future_by_the_contacts_own_clock():
    # 10:00 UTC on 9 December: already the 10th in Kiritimati, still the 9th in Taipei.
    header = "last interaction,timezone"
    assert one(header, "2026-12-10,Pacific/Kiritimati").after.last_interaction_on == date(2026, 12, 10)
    assert reasons(header, "2026-12-10,") == ["future_date"]


def test_an_older_interaction_never_replaces_a_newer_one():
    assert one("last interaction", "2026-10-01", STORED).outcome == "unchanged"
    assert one("last interaction", "2026-12-01", STORED).after.last_interaction_on == date(2026, 12, 1)


def test_empty_cells_change_nothing():
    change = one("name,phone,last interaction,timezone,email consent,opt out", ",,,,,", STORED)
    assert change.outcome == "unchanged" and change.after == STORED and change.fields == []


@pytest.mark.parametrize("name", ["=1+1", "+Ana", "-Ana", "@Ana", "<b>Ana</b>"])
def test_formula_characters_are_kept_as_text(name):
    assert one("name", name).after.name == name


def test_bad_cells():
    assert reasons("name", '"two\nlines"') == ["control_character"]
    assert reasons("name", "x" * 201) == ["name_too_long"]
    assert reasons("notes", "x" * 1001) == ["cell_too_long"]
    assert [e.reason for e in plan("email,name\n,Ana\n").errors] == ["no_email"]
    for address in ("ana", "a@b", "a b@example.com", "a@example.com;b@example.com", "a\u200b@example.com"):
        assert [e.reason for e in plan(f"email,name\n{address},Ana\n").errors] == ["bad_email"], address
    assert plan("email\n  ANA@Example.com \n").changes[0].email == "ana@example.com"


def test_a_repeated_address_is_an_error_on_every_row_and_marks_a_no():
    text = "email,email consent\nana@example.com,yes\nANA@example.com,no\nben@example.com,yes\n"
    result = plan(text)
    assert [(e.row, e.reason, e.asks_to_stop) for e in result.errors] == [
        (2, "repeated_email", False),
        (3, "repeated_email", True),
    ]
    assert [c.email for c in result.changes] == ["ben@example.com"]
    assert result.counts()["invalid_asking_to_stop"] == 1


# --- consent


@pytest.mark.parametrize("word", ["yes", "Y", "TRUE", "1", " yes "])
def test_a_clear_yes_grants(word):
    assert one("email consent", word).after.consents == {"email"}


@pytest.mark.parametrize("word", ["no", "N", "False", "0"])
def test_a_clear_no_revokes(word):
    change = one("email consent", word, STORED)
    assert change.after.consents == {"sms"} and change.lost == ["email"]
    assert change.after.revoked == {"email"}
    assert one("email consent", word).after.revoked == {"email"}  # also for a new contact


def test_a_yes_never_grants_a_revoked_channel_again_and_is_counted():
    stored = replace(STORED, consents=frozenset({"email"}), revoked=frozenset({"sms"}))
    result = plan("email,email consent,sms consent\nana@example.com,yes,yes\n", stored)
    [change] = result.changes
    assert change.outcome == "unchanged" and change.yes_revoked and change.after == stored
    assert result.counts()["yes_revoked"] == 1 and result.counts()["gain_consent"] == 0
    # A new number does not lift it either, and an opted-out contact is counted as that.
    assert one("phone,sms consent", "+14155550199,yes", stored).after.revoked == {"sms"}
    out = one("sms consent,opt out", "yes,yes", stored)
    assert out.yes_ignored and not out.yes_revoked


def test_a_yes_for_a_revoked_phone_channel_needs_no_number():
    stored = Details(None, None, None, "UTC", frozenset(), False, frozenset({"voice"}))
    assert one("voice consent", "yes", stored).yes_revoked


def test_silence_and_a_new_number_revoke_nothing():
    for header, row in (("email consent", ""), ("phone", "+14155550199")):
        assert one(header, row, STORED).after.revoked == frozenset()
    dropped = one("phone", "+14155550199", STORED)
    assert dropped.phone_dropped
    assert one("sms consent", "yes", dropped.after).after.consents == {"email", "sms"}  # may come back


@pytest.mark.parametrize("word", ["maybe", "x", "ok", "是", "2"])
def test_anything_else_is_an_error(word):
    assert reasons("email consent", word) == ["bad_yes_no"]
    assert reasons("opt out", word) == ["bad_yes_no"]


def test_silence_is_no_consent_for_a_new_contact():
    assert one("email consent,sms consent", ",").after.consents == frozenset()


@pytest.mark.parametrize("opt_out", ["", "no"])
def test_an_import_never_clears_an_opt_out_and_does_not_store_its_yes(opt_out):
    stored = replace(STORED, consents=frozenset({"sms"}), opted_out=True)
    change = one("email consent,sms consent,opt out", f"yes,no,{opt_out}", stored)
    assert change.after.opted_out and change.yes_ignored
    assert change.after.consents == frozenset()  # the yes is not kept for later; the no counts
    assert change.gained == [] and not change.newly_opted_out


@pytest.mark.parametrize("stored", [None, STORED])
def test_an_opt_out_beats_a_yes_in_the_same_row(stored):
    result = plan("email,voice consent,opt out\nana@example.com,yes,yes\n", stored)
    [change] = result.changes
    assert change.after.opted_out and change.newly_opted_out and change.yes_ignored
    assert change.gained == [] and "voice" not in change.after.consents
    counts = result.counts()
    assert (counts["yes_ignored"], counts["newly_opted_out"], counts["gain_consent"]) == (1, 1, 0)


def test_a_new_phone_number_drops_the_consent_given_for_the_old_one():
    change = one("phone", "+14155550199", STORED)
    assert change.after.consents == {"email"} and change.lost == ["sms"] and change.phone_dropped
    again = one("phone,sms consent", "+14155550199,yes", STORED)
    assert again.after.consents == {"email", "sms"} and not again.phone_dropped
    refused_too = one("phone,sms consent", "+14155550199,no", STORED)
    assert refused_too.lost == ["sms"] and not refused_too.phone_dropped  # lost by the no
    assert one("phone", "+1 415 555 0101", STORED).outcome == "unchanged"


@pytest.mark.parametrize("channel", ["sms", "whatsapp", "voice"])
def test_a_yes_for_a_phone_channel_needs_a_number(channel):
    assert reasons(f"{channel} consent", "yes") == ["consent_without_phone"]
    assert one(f"{channel} consent", "yes", STORED).after.consents >= {channel}


def test_gains_losses_and_new_opt_outs_are_counted_apart():
    text = (
        "email,phone,email consent,sms consent,opt out\n"
        "new@example.com,,yes,,\n"
        "gains@example.com,,yes,,\n"
        "says-no@example.com,,no,,\n"
        "new-number@example.com,+14155550199,,,\n"
        "both@example.com,,no,yes,\n"
        "stops@example.com,,,,yes\n"
        "bad@example.com,1,no,,\n"
    )

    def stored(*consents):
        return Details(None, "+14155550101", None, "UTC", frozenset(consents), False)

    before = {
        "gains@example.com": stored(),
        "says-no@example.com": stored("email"),
        "new-number@example.com": stored("sms"),
        "both@example.com": stored("email"),
        "stops@example.com": stored("email"),
    }
    counts = rules.plan(read(text), before, NOW).counts()
    assert counts == {
        **{"new": 1, "updated": 5, "unchanged": 0, "invalid": 1, "invalid_asking_to_stop": 1},
        **{"gain_consent": 3, "gain_consent_existing": 2, "lose_consent": 3, "lose_consent_new_phone": 1},
        **{"newly_opted_out": 1, "kept_opted_out": 0, "yes_ignored": 0, "yes_revoked": 0},
    }


@pytest.mark.parametrize(
    ("row", "marked"),
    [
        ("bad,,no,", True),
        ("bad,,,yes", True),
        ("bad,,yes,no", False),
        ("ana@example.com,Li, Ana,,yes", True),  # one comma too many: everything moved right
        ("ana@example.com,,no", True),  # one cell too few
        ("ana@example.com,Li, Ana,yes,", True),  # rather one too many
        ("ana@example.com,Li,yes,,", False),
    ],
)
def test_invalid_rows_that_ask_to_stop_are_marked(row, marked):
    errors = plan(f"email,name,email consent,opt out\n{row}\n").errors
    assert errors and {e.asks_to_stop for e in errors} == {marked}


# --- the digest and the sample file


def test_the_digest_follows_everything_that_decides_the_result():
    text = "email,name,notes\nana@example.com,Ana,x\n"
    reading = read(text)

    def of(reading, stored=None):
        return rules.digest(reading, rules.plan(reading, stored or {}, NOW))

    same = of(reading)
    assert same == of(read(text))
    others = [
        of(read(text.replace("x", "y"))),
        of(read(text, zone="UTC")),
        of(read(text, mapping={"email": 0, "name": 2})),
        of(reading, {"ana@example.com": STORED}),
        of(reading, {"ana@example.com": replace(STORED, revoked=frozenset({"voice"}))}),
    ]
    assert len({same, *others}) == 6


def test_the_sample_file():
    result = plan(SAMPLE.read_bytes())
    assert {c.email.split(".")[0] for c in result.changes} == {"ana", "ben", "carla", "dai"}
    assert [(e.row, e.reason) for e in result.errors] == [
        *[(6, "bad_timezone"), (7, "bad_email"), (8, "bad_date"), (9, "repeated_email")],
        *[(10, "repeated_email"), (11, "bad_phone"), (11, "bad_yes_no")],
    ]


# --- any input at all

CELLS = st.sampled_from(
    [
        *("", "yes", "no", "maybe", "a@example.com", "b@example.com", "+14155550101", "+14155550199"),
        *("2026-01-02", "03/04/2026", "UTC", "utc", '"', ",", ";", "\n", "\x00", "\ufeff", "=1", "x" * 1001),
    ]
)
TEXTS = st.lists(st.lists(CELLS, max_size=6), max_size=8).map(
    lambda rows: "email,phone,email consent,sms consent,opt out\n" + "\n".join(map(",".join, rows))
)
CHANNELS = st.frozensets(st.sampled_from([c.value for c in Channel]))
DETAILS = st.builds(
    lambda consents, revoked, **kw: Details(consents=consents - revoked, revoked=revoked, **kw),
    name=st.none(),
    phone=st.sampled_from([None, "+14155550101"]),
    last_interaction_on=st.none(),
    timezone=st.just("UTC"),
    consents=CHANNELS,
    revoked=CHANNELS,
    opted_out=st.booleans(),
)


@given(st.one_of(st.binary(max_size=300), TEXTS.map(str.encode)), DETAILS)
def test_any_bytes_give_a_result_or_a_known_refusal_and_never_undo_an_opt_out(content, stored):
    try:
        table = rules.read_table(content)
    except InvalidFile as refusal:
        assert refusal.reason.isidentifier()
        return
    mapping = rules.suggest_mapping(table.header)
    if "email" not in mapping:
        return
    result = rules.plan(rules.read_rows(content, table, mapping, "UTC"), {"a@example.com": stored}, NOW)
    assert not {c.row for c in result.changes} & {e.row for e in result.errors}
    assert {c.row for c in result.changes} | {e.row for e in result.errors} == {n for n, _ in table.rows}
    emails = [c.email for c in result.changes]
    assert len(emails) == len(set(emails))
    for c in result.changes:
        assert c.after.opted_out or not (c.before and c.before.opted_out)
        assert not (c.after.opted_out and c.gained)
        assert not c.after.consents & c.after.revoked
        assert c.after.revoked >= (c.before.revoked if c.before else frozenset())
        assert c.after.phone or c.after.opted_out or not set(c.gained) & rules.PHONE_CHANNELS

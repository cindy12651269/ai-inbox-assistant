"""The label-based field parser: values, confidence, source page, and what counts as a guess."""

import time

import pytest

from app.cli.make_documents import SPECS
from app.domain.extraction import FIELD_NAMES, MIN_CONFIDENCE, DocType
from app.domain.fields import AMBIGUOUS, empty_document, parse_document
from app.domain.ocr import OcrPage, OcrWord
from app.ocr.fake import page

INVOICE = (
    "INVOICE",
    "From: Acme Supplies",
    "Invoice number: INV-2026-1107",
    "Invoice date: 2026-11-09",
    "Due date: 2026-12-09",
    "Subtotal: 1,000.00",
    "Total due: USD 1,240.00",
)


def parse(*lines, confidence=0.97):
    doc = parse_document([page(1, *lines, confidence=confidence)])
    return doc.doc_type, {f.name: f for f in doc.fields}


def test_reads_every_field():
    doc_type, f = parse(*INVOICE)
    assert doc_type is DocType.INVOICE
    assert tuple(f) == FIELD_NAMES
    assert {n: x.value for n, x in f.items()} == {
        "vendor": "Acme Supplies",
        "document_number": "INV-2026-1107",
        "issue_date": "2026-11-09",
        "due_date": "2026-12-09",
        "total": "1240.00",
        "currency": "USD",
    }
    assert all(x.confidence == 0.97 and x.page == 1 for x in f.values())


def test_fields_carry_their_source_page():
    doc = parse_document([page(1, *INVOICE[:5]), page(2, "Total due: USD 99.00")])
    pages = {f.name: f.page for f in doc.fields}
    assert pages["vendor"] == 1 and pages["total"] == 2 and pages["currency"] == 2


def test_confidence_is_the_lowest_word_of_the_value_only():
    words = (OcrWord("From:", 0.2), OcrWord("Acme", 0.9), OcrWord("Supplies", 0.7))
    doc = parse_document([OcrPage(1, (words,))])
    assert doc.fields[0].value == "Acme Supplies" and doc.fields[0].confidence == 0.7


def test_missing_fields_have_no_value_page_or_confidence():
    doc_type, f = parse("Hello there")
    assert doc_type is DocType.UNKNOWN
    assert (f["total"].value, f["total"].confidence, f["total"].page) == (None, 0.0, None)
    assert [x.value for x in empty_document().fields] == [None] * len(FIELD_NAMES)


@pytest.mark.parametrize(
    ("title", "expected"),
    [("Quotation", DocType.QUOTE), ("ESTIMATE", DocType.QUOTE), ("Invoice", DocType.INVOICE)],
)
def test_document_type(title, expected):
    assert parse(title)[0] is expected


@pytest.mark.parametrize(
    ("raw", "value", "clear"),
    [
        ("2026-11-09", "2026-11-09", True),
        ("9 November 2026", "2026-11-09", True),
        ("9th Nov 2026", "2026-11-09", True),
        ("November 9, 2026", "2026-11-09", True),
        ("09.11.2026", "2026-11-09", False),  # no European signal: see the dotted date tests
        ("25.11.2026", "2026-11-25", True),
        ("09.09.2026", "2026-09-09", True),
        ("25/11/2026", "2026-11-25", True),
        ("11/25/2026", "2026-11-25", True),
        ("03/04/2026", "2026-04-03", False),
        ("30 February 2026", "30 February 2026", True),  # fails validation as not_iso_date
    ],
)
def test_dates(raw, value, clear):
    f = parse(f"Invoice date: {raw}")[1]["issue_date"]
    assert f.value == value
    assert (f.confidence >= MIN_CONFIDENCE) is clear


@pytest.mark.parametrize(
    ("raw", "value", "clear"),
    [
        ("1,240.00", "1240.00", True),
        ("1.240,00", "1240.00", True),
        ("1'240.00", "1240.00", True),
        ("1,234,567.89", "1234567.89", True),
        ("560,50", "560.50", False),  # may be 560,500 with a digit lost
        ("2.315,50", "2315.50", True),
        ("560", "560", True),
        ("-5.00", "-5.00", True),  # fails validation as not_positive
        ("1,240", "1240", False),
        # Split or misread by OCR: the match stops early, so it must not look certain.
        ("1 240.00", "1", False),
        ("560.O0", "560", False),
        ("1.240.00", "1240.00", False),
    ],
)
def test_amounts(raw, value, clear):
    f = parse(f"Total: {raw}")[1]["total"]
    assert f.value == value
    assert (f.confidence >= MIN_CONFIDENCE) is clear


def test_split_document_number_is_a_guess():
    f = parse("Invoice number: INV-2026-1 107")[1]["document_number"]
    assert f.value == "INV-2026-1" and f.confidence == AMBIGUOUS


@pytest.mark.parametrize(
    "line", ["Subtotal: 10.00", "Sub total: 10.00", "Sub-total: 10.00", "Total items here"]
)
def test_lines_that_are_not_the_total(line):
    assert parse(line)[1]["total"].value is None


def test_two_different_totals_are_a_guess():
    f = parse("Total: 100.00", "Amount due: 40.00")[1]["total"]
    assert f.value == "40.00" and f.confidence == AMBIGUOUS


@pytest.mark.parametrize(
    ("lines", "value", "clear"),
    [
        (("Total: € 5.00",), "EUR", True),
        (("Total: £5.00",), "GBP", True),
        (("Total: 5.00 EUR",), "EUR", True),
        (("Total: $5.00",), "USD", False),  # could be CAD or AUD
        (("Currency: USD", "Total: $5.00"), "USD", True),
        (("Currency: USD", "Total: 5.00 EUR"), "USD", False),
        (("Total: 5.00",), None, False),
    ],
)
def test_currency(lines, value, clear):
    f = parse(*lines)[1]["currency"]
    assert f.value == value
    assert (f.confidence >= MIN_CONFIDENCE) is clear


def test_unlabelled_vendor_and_delivery_date():
    f = parse("Acme Supplies", "INVOICE", "Delivery date: 2026-11-30")[1]
    assert f["vendor"].value == "Acme Supplies" and f["vendor"].confidence == AMBIGUOUS
    assert f["issue_date"].value is None


@pytest.mark.parametrize(
    "text",
    ["1," * 5000, "total " * 3000, "invoice no " * 3000, "date " * 3000, "a" * 20000, "from: " + "x " * 9000],
)
def test_hostile_text_is_parsed_quickly(text):
    line = page(1, text).lines[0]
    pages = [OcrPage(n, (line,) * 400) for n in range(1, 11)]  # the most a document can have
    started = time.perf_counter()
    parse_document(pages)
    assert time.perf_counter() - started < 3


# --- a wrong value must never look certain (reviewer findings H1-H5, M1, M2) ------------------------


def certain(*lines):
    """Values the parser would let through without a human, by field."""
    doc = parse_document([page(1, *lines)])
    out = {f.name: f.value for f in doc.fields if f.value is not None and f.confidence >= MIN_CONFIDENCE}
    if doc.doc_type_certain:
        out["doc_type"] = doc.doc_type.value
    return out


@pytest.mark.parametrize(
    ("field", "lines"),
    [
        # H1: a misread separator must not multiply the total
        ("total", ["Total due: USD 1.240.00"]),
        ("total", ["Total due: USD 1,240,00"]),
        ("total", ["Total due: USD 1,24.00"]),
        ("total", ["Total due: USD 560."]),
        # H2: a net or tax amount is not the total
        ("total", ["Total: EUR 1,000.00", "VAT: 200.00", "Total incl. VAT: EUR 1,200.00"]),
        ("total", ["Net total: EUR 1,000.00", "Amount payable: EUR 1,200.00"]),
        ("total", ["Currency: EUR", "Total VAT 200.00", "Amount payable: 1,200.00"]),
        ("total", ["Total: EUR 1,000.00", "Gross: 1,200.00"]),
        # H3: the value goes on after the match
        ("total", ["Total due: USD 1 ,240.00"]),
        ("total", ["Amount due 12/09/2026: 1,240.00"]),
        ("total", ["Amount due 2026-12-09: 1,240.00"]),
        ("document_number", ["Invoice number: 2026.1107"]),
        ("document_number", ["Invoice number: INV-2026 -1107"]),
        ("document_number", ["Invoice number: INV-2026_1107"]),
        # H4: the From line holds more than the vendor, or something else
        ("vendor", ["From: Acme Supplies Invoice number: INV-2026-1107"]),
        ("vendor", ["From: Acme Supplies Bill to: Riverside"]),
        ("vendor", ["From: 2026-11-01 To: 2026-11-30"]),
        ("vendor", ["From: Jane", "Vendor: Acme"]),
        # H5: other documents that quote an invoice number
        ("doc_type", ["CREDIT NOTE", "Invoice number: INV-2026-1107"]),
        ("doc_type", ["RECEIPT", "Invoice number: INV-2026-1107"]),
        ("doc_type", ["INVOICE", "Statement of account"]),
        ("doc_type", ["Hello", "your invoice is attached"]),
        ("doc_type", ["INVOICE", "QUOTE"]),
        # M1, M2: another document's number, another kind of date
        ("document_number", ["INVOICE INV-2026-1107", "Quote ref: Q-2026-0114"]),
        ("due_date", ["INVOICE", "Early payment discount valid until 2026-11-20"]),
        ("due_date", ["INVOICE", "Valid until: 2026-11-20"]),
    ],
)
def test_wrong_or_doubtful_values_are_never_certain(field, lines):
    assert field not in certain(*lines)


def test_two_columns_on_one_line_are_a_guess():
    words = [OcrWord("From:", 0.97), OcrWord("Acme", 0.97), OcrWord("Riverside", 0.97, after_gap=True)]
    doc = parse_document([OcrPage(1, (tuple(words),))])
    assert doc.fields[0].value == "Acme Riverside" and doc.fields[0].confidence == AMBIGUOUS


def test_label_and_value_may_be_far_apart():
    words = [OcrWord("Total:", 0.97), OcrWord("5.00", 0.97, after_gap=True), OcrWord("EUR", 0.97)]
    doc = parse_document([OcrPage(1, (tuple(words),))])
    assert doc.fields[4].value == "5.00" and doc.fields[4].confidence == 0.97


def test_other_documents_are_unknown_and_a_missing_title_is_a_guess():
    assert parse("CREDIT NOTE", *INVOICE[1:])[0] is DocType.UNKNOWN
    untitled = parse_document([page(1, *INVOICE[1:])])
    assert untitled.doc_type is DocType.INVOICE and not untitled.doc_type_certain


@pytest.mark.parametrize("title", ["INVOICE", "Tax invoice", "Invoice INV-2026-1107", "QUOTATION"])
def test_clear_titles(title):
    assert parse_document([page(1, title)]).doc_type_certain


# --- a dropped digit, and text that was cut off (ADR 0012) --------------------------------------------


@pytest.mark.parametrize(
    ("lines", "clear"),
    [
        (("Total due: USD 1,24",), False),
        (("Total due: 1,24",), False),
        (("Total due: EUR 1,24",), True),  # a decimal comma is normal here
        (("Subtotal: 1,00", "VAT: 0,24", "Total due: USD 1,24"), True),
        (("Subtotal: 1,00", "VAT (24%): 0,24", "Total due: USD 1,24"), True),
        (("Subtotal: 1,00", "VAT: 0,20", "Total due: USD 1,24"), False),
        (("Subtotal: 1,24", "Total due: USD 1,24"), False),  # both may have lost the digit
        (("Total due: USD 560.00",), True),
        (("Subtotal: 1,24", "Tax: 0,00", "Total due: USD 1,24"), False),  # zero tax proves nothing
        (("Subtotal: 1,24", "VAT 0%", "Total due: USD 1,24"), False),
        (("Total due: USD 1,24", "Bank account currency: EUR"), False),
    ],
)
def test_a_total_that_may_have_lost_a_digit(lines, clear):
    assert ("total" in certain(*lines)) is clear


def test_every_value_on_a_truncated_line_is_a_guess():
    long = "x" * 300
    for field, line in [
        ("total", f"Total due: USD 10.00 {long}"),
        ("currency", f"Currency: USD {long}"),
        ("document_number", f"Invoice number: INV-1 {long}"),
        ("vendor", f"From: Acme {long}"),
        ("issue_date", f"Invoice date: 2026-11-09 {long}"),
        ("doc_type", f"INVOICE {long}"),
    ]:
        assert field not in certain(line), field
    # The same words with nothing cut off are trusted.
    assert certain("Total due: USD 10.00")["total"] == "10.00"


@pytest.mark.parametrize(("extra", "clear"), [(399, True), (400, False)])
def test_a_total_on_a_page_with_too_many_lines_is_a_guess(extra, clear):
    lines = ["Total due: USD 10.00", *["x"] * extra]
    assert ("total" in certain(*lines)) is clear
    if not clear:  # a different total past the limit is never read
        assert "total" not in certain(*lines, "Total due: USD 99.00")


# --- dotted dates ---------------------------------------------------------------------------------


def due(*lines):
    f = parse(*lines)[1]["due_date"]
    return f.value, f.confidence >= MIN_CONFIDENCE


def test_the_synthetic_eur_invoice_stays_day_first_and_certain():
    spec = next(s for s in SPECS if s.filename == "INV-2026-2087-eur.pdf")
    assert due(spec.title, *spec.lines) == ("2026-12-04", True)


def test_a_dotted_date_in_a_usd_document_is_a_guess():
    assert due("Due date: 11.09.2026", "Total due: USD 500.00") == ("2026-09-11", False)


def test_a_day_first_currency_alone_settles_a_dotted_date():
    assert due("Due date: 11.09.2026", "Total due: CHF 500.00") == ("2026-09-11", True)


def test_a_comma_decimal_alone_settles_a_dotted_date():
    assert due("Due date: 11.09.2026", "Total due: 1.240,00") == ("2026-09-11", True)


def test_sek_is_not_a_day_first_signal():
    assert due("Due date: 11.09.2026", "Total due: SEK 500.00") == ("2026-09-11", False)


def test_cut_text_may_hide_another_total():
    hidden = "x" * 300 + " Total due: USD 99.00"
    assert "total" not in certain("Total: USD 10.00", hidden)


def test_a_currency_on_a_cut_line_still_contradicts():
    assert "currency" not in certain("Currency: USD", "Total due: EUR 10.00 " + "x" * 300)


def test_a_suspect_amount_is_not_a_european_signal():
    assert due("Due date: 11.09.2026", "Total due: USD 1,24") == ("2026-09-11", False)


# --- arithmetic cross-check ---------------------------------------------------------------------------

ITEMS = ("Paper, 40 boxes 800.00", "Toner, 4 cartridges 440.00")


@pytest.mark.parametrize(
    "lines",
    [
        (*ITEMS, "Subtotal: 1,240.00", "Total due: USD 1,240.00"),
        (*ITEMS, "Subtotal: 1,240.00", "VAT (10%): 124.00", "Total due: USD 1,364.00"),
        ("Subtotal: 100.00", "VAT 7%: 7.00", "VAT 19%: 19.00", "Total due: USD 126.00"),
        ("Subtotal: 100.00", "Tax: 0.00", "Total due: USD 100.00"),
        ("Subtotal: 200.00", "VAT: 20% 40.00", "Total due: USD 240.00"),
        ("Date: 11.09.26", *ITEMS, "Subtotal: 1,240.00", "Total due: USD 1,240.00"),
        ("Tools 2.000,00", "Parts 315,50 EUR", "Subtotal: 2.315,50", "Total due: EUR 2.315,50"),
        ("Goods 500.00", "More 400.00", "Discount -100.00", "Subtotal: 800.00", "Total due: USD 800.00"),
        # A part is missing, so there is nothing to compare.
        ("Subtotal: 1,000.00", "Total due: USD 1,240.00"),
        (*ITEMS, "Total due: USD 1,240.00"),
        ("VAT: 24.00", "Total due: USD 1,240.00"),
    ],
)
def test_arithmetic_that_holds_or_cannot_be_checked(lines):
    assert "total" in certain(*lines)


@pytest.mark.parametrize(
    "lines",
    [
        # An item was misread: the items no longer give the subtotal.
        ("Paper 300.00", "Toner 440.00", "Subtotal: 1,240.00", "Total due: USD 1,240.00"),
        # The total was misread.
        (*ITEMS, "Subtotal: 1,240.00", "VAT: 124.00", "Total due: USD 1,864.00"),
        ("Subtotal: 100.00", "VAT: 20.00", "Total due: USD 100.00"),
        # The rate is not the tax amount.
        ("Subtotal: 200.00", "VAT: 20% 40.00", "Total due: USD 220.00"),
        # Two different subtotals.
        ("Subtotal: 100.00", "Subtotal: 200.00", "Total due: USD 200.00"),
    ],
)
def test_arithmetic_that_fails_caps_the_total(lines):
    assert "total" not in certain(*lines)


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.filename)
def test_synthetic_documents_pass_the_cross_check(spec):
    expected = spec.fields["total"]
    assert certain(spec.title, *spec.lines).get("total") == expected

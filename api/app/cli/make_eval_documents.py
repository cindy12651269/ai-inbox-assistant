"""Write the ten extra PDFs of the document eval, and their gold.json, into evals/documents.

With the five of `make_documents` they make the fifteen document cases of task 1.10. Every company,
number and amount is invented. Needs the dev dependencies (reportlab, pillow).

Usage: python -m app.cli.make_eval_documents [--out DIR]
"""

from __future__ import annotations

import argparse
from pathlib import Path

from app.cli.make_documents import Spec, _fields, write_all

DEFAULT_OUT = Path(__file__).resolve().parents[3] / "evals" / "documents"

SPECS = (
    # Text PDFs: other labels, date styles, currency symbols and totals.
    Spec(
        "INV-7731.pdf",
        "INVOICE",
        (
            "Cedar Print Works",
            "",
            "Invoice #: 7731",
            "Date: November 3, 2026",
            "Due: December 3, 2026",
            "",
            "Leaflets, 2,000 copies        $310.00",
            "Folding                        $45.00",
            "",
            "Amount payable: $355.00",
        ),
        "invoice",
        _fields("Cedar Print Works", "7731", "2026-11-03", "2026-12-03", "355.00", "USD"),
    ),
    Spec(
        "INV-2026-3302-vat.pdf",
        "TAX INVOICE",
        (
            "From: Kestrel Security Services",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-2026-3302",
            "Invoice date: 01 December 2026",
            "Due date: 31 December 2026",
            "",
            "Night patrol, November       1,400.00",
            "",
            "Subtotal: 1,400.00",
            "VAT 20%: 280.00",
            "Total: GBP 1,680.00",
        ),
        "invoice",
        _fields("Kestrel Security Services", "INV-2026-3302", "2026-12-01", "2026-12-31", "1680.00", "GBP"),
    ),
    Spec(
        "Q-2026-0207-open.pdf",
        "QUOTE",
        (
            "From: Maple Electrical",
            "Prepared for: Riverside Office Services",
            "Quote ref: Q-2026-0207",
            "Date: 24 November 2026",
            "",
            "Replace 12 ceiling lights",
            "",
            "Estimated total: £940.00",
        ),
        "quote",
        _fields("Maple Electrical", "Q-2026-0207", "2026-11-24", None, "940.00", "GBP"),
    ),
    Spec(
        "RE-2026-0456.pdf",
        "INVOICE",
        (
            "Supplier: Alpenblick Druckerei",
            "Invoice no. RE-2026-0456",
            "Date of issue: 05.11.2026",
            "Payment due: 19.11.2026",
            "",
            "Business cards               180,00",
            "",
            "Amount due: € 180,00",
        ),
        "invoice",
        _fields("Alpenblick Druckerei", "RE-2026-0456", "2026-11-05", "2026-11-19", "180.00", "EUR"),
    ),
    Spec(
        "Q-2026-0311.pdf",
        "QUOTATION",
        (
            "Willow Catering Company",
            "",
            "Quotation number: Q-2026-0311",
            "Quotation date: 2026-12-02",
            "Valid until: 2027-01-02",
            "",
            "Buffet lunch, 40 guests      USD 720.00",
            "Delivery                     USD 35.00",
            "",
            "Grand total: USD 755.00",
        ),
        "quote",
        _fields("Willow Catering Company", "Q-2026-0311", "2026-12-02", "2027-01-02", "755.00", "USD"),
    ),
    Spec(
        "INV-2026-4410-credit.pdf",
        "INVOICE",
        (
            "From: Fernhill Water Supplies",
            "Invoice number: INV-2026-4410",
            "Invoice date: 2026-11-27",
            "Due date: 2026-12-11",
            "",
            "Water bottles, 20            USD 240.00",
            "Deposit returned             USD -40.00",
            "",
            "Previous balance: USD 0.00",
            "Total due: USD 200.00",
        ),
        "invoice",
        _fields("Fernhill Water Supplies", "INV-2026-4410", "2026-11-27", "2026-12-11", "200.00", "USD"),
    ),
    # Scans with no text layer, from mild to poor.
    Spec(
        "INV-2026-5120-scan.pdf",
        "INVOICE",
        (
            "From: Lakeside Courier",
            "Invoice number: INV-2026-5120",
            "Invoice date: 2026-11-30",
            "Due date: 2026-12-14",
            "",
            "Same day delivery, 6 runs",
            "",
            "Total due: USD 168.00",
        ),
        "invoice",
        _fields("Lakeside Courier", "INV-2026-5120", "2026-11-30", "2026-12-14", "168.00", "USD"),
        scanned=True,
        angle=-1.5,
    ),
    Spec(
        "Q-2026-0388-scan.pdf",
        "QUOTATION",
        (
            "From: Stonebridge Joinery",
            "Quote number: Q-2026-0388",
            "Quote date: 8 December 2026",
            "Valid until: 7 January 2027",
            "",
            "Fitted shelving for one room",
            "",
            "Total: GBP 1,275.00",
        ),
        "quote",
        _fields("Stonebridge Joinery", "Q-2026-0388", "2026-12-08", "2027-01-07", "1275.00", "GBP"),
        scanned=True,
        jpeg_quality=25,
        noise=60,
    ),
    Spec(
        "INV-2026-6001-lowres.pdf",
        "INVOICE",
        (
            "From: Orchard Plant Hire",
            "Invoice number: INV-2026-6001",
            "Invoice date: 2026-12-04",
            "Due date: 2027-01-03",
            "",
            "Indoor plants, monthly",
            "",
            "Total due: EUR 89.50",
        ),
        "invoice",
        _fields("Orchard Plant Hire", "INV-2026-6001", "2026-12-04", "2027-01-03", "89.50", "EUR"),
        scanned=True,
        scale=0.55,
        jpeg_quality=40,
    ),
    Spec(
        "INV-2026-6002-poor.pdf",
        "INVOICE",
        (
            "From: Granite Locksmiths",
            "Invoice number: INV-2026-6002",
            "Invoice date: 2026-12-09",
            "Due date: 2026-12-23",
            "",
            "Lock change, rear door",
            "",
            "Total due: USD 215.00",
        ),
        "invoice",
        _fields("Granite Locksmiths", "INV-2026-6002", "2026-12-09", "2026-12-23", "215.00", "USD"),
        scanned=True,
        angle=2.5,
        jpeg_quality=18,
        noise=80,
        scale=0.6,
    ),
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    for name in write_all(args.out, SPECS):
        print(name)


if __name__ == "__main__":
    main()

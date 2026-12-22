"""Write the five synthetic PDFs and gold.json into app/fixtures/documents, and the wider OCR eval
sample into app/fixtures/ocr_eval.

Every company, number and amount is invented. Needs the dev dependencies (reportlab, pillow).

Usage: python -m app.cli.make_documents [--out DIR]
"""

from __future__ import annotations

import argparse
import io
import json
import random
from dataclasses import dataclass
from pathlib import Path

from app.fixtures import DOCUMENTS_DIR

A4_PX = (1240, 1754)  # 150 dpi, like a cheap office scanner


@dataclass(frozen=True)
class Spec:
    filename: str
    title: str
    lines: tuple[str, ...]
    doc_type: str
    fields: dict[str, str | None]
    scanned: bool = False
    # How bad the scan is; only used when `scanned`.
    angle: float = 0.7
    jpeg_quality: int = 45
    noise: int = 36
    scale: float = 1.0  # below 1: a lower scan resolution


def _fields(vendor, number, issued, due, total, currency) -> dict[str, str | None]:
    return {
        "vendor": vendor,
        "document_number": number,
        "issue_date": issued,
        "due_date": due,
        "total": total,
        "currency": currency,
    }


SPECS = (
    Spec(
        "INV-2026-1107.pdf",
        "INVOICE",
        (
            "From: Acme Supplies",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-2026-1107",
            "Invoice date: 2026-11-09",
            "Due date: 2026-12-09",
            "",
            "Paper, 40 boxes          800.00",
            "Toner, 4 cartridges      440.00",
            "",
            "Subtotal: 1,240.00",
            "Total due: USD 1,240.00",
        ),
        "invoice",
        _fields("Acme Supplies", "INV-2026-1107", "2026-11-09", "2026-12-09", "1240.00", "USD"),
    ),
    Spec(
        "INV-2026-0981.pdf",
        "INVOICE",
        (
            "From: Harbor Cleaning Company",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-2026-0981",
            "Invoice date: 26 October 2026",
            "Due date: 26 October 2026",
            "",
            "Window cleaning          560.00",
            "",
            "Total due: USD 560.00",
        ),
        "invoice",
        _fields("Harbor Cleaning Company", "INV-2026-0981", "2026-10-26", "2026-10-26", "560.00", "USD"),
        scanned=True,
    ),
    Spec(
        "Q-2026-0114.pdf",
        "QUOTATION",
        (
            "From: Green Garden Design",
            "Prepared for: Tom Baker",
            "Quote number: Q-2026-0114",
            "Quote date: 12 November 2026",
            "Valid until: 12 December 2026",
            "",
            "Backyard redesign, 60 square metres",
            "",
            "Total: GBP 3,850.00",
        ),
        "quote",
        _fields("Green Garden Design", "Q-2026-0114", "2026-11-12", "2026-12-12", "3850.00", "GBP"),
    ),
    Spec(
        "INV-2026-1152-no-total.pdf",
        "INVOICE",
        (
            "From: Bright Office Furniture",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-2026-1152",
            "Invoice date: 2026-11-18",
            "Due date: 2026-12-18",
            "Currency: USD",
            "",
            "Ergonomic chair, 10 pieces",
            "",
            "The amount will be confirmed separately.",
        ),
        "invoice",
        _fields("Bright Office Furniture", "INV-2026-1152", "2026-11-18", "2026-12-18", None, "USD"),
    ),
    Spec(
        "INV-2026-2087-eur.pdf",
        "INVOICE",
        (
            "Supplier: Nordlicht Werkstatt",
            "Customer: Riverside Office Services",
            "Invoice no. INV-2026-2087",
            "Date of issue: 20.11.2026",
            "Payment due: 04.12.2026",
            "",
            "Workshop tools           2.315,50",
            "",
            "Amount due: 2.315,50 EUR",
        ),
        "invoice",
        _fields("Nordlicht Werkstatt", "INV-2026-2087", "2026-11-20", "2026-12-04", "2315.50", "EUR"),
    ),
)


def _doc(filename, title, doc_type, vendor, number, issued, due, total, currency, lines, **scan) -> Spec:
    """One more synthetic document. `scan` (angle, jpeg_quality, noise, scale) makes it a bad scan."""
    return Spec(
        filename,
        title,
        tuple(lines),
        doc_type,
        _fields(vendor, number, issued, due, total, currency),
        scanned=bool(scan),
        **scan,
    )


# A wider sample for `eval_ocr` (ADR 0021, #117): other labels, date and number formats, currencies,
# a missing field, and scans from clean to poor. Written to EVAL_DIR, so the demo and the other evals
# keep the five documents above.
EXTRA_SPECS = (
    _doc(
        "X01-text-us-net30.pdf",
        "INVOICE",
        "invoice",
        "Maple Street Printing",
        "INV-5521",
        "2026-09-03",
        "2026-10-03",
        "1875.40",
        "USD",
        (
            "From: Maple Street Printing",
            "Bill to: Cedar Dental Group",
            "Invoice number: INV-5521",
            "Invoice date: 2026-09-03",
            "Due date: 2026-10-03",
            "",
            "Brochures, 500 pieces     1,650.00",
            "Sales tax (6%)           225.40",
            "",
            "Total due: USD 1,875.40",
        ),
    ),
    _doc(
        "X02-text-gbp-quote.pdf",
        "QUOTATION",
        "quote",
        "Lakeside Joinery",
        "Q-4410",
        "2026-08-14",
        "2026-09-14",
        "12480.00",
        "GBP",
        (
            "From: Lakeside Joinery",
            "Prepared for: Ruth Okafor",
            "Quote number: Q-4410",
            "Quote date: 14 August 2026",
            "Valid until: 14 September 2026",
            "",
            "Fitted kitchen, oak",
            "",
            "Total: GBP 12,480.00",
        ),
    ),
    _doc(
        "X03-text-chf.pdf",
        "INVOICE",
        "invoice",
        "Alpenblick Treuhand",
        "2026/0334",
        "2026-07-30",
        "2026-08-29",
        "4200.00",
        "CHF",
        (
            "Vendor: Alpenblick Treuhand",
            "Customer: Riverside Office Services",
            "Invoice no. 2026/0334",
            "Date of issue: 30.07.2026",
            "Payment due: 29.08.2026",
            "",
            "Bookkeeping, July     4'200.00",
            "",
            "Amount due: CHF 4'200.00",
        ),
    ),
    _doc(
        "X04-text-eur-dot-dates.pdf",
        "INVOICE",
        "invoice",
        "Kaffeerösterei Nord",
        "RE-90817",
        "2026-06-02",
        "2026-06-16",
        "389.90",
        "EUR",
        (
            "Seller: Kaffeerösterei Nord",
            "Customer: Riverside Office Services",
            "Invoice number: RE-90817",
            "Invoice date: 02.06.2026",
            "Due date: 16.06.2026",
            "",
            "Coffee beans, 20 kg     327,65",
            "VAT (19%)               62,25",
            "",
            "Total due: 389,90 EUR",
        ),
    ),
    _doc(
        "X05-text-estimate.pdf",
        "ESTIMATE",
        "quote",
        "Northgate Roofing",
        "EST-0072",
        "2026-10-05",
        "2026-11-04",
        "7340.00",
        "USD",
        (
            "From: Northgate Roofing",
            "Prepared for: Dana Whitfield",
            "Estimate number: EST-0072",
            "Estimate date: October 5, 2026",
            "Valid until: November 4, 2026",
            "",
            "Re-roof, 140 sq m",
            "",
            "Total: USD 7,340.00",
        ),
    ),
    _doc(
        "X06-text-no-due.pdf",
        "INVOICE",
        "invoice",
        "Pinecone Catering",
        "INV-0240",
        "2026-11-25",
        None,
        "960.00",
        "USD",
        (
            "From: Pinecone Catering",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-0240",
            "Invoice date: 2026-11-25",
            "",
            "Lunch for 24     960.00",
            "",
            "Total due: USD 960.00",
        ),
    ),
    _doc(
        "X07-text-no-currency.pdf",
        "INVOICE",
        "invoice",
        "Quill and Ink Stationers",
        "INV-3318",
        "2026-05-19",
        "2026-06-18",
        "212.50",
        None,
        (
            "From: Quill and Ink Stationers",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-3318",
            "Invoice date: 2026-05-19",
            "Due date: 2026-06-18",
            "",
            "Notebooks, 50     212.50",
            "",
            "Total due: 212.50",
        ),
    ),
    _doc(
        "X08-text-long-number.pdf",
        "INVOICE",
        "invoice",
        "Meridian Freight Services",
        "MFS-2026-0007-114",
        "2026-04-08",
        "2026-05-08",
        "15320.75",
        "USD",
        (
            "From: Meridian Freight Services",
            "Bill to: Riverside Office Services",
            "Invoice number: MFS-2026-0007-114",
            "Invoice date: 2026-04-08",
            "Due date: 2026-05-08",
            "",
            "Freight, pallet x 12     15,320.75",
            "",
            "Total due: USD 15,320.75",
        ),
    ),
    _doc(
        "X09-scan-good.pdf",
        "INVOICE",
        "invoice",
        "Golden Gate Plumbing",
        "INV-7781",
        "2026-03-11",
        "2026-04-10",
        "645.00",
        "USD",
        (
            "From: Golden Gate Plumbing",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-7781",
            "Invoice date: 2026-03-11",
            "Due date: 2026-04-10",
            "",
            "Pipe repair     645.00",
            "",
            "Total due: USD 645.00",
        ),
        angle=0.2,
        jpeg_quality=80,
        noise=12,
    ),
    _doc(
        "X10-scan-medium.pdf",
        "INVOICE",
        "invoice",
        "Sunrise Bakery Supply",
        "INV-1090",
        "2026-02-02",
        "2026-03-04",
        "1130.20",
        "USD",
        (
            "From: Sunrise Bakery Supply",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-1090",
            "Invoice date: 2026-02-02",
            "Due date: 2026-03-04",
            "",
            "Flour, 40 sacks     1,130.20",
            "",
            "Total due: USD 1,130.20",
        ),
        angle=0.7,
        jpeg_quality=45,
        noise=36,
    ),
    _doc(
        "X11-scan-poor.pdf",
        "INVOICE",
        "invoice",
        "Eastside Auto Parts",
        "INV-6032",
        "2026-01-15",
        "2026-02-14",
        "398.60",
        "USD",
        (
            "From: Eastside Auto Parts",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-6032",
            "Invoice date: 2026-01-15",
            "Due date: 2026-02-14",
            "",
            "Brake pads     398.60",
            "",
            "Total due: USD 398.60",
        ),
        angle=1.4,
        jpeg_quality=30,
        noise=60,
        scale=0.8,
    ),
    _doc(
        "X12-scan-gbp-quote.pdf",
        "QUOTATION",
        "quote",
        "Hollow Oak Landscaping",
        "Q-0518",
        "2026-09-21",
        "2026-10-21",
        "2275.00",
        "GBP",
        (
            "From: Hollow Oak Landscaping",
            "Prepared for: Priya Raman",
            "Quote number: Q-0518",
            "Quote date: 21 September 2026",
            "Valid until: 21 October 2026",
            "",
            "Garden path and planting",
            "",
            "Total: GBP 2,275.00",
        ),
        angle=0.5,
        jpeg_quality=50,
        noise=30,
    ),
    _doc(
        "X13-scan-eur.pdf",
        "INVOICE",
        "invoice",
        "Bäckerei Sonnenschein",
        "2026-0455",
        "2026-08-03",
        "2026-08-17",
        "148.30",
        "EUR",
        (
            "Supplier: Bäckerei Sonnenschein",
            "Customer: Riverside Office Services",
            "Invoice no. 2026-0455",
            "Date of issue: 03.08.2026",
            "Payment due: 17.08.2026",
            "",
            "Catering rolls     148,30",
            "",
            "Amount due: 148,30 EUR",
        ),
        angle=0.6,
        jpeg_quality=45,
        noise=36,
    ),
    _doc(
        "X14-scan-no-total.pdf",
        "INVOICE",
        "invoice",
        "Copperfield Consulting",
        "INV-0903",
        "2026-07-07",
        "2026-08-06",
        None,
        "USD",
        (
            "From: Copperfield Consulting",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-0903",
            "Invoice date: 2026-07-07",
            "Due date: 2026-08-06",
            "Currency: USD",
            "",
            "Advisory, 12 hours",
            "",
            "Amount to follow.",
        ),
        angle=0.4,
        jpeg_quality=55,
        noise=24,
    ),
    _doc(
        "X15-scan-small.pdf",
        "INVOICE",
        "invoice",
        "Blue Heron Tours",
        "INV-4477",
        "2026-06-24",
        "2026-07-24",
        "3015.00",
        "USD",
        (
            "From: Blue Heron Tours",
            "Bill to: Riverside Office Services",
            "Invoice number: INV-4477",
            "Invoice date: 2026-06-24",
            "Due date: 2026-07-24",
            "",
            "Staff outing, 30 people     3,015.00",
            "",
            "Total due: USD 3,015.00",
        ),
        angle=0.9,
        jpeg_quality=40,
        noise=40,
        scale=0.65,
    ),
)
EVAL_DIR = DOCUMENTS_DIR.parent / "ocr_eval"


def _text_pdf(spec: Spec) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen.canvas import Canvas

    out = io.BytesIO()
    canvas = Canvas(out, pagesize=A4, invariant=1)  # no timestamps: same input, same bytes
    canvas.setTitle(spec.filename)
    y = A4[1] - 80
    canvas.setFont("Helvetica-Bold", 22)
    canvas.drawString(60, y, spec.title)
    canvas.setFont("Helvetica", 13)
    for line in spec.lines:
        y -= 26
        canvas.drawString(60, y, line)
    canvas.save()
    return out.getvalue()


def _scanned_pdf(spec: Spec) -> bytes:
    """The text as a slightly turned, noisy, grey JPEG: no text layer, so only OCR can read it."""
    from PIL import Image, ImageChops, ImageDraw, ImageFont
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas

    sheet = Image.new("L", A4_PX, 246)
    draw = ImageDraw.Draw(sheet)
    draw.text((130, 150), spec.title, font=ImageFont.load_default(46), fill=45)
    for n, line in enumerate(spec.lines, start=1):
        draw.text((130, 180 + n * 56), line, font=ImageFont.load_default(28), fill=60)
    sheet = sheet.rotate(spec.angle, resample=Image.Resampling.BICUBIC, fillcolor=246)
    rng = random.Random(981)
    speckles = bytes(rng.randrange(0, spec.noise) for _ in range(A4_PX[0] * A4_PX[1]))
    noise = Image.frombytes("L", A4_PX, speckles)
    sheet = ImageChops.subtract(sheet, noise)

    if spec.scale != 1.0:
        sheet = sheet.resize((round(A4_PX[0] * spec.scale), round(A4_PX[1] * spec.scale)))
    jpeg = io.BytesIO()
    sheet.save(jpeg, "JPEG", quality=spec.jpeg_quality)
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=A4, invariant=1)
    canvas.setTitle(spec.filename)
    canvas.drawImage(ImageReader(io.BytesIO(jpeg.getvalue())), 0, 0, *A4)
    canvas.save()
    return out.getvalue()


def write_all(out_dir: Path, specs: tuple[Spec, ...] = SPECS) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    for spec in specs:
        (out_dir / spec.filename).write_bytes(_scanned_pdf(spec) if spec.scanned else _text_pdf(spec))
    gold = {s.filename: {"doc_type": s.doc_type, "fields": s.fields} for s in specs}
    (out_dir / "gold.json").write_text(json.dumps(gold, indent=2) + "\n")
    return [s.filename for s in specs]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DOCUMENTS_DIR)
    parser.add_argument("--eval-out", type=Path, default=EVAL_DIR, help="the wider OCR eval sample")
    args = parser.parse_args(argv)
    for name in write_all(args.out) + write_all(args.eval_out, EXTRA_SPECS):
        print(name)


if __name__ == "__main__":
    main()

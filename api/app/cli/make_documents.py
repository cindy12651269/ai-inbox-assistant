"""Write the five synthetic PDFs and gold.json into app/fixtures/documents.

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
    args = parser.parse_args(argv)
    for name in write_all(args.out):
        print(name)


if __name__ == "__main__":
    main()

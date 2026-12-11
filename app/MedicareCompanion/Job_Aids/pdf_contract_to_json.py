#!/usr/bin/env python3
"""Extract the MA Contract Directory PDF into JSON, preserving each row's
green/red highlight.

The PDF lays the directory out as a single table with three columns:
    Contract Number | Organization Type | Contract Effective Date

Every data row sits on a colored band. Most rows are GREEN; specific rows are
highlighted RED. The color only exists as a filled rectangle in the PDF (it is
not part of the text), so plain text extraction loses it. This script reads both
the text (with coordinates) and the vector fill rectangles, then labels each
contract row by the color of the band it falls on.

Usage:
    python pdf_contract_to_json.py "MA Contract Directory.pdf" -o MA_Contract_Directory.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys

import pymupdf

# A contract id is a single letter (or leading digit) followed by four digits,
# e.g. H9411, R6694, X0001, 90091.
CONTRACT_RE = re.compile(r"^[A-Z0-9]\d{4}$")
DATE_RE = re.compile(r"^\d{2}/\d{2}/\d{4}$")

# Column boundaries (x0 of a word decides its column).
COL_TYPE_MIN = 90.0   # organization type starts here
COL_DATE_MIN = 185.0  # effective date starts here

# Header labels that must never be mistaken for an organization type.
HEADER_WORDS = {"Organization", "Type", "Contract", "Effective", "Date", "Number"}


def classify_color(color) -> str:
    """Return 'red' or 'green' for a fill color, or None for anything else
    (e.g. the gray header band)."""
    if not color or len(color) < 3:
        return None
    r, g, b = color[0], color[1], color[2]
    # Red highlight ~ (0.75, 0.0, 0.0)
    if r > 0.5 and g < 0.45 and b < 0.45:
        return "red"
    # Green band ~ (0.61, 0.73, 0.35): green dominant, not a gray.
    if g > 0.5 and g >= r and abs(r - g) > 0.05:
        return "green"
    return None


def color_bands(page):
    """Collect (y0, y1, x0, x1, color) for every red/green fill rectangle."""
    bands = []
    for d in page.get_drawings():
        fill = d.get("fill")
        if fill is None:
            continue
        color = classify_color(fill)
        if color is None:
            continue
        r = d["rect"]
        bands.append((r.y0, r.y1, r.x0, r.x1, color))
    return bands


def band_color(bands, xc, yc) -> str:
    for y0, y1, x0, x1, color in bands:
        if y0 - 0.5 <= yc <= y1 + 0.5 and x0 - 0.5 <= xc <= x1 + 0.5:
            return color
    return None


def extract_page(page):
    """Yield row dicts for a single page."""
    words = page.get_text("words")  # (x0, y0, x1, y1, text, block, line, wno)
    bands = color_bands(page)

    contracts = []  # (yc, xc, text)
    types = []      # (yc, y0, x0, text)
    dates = []      # (yc, text)

    for x0, y0, x1, y1, text, *_ in words:
        yc = (y0 + y1) / 2.0
        xc = (x0 + x1) / 2.0
        if x0 < COL_TYPE_MIN:
            if CONTRACT_RE.match(text):
                contracts.append((yc, xc, text))
        elif x0 < COL_DATE_MIN:
            if text not in HEADER_WORDS:
                types.append((yc, y0, x0, text))
        else:
            if DATE_RE.match(text):
                dates.append((yc, text))

    contracts.sort(key=lambda c: c[0])
    dates.sort(key=lambda d: d[0])

    # Build vertical bands around each contract number so multi-line rows
    # (e.g. "National PACE") capture all their type words.
    ycenters = [c[0] for c in contracts]
    bounds = []
    for i, yc in enumerate(ycenters):
        top = (ycenters[i - 1] + yc) / 2.0 if i > 0 else yc - 1000.0
        bot = (ycenters[i + 1] + yc) / 2.0 if i + 1 < len(ycenters) else yc + 1000.0
        bounds.append((top, bot))

    rows = []
    for i, (yc, xc, cnum) in enumerate(contracts):
        top, bot = bounds[i]

        type_words = sorted(
            [(y0, x0, t) for (tyc, y0, x0, t) in types if top < tyc <= bot],
            key=lambda w: (round(w[0], 1), w[1]),
        )
        org_type = " ".join(t for _, _, t in type_words).strip()

        date_words = [t for (dyc, t) in dates if top < dyc <= bot]
        date = date_words[0] if date_words else ""

        color = band_color(bands, xc, yc) or "green"

        rows.append(
            {
                "Contract Number": cnum,
                "Organization Type": org_type,
                "Contract Effective Date": date,
                "Highlight": color,
            }
        )
    return rows


def extract_pdf(path):
    doc = pymupdf.open(path)
    records = []
    for page in doc:
        records.extend(extract_page(page))
    doc.close()
    return records


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Convert the MA Contract Directory PDF to JSON with row highlight colors."
    )
    parser.add_argument("pdf", help="Path to the MA Contract Directory PDF.")
    parser.add_argument("-o", "--output", help="Output JSON file (default: stdout).")
    parser.add_argument("--indent", type=int, default=2, help="JSON indent (default: 2).")
    parser.add_argument(
        "--green-label",
        default="green",
        help="Value to use for green-highlighted rows (default: green).",
    )
    parser.add_argument(
        "--red-label",
        default="red",
        help="Value to use for red-highlighted rows (default: red).",
    )
    args = parser.parse_args(argv)

    records = extract_pdf(args.pdf)

    if args.green_label != "green" or args.red_label != "red":
        mapping = {"green": args.green_label, "red": args.red_label}
        for rec in records:
            rec["Highlight"] = mapping.get(rec["Highlight"], rec["Highlight"])

    text = json.dumps(records, indent=args.indent, ensure_ascii=False)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        reds = sum(1 for r in records if r["Highlight"] == args.red_label)
        greens = len(records) - reds
        print(
            f"Wrote {len(records)} records ({greens} green, {reds} red) to {args.output}",
            file=sys.stderr,
        )
    else:
        print(text)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Convert the U-P-S SEP Job Aid CSV into AI-readable JSON.

This job aid is a matrix: the first column is a field label (e.g. "Who is
Eligible?", "Notes") and the remaining columns are one Special Enrollment
Period each — U-SEP, P-SEP, and S-SEP. The script pivots it so each SEP becomes
one object keyed by stable snake_case fields, letting a model look up any SEP's
eligibility rules directly without scanning the raw sheet. It pairs with the
U-P-S SEP Decision Tree for step-by-step determination.

Shares the cleaning behavior of the sibling job-aid scripts:
  * utf-8-sig is tried first, then cp1252 (this export is cp1252).
  * Smart-punctuation mojibake and the U+FFFD replacement char are repaired.
  * In-cell hard wraps / whitespace are collapsed to single spaces.
  * The export's lone "?" / bullet glyphs are normalized to real bullets.

Usage:
    python ups_sep_jobaid_to_json.py "Book 1(U-P-S SEP Job Aid).csv" \
        -o UPS_SEP_Job_Aid.json
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys

_WS_RE = re.compile(r"\s+")

# Repairs for smart punctuation that was double-encoded on export.
_MOJIBAKE = [
    ("\u00e2\u20ac\u0153", "\u201c"),  # “
    ("\u00e2\u20ac\u009d", "\u201d"),  # ”
    ("\u00e2\u20ac\u2122", "\u2019"),  # ’
    ("\u00e2\u20ac\u02dc", "\u2018"),  # ‘
    ("\u00e2\u20ac\u201c", "\u2013"),  # –
    ("\u00e2\u20ac\u201d", "\u2014"),  # —
    ("\u00e2\u20ac\u00a2", "\u2022"),  # •
    ("\u00e2\u20ac\u00a6", "\u2026"),  # …
    ("\u00e2\u20ac", "\u201d"),
    ("\u00c2\u00a0", " "),
]

# Repair the Unicode replacement char (U+FFFD) left by lossy re-saves.
_FFFD_APOS_RE = re.compile(r"(?<=\w)\ufffd(?=\w)")
_FFFD_DASH_RE = re.compile(r"\s*\ufffd\s*")

# Known field labels -> canonical output keys (matched on a normalized label).
LABEL_MAP = {
    "election code": "election_code",
    "attestation codes": "attestation_codes",
    "attestation code": "attestation_codes",
    "who is eligible": "who_is_eligible",
    "when are they eligible": "when_eligible",
    "what is the effective date": "effective_date",
    "how do you verify eligibility": "how_to_verify_eligibility",
    "who is not eligible": "who_is_not_eligible",
    "is there an ef attestation": "ef_attestation",
    "notes": "notes",
}


def _fix_mojibake(value: str) -> str:
    for bad, good in _MOJIBAKE:
        if bad in value:
            value = value.replace(bad, good)
    return value


def _clean(value: str) -> str:
    """Repair encoding artifacts, normalize bullets, collapse whitespace, trim."""
    if value is None:
        return ""
    value = _fix_mojibake(value)
    value = _FFFD_APOS_RE.sub("\u2019", value)
    value = _FFFD_DASH_RE.sub(" \u2013 ", value)
    # The export uses a lone "?" as a bullet glyph; turn "? " into a bullet.
    value = re.sub(r"(?<![A-Za-z0-9])\?\s+", "\u2022 ", value)
    value = re.sub(r"\uf0b7", "\u2022", value)
    return _WS_RE.sub(" ", value).strip()


def _normalize_label(label: str) -> str:
    low = _WS_RE.sub(" ", _fix_mojibake(label or "")).strip().lower()
    return low.rstrip("?").strip().replace("(s)", "s")


def _read_text(path: str, encoding: str | None) -> str:
    encodings = [encoding] if encoding else ["utf-8-sig", "cp1252"]
    last_err = None
    for enc in encodings:
        try:
            with open(path, "r", encoding=enc, newline="") as fh:
                return fh.read()
        except UnicodeDecodeError as e:
            last_err = e
    raise last_err


def csv_to_seps(text: str) -> list[dict]:
    """Pivot the label x SEP matrix into one record per SEP column."""
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        return []

    header = rows[0]
    sep_names = [_clean(h) for h in header[1:]]  # e.g. U-SEP, P-SEP, S-SEP
    records: list[dict] = [{"election_code": name} for name in sep_names]

    for row in rows[1:]:
        if not row or not _clean(row[0]):
            continue
        norm = _normalize_label(row[0])
        key = LABEL_MAP.get(norm) or (_WS_RE.sub("_", norm) or "field")
        if key == "election_code":
            continue  # header already provides the SEP name
        for i, rec in enumerate(records):
            col = i + 1
            rec[key] = _clean(row[col]) if col < len(row) else ""
    return records


def build_payload(records: list[dict]) -> dict:
    return {
        "meta": {
            "title": "U-P-S SEP Job Aid",
            "description": (
                "Reference card for three Medicare Special Enrollment Periods "
                "(U-SEP, P-SEP, S-SEP). Each record covers one SEP: its "
                "attestation code(s), who is and is not eligible, when they are "
                "eligible, the effective date, how to verify, whether an EF "
                "attestation exists, and notes. Use alongside the U-P-S SEP "
                "Decision Tree for step-by-step eligibility determination."
            ),
            "election_codes": [r.get("election_code", "") for r in records],
            "fields": {
                "election_code": "The SEP this record describes (U-SEP, P-SEP, S-SEP).",
                "attestation_codes": "Attestation code(s) that map to this SEP.",
                "who_is_eligible": "Which members qualify for this SEP.",
                "when_eligible": "The timeframe in which the SEP may be used.",
                "effective_date": "Resulting effective date.",
                "how_to_verify_eligibility": "How to verify eligibility (MARx, etc.).",
                "who_is_not_eligible": "Which members do NOT qualify.",
                "ef_attestation": "Whether an enrollment-form attestation applies.",
                "notes": "Additional notes and exceptions.",
            },
        },
        "seps": records,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert the U-P-S SEP Job Aid CSV into AI-readable JSON."
    )
    parser.add_argument(
        "input",
        nargs="?",
        default="Book 1(U-P-S SEP Job Aid).csv",
        help="Input CSV (default: 'Book 1(U-P-S SEP Job Aid).csv').",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="UPS_SEP_Job_Aid.json",
        help="Output JSON path (default: UPS_SEP_Job_Aid.json). Use '-' for stdout.",
    )
    parser.add_argument("--indent", type=int, default=2, help="JSON indent (default: 2).")
    parser.add_argument("--encoding", help="Force a specific input encoding.")
    args = parser.parse_args(argv)

    text = _read_text(args.input, args.encoding)
    records = csv_to_seps(text)
    payload = json.dumps(build_payload(records), indent=args.indent, ensure_ascii=False)

    if args.output == "-":
        sys.stdout.write(payload + "\n")
    else:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(payload + "\n")

    print(
        f"Converted {len(records)} SEPs "
        f"({', '.join(r.get('election_code', '') for r in records)}).",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

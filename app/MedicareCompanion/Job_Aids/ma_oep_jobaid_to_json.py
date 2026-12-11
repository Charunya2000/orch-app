#!/usr/bin/env python3
"""Convert the MA OEP Job Aid CSV into AI-readable JSON.

Unlike the other job-aid sheets, this file is a two-column key/value card: the
first column is a field label (e.g. "Who is Eligible?", "Notes") and the second
is its (often multi-line) value. This script maps each known label to a stable
snake_case key so a model can look up a field directly, and keeps the full
cleaned text as the value.

It shares the cleaning behavior of the sibling scripts:
  * utf-8-sig is tried first, then cp1252 (job-aid exports are usually cp1252).
  * Smart-punctuation mojibake and stray control glyphs are repaired.
  * Internal hard-wraps/whitespace are collapsed to single spaces.
  * Bullet glyphs ("?" used as a bullet in the export) are normalized so lists
    read cleanly; the raw layout is not otherwise restructured.

Usage:
    python ma_oep_jobaid_to_json.py "Book 1(MA OEP Job Aid).csv" \
        -o MA_OEP_Job_Aid.json
"""

from __future__ import annotations

import argparse
import csv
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

# Known field labels -> canonical output keys (matched on a normalized label).
LABEL_MAP = {
    "tier": "tier",
    "election code": "election_code",
    "attestation code": "attestation_code",
    "who is eligible": "who_is_eligible",
    "who is not eligible": "who_is_not_eligible",
    "what are their options": "options",
    "when are they eligible": "when_eligible",
    "how do we verify eligibility": "how_to_verify_eligibility",
    "when are they effective": "effective_date",
    "is there an ef attestation": "ef_attestation",
    "example": "example",
    "notes": "notes",
    "iep/icep used to enroll on current plan": "iep_icep_used_on_current_plan",
    "ma oep eligibility examples": "eligibility_examples",
}


def _fix_mojibake(value: str) -> str:
    for bad, good in _MOJIBAKE:
        if bad in value:
            value = value.replace(bad, good)
    return value


def _clean(value: str) -> str:
    """Repair mojibake, normalize bullets, collapse whitespace, and trim."""
    if value is None:
        return ""
    value = _fix_mojibake(value)
    # The export uses a lone "?" as a bullet glyph; turn "? " into a bullet.
    value = re.sub(r"(?<![A-Za-z0-9])\?\s+", "\u2022 ", value)
    # A "?" glued to the start of a line likewise.
    value = re.sub(r"\?\uf0b7|\uf0b7", "\u2022", value)
    return _WS_RE.sub(" ", value).strip()


def _normalize_label(label: str) -> str:
    low = _WS_RE.sub(" ", _fix_mojibake(label or "")).strip().lower()
    return low.rstrip("?").strip()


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


def csv_to_record(text: str) -> dict:
    """Parse the key/value card into a single keyed dict."""
    reader = csv.reader(text.splitlines())
    record: dict = {}
    for row in reader:
        if not row or not _clean(row[0]):
            continue
        raw_label = row[0]
        value = _clean(row[1]) if len(row) > 1 else ""
        norm = _normalize_label(raw_label)
        key = LABEL_MAP.get(norm)
        if key is None:
            key = _WS_RE.sub("_", norm) or "field"
        record[key] = value
    return record


def build_payload(record: dict) -> dict:
    return {
        "meta": {
            "title": "MA OEP Job Aid",
            "description": (
                "Reference card for the Medicare Advantage Open Enrollment "
                "Period (MA OEP). Each field summarizes one aspect of MA OEP "
                "eligibility and use: who qualifies, who does not, options, "
                "timing, how to verify in MARx / the MA Contract Directory, "
                "effective date, attestation, and worked examples. Use "
                "alongside the MA OEP Decision Tree for step-by-step "
                "eligibility determination."
            ),
            "election_period": "MA OEP",
            "tier": record.get("tier", ""),
            "election_code": record.get("election_code", ""),
            "attestation_code": record.get("attestation_code", ""),
        },
        "job_aid": record,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert the MA OEP Job Aid CSV into AI-readable JSON."
    )
    parser.add_argument(
        "input",
        nargs="?",
        default="Book 1(MA OEP Job Aid).csv",
        help="Input CSV (default: 'Book 1(MA OEP Job Aid).csv').",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="MA_OEP_Job_Aid.json",
        help="Output JSON path (default: MA_OEP_Job_Aid.json). Use '-' for stdout.",
    )
    parser.add_argument("--indent", type=int, default=2, help="JSON indent (default: 2).")
    parser.add_argument("--encoding", help="Force a specific input encoding.")
    args = parser.parse_args(argv)

    text = _read_text(args.input, args.encoding)
    record = csv_to_record(text)
    payload = json.dumps(build_payload(record), indent=args.indent, ensure_ascii=False)

    if args.output == "-":
        sys.stdout.write(payload + "\n")
    else:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(payload + "\n")

    print(f"Converted {len(record)} job-aid fields.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

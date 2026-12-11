#!/usr/bin/env python3
"""Convert the SEP Reason Code Matrix CSV into AI-readable JSON.

The matrix maps each MARx / OEC attestation code to its election period and the
SEP reason codes used across MP, PEP, and Affiliation drop-downs, plus the long
description, enrollment/disenrollment applicability, paper-EF wording, hierarchy
tier, and the timeframe the SEP may be used.

This is the fallback source referenced by the Attestation Quick Guide: when a
SEP code is not found there, it is looked up here. The output keeps one object
per row, keyed by the attestation code, with tidy field names so a model can
resolve a code without scanning the raw sheet.

Design notes:
  * Job-aid exports are often Windows-1252 (curly quotes/apostrophes as 0x92,
    bullet 0x95, etc.); utf-8-sig is tried first, then cp1252.
  * Whitespace inside cells (hard line-wraps from the spreadsheet) is collapsed
    to single spaces so descriptions read cleanly.
  * Yes/No cells become booleans where unambiguous; blanks stay null.
  * The attestation code header carries trailing markers (e.g. "CSP  *Valid
    only for MA PBPs"); the bare code and any qualifier note are split apart.

Usage:
    python sep_matrix_to_json.py "SEP Reason Code Matrix(Sheet1).csv" \
        -o SEP_Reason_Code_Matrix.json
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys

_WS_RE = re.compile(r"\s+")

# Canonical output keys for the known source headers (matched loosely so minor
# header wording/whitespace changes still map correctly).
FIELD_MAP = [
    ("attestation_code_raw", ["marx", "oec", "attestation code"]),
    ("election_period", ["election period"]),
    ("sep_reason_mp", ["mp drop-down", "sep reason\n"]),
    ("sep_reason_code_pep", ["pep drop-down"]),
    ("sep_reason_code_affiliation", ["affiliation"]),
    ("long_description", ["long description"]),
    ("applicable_to_enrollment", ["applicable to enrollment"]),
    ("applicable_to_disenrollment", ["applicable to disenrollment"]),
    ("paper_ef_wording", ["paper ef"]),
    ("hierarchy_tier", ["heirarchy tier", "hierarchy tier"]),
    ("timeframe_to_use_sep", ["timeframe to use sep"]),
]

_YES = {"yes", "y"}
_NO = {"no", "n"}
_BLANKISH = {"", "n/a", "na", "tbd"}

# Repairs for smart punctuation that was double-encoded when the sheet was
# exported (valid UTF-8 bytes for e.g. “ re-encoded through cp1252). Longer
# sequences are listed first so they are replaced before their prefixes.
_MOJIBAKE = [
    ("\u00e2\u20ac\u0153", "\u201c"),  # “
    ("\u00e2\u20ac\u009d", "\u201d"),  # ”
    ("\u00e2\u20ac\u2122", "\u2019"),  # ’
    ("\u00e2\u20ac\u02dc", "\u2018"),  # ‘
    ("\u00e2\u20ac\u201c", "\u2013"),  # –
    ("\u00e2\u20ac\u201d", "\u2014"),  # —
    ("\u00e2\u20ac\u00a2", "\u2022"),  # •
    ("\u00e2\u20ac\u00a6", "\u2026"),  # …
    ("\u00e2\u20ac", "\u201d"),          # stray closing quote
    ("\u00c2\u00a0", " "),                # nbsp
]


def _fix_mojibake(value: str) -> str:
    for bad, good in _MOJIBAKE:
        if bad in value:
            value = value.replace(bad, good)
    return value


def _clean(value: str) -> str:
    """Repair mojibake, collapse internal whitespace/newlines, and trim."""
    if value is None:
        return ""
    return _WS_RE.sub(" ", _fix_mojibake(value)).strip()


def _read_text(path: str, encoding: str | None) -> str:
    """Read a CSV file, tolerating common Windows encodings."""
    encodings = [encoding] if encoding else ["utf-8-sig", "cp1252"]
    last_err = None
    for enc in encodings:
        try:
            with open(path, "r", encoding=enc, newline="") as fh:
                return fh.read()
        except UnicodeDecodeError as e:
            last_err = e
    raise last_err


def _canonical_key(header: str) -> str | None:
    """Map a raw source header to a canonical output key.

    Precedence matters: the long-description column header also contains the
    words 'election period', so it is matched first and the plain election
    period column is only matched when 'long description' is absent.
    """
    low = _clean(header).lower()
    if "long description" in low:
        return "long_description"
    for key, needles in FIELD_MAP:
        if key in ("long_description", "election_period"):
            continue
        if any(n in low for n in needles):
            return key
    if "election period" in low:
        return "election_period"
    return None


def _to_bool(value: str):
    """Return True/False for yes/no cells, else None."""
    low = _clean(value).lower()
    if low in _YES:
        return True
    if low in _NO:
        return False
    return None


def _split_code(raw: str) -> tuple[str, str]:
    """Separate the bare attestation code from any trailing qualifier note.

    e.g. "CSP  *Valid only for MA PBPs" -> ("CSP", "*Valid only for MA PBPs")
         "CRE** for 6012s only"         -> ("CRE", "** for 6012s only")
         "12G"                          -> ("12G", "")
    """
    cleaned = _clean(raw)
    if not cleaned:
        return "", ""
    m = re.match(r"^([A-Za-z0-9]+)(.*)$", cleaned)
    if not m:
        return cleaned, ""
    code, rest = m.group(1), m.group(2).strip()
    return code, rest


def csv_to_records(text: str) -> list[dict]:
    """Parse the matrix CSV into keyed, cleaned record dicts."""
    reader = csv.reader(text.splitlines())
    rows = list(reader)
    if not rows:
        return []

    header = rows[0]
    # Precompute canonical keys per column index; unknown columns keep a slug.
    keys: list[str] = []
    for i, h in enumerate(header):
        key = _canonical_key(h)
        if key is None:
            slug = _WS_RE.sub("_", _clean(h).lower()) or f"column_{i}"
            key = slug
        keys.append(key)

    records = []
    for row in rows[1:]:
        if not any(_clean(c) for c in row):
            continue  # skip fully blank lines
        record: dict = {}
        for i, key in enumerate(keys):
            val = _clean(row[i]) if i < len(row) else ""
            record[key] = val

        raw_code = record.get("attestation_code_raw", "")
        code, qualifier = _split_code(raw_code)
        ordered = {"attestation_code": code}
        if qualifier:
            ordered["attestation_code_qualifier"] = qualifier
        for key, _ in FIELD_MAP:
            if key == "attestation_code_raw":
                continue
            if key in record:
                ordered[key] = record[key]
        # Any extra unmapped columns.
        for key, val in record.items():
            if key not in ordered and key != "attestation_code_raw":
                ordered[key] = val

        # Boolean-ize the applicability fields (keep original text is not needed;
        # yes/no is unambiguous here).
        for bkey in ("applicable_to_enrollment", "applicable_to_disenrollment"):
            if bkey in ordered:
                b = _to_bool(ordered[bkey])
                ordered[bkey] = b if b is not None else (ordered[bkey] or None)

        records.append(ordered)
    return records


def build_payload(records: list[dict]) -> dict:
    return {
        "meta": {
            "title": "SEP Reason Code Matrix",
            "description": (
                "Lookup of Medicare Special Enrollment Period (SEP) reason codes "
                "keyed by the MARx / OEC attestation code. Use this as the "
                "fallback when a SEP code is not found in the Attestation Quick "
                "Guide. Each record gives the election period, the SEP reason "
                "code as it appears in the MP, PEP, and Affiliation drop-downs, "
                "the long description, whether it applies to enrollment and/or "
                "disenrollment, the paper enrollment-form wording, the hierarchy "
                "tier, and the timeframe the SEP may be used."
            ),
            "fields": {
                "attestation_code": "MARx / OEC attestation code (the lookup key).",
                "attestation_code_qualifier": "Any trailing note on the code "
                "(e.g. '*Valid only for MA PBPs', '** for 6012s only').",
                "election_period": "Election period label/letter for this code.",
                "sep_reason_mp": "SEP Reason as shown in the MP drop-down.",
                "sep_reason_code_pep": "SEP Reason Code as shown in the PEP drop-down.",
                "sep_reason_code_affiliation": "SEP Reason Code (Affiliation).",
                "long_description": "Full description of the election period / SEP.",
                "applicable_to_enrollment": "True/False (or text) if usable for enrollment.",
                "applicable_to_disenrollment": "True/False (or text) if usable for disenrollment.",
                "paper_ef_wording": "How the attestation reads on the paper EF.",
                "hierarchy_tier": "Election-period hierarchy tier.",
                "timeframe_to_use_sep": "When the SEP may be used.",
            },
        },
        "sep_reason_codes": records,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert the SEP Reason Code Matrix CSV into AI-readable JSON."
    )
    parser.add_argument(
        "input",
        nargs="?",
        default="SEP Reason Code Matrix(Sheet1).csv",
        help="Input CSV (default: 'SEP Reason Code Matrix(Sheet1).csv').",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="SEP_Reason_Code_Matrix.json",
        help="Output JSON path (default: SEP_Reason_Code_Matrix.json). "
        "Use '-' for stdout.",
    )
    parser.add_argument("--indent", type=int, default=2, help="JSON indent (default: 2).")
    parser.add_argument("--encoding", help="Force a specific input encoding.")
    args = parser.parse_args(argv)

    text = _read_text(args.input, args.encoding)
    records = csv_to_records(text)
    payload = json.dumps(build_payload(records), indent=args.indent, ensure_ascii=False)

    if args.output == "-":
        sys.stdout.write(payload + "\n")
    else:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(payload + "\n")

    print(f"Converted {len(records)} SEP reason codes.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

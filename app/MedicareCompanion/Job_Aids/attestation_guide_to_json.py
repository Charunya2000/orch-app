#!/usr/bin/env python3
"""Extract the Attestation Quick Guide PDF into an AI-readable JSON with no
further model scanning required.

The guide is a three-column table:
    Attestation (member statement) | Attestation Code in EEViewer | Election Period Code

Each data row's Attestation Code (e.g. NEW, ICE, MCD*) sits at the top of its
cell and the (often multi-line) attestation text flows downward beneath the same
code line, so every text/code word is assigned to the most recent election-code
row at or above it. This reconstructs each record cleanly regardless of how many
lines the attestation wraps to.

Two source markers are preserved verbatim and also surfaced as booleans:
  * "[OEC]" appears in some attestation statements  -> field "oec".
  * a trailing "*" on the attestation code (MCD*, SNP*) means route the
    enrollment form to SNP -> field "route_to_snp" (see meta.snp_routing_note).

The header text requested for the output is captured too:
  * the purpose / "check the SEP Reason Code Matrix" instruction, and
  * the "*Denotes to route enrollment form to SNP ..." note.

Usage:
    python attestation_guide_to_json.py "Attestation Quick Guide.pdf" \
        -o Attestation_Quick_Guide.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict

import pymupdf

# Column boundaries by word x0. Codes render at x0~428, election letters at
# x0~527, and the attestation text never reaches x0=415.
COL_CODE_MIN = 415.0   # attestation code column starts here
COL_EP_MIN = 500.0     # election period code column starts here

# Valid single-letter election period codes seen in the guide.
ELECTION_LETTERS = set("EISMVUTW")
# Words tolerance for grouping the election-code column into rows.
ROW_Y_TOL = 5.0
# Drop text sitting more than this far above the first data row (page header).
HEADER_PAD = 10.0

_WS_RE = re.compile(r"\s+")
_FOOTER_RE = re.compile(r"Page\s+\d+\s+of\s+\d+")


def _clean(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _is_election_word(text: str, x0: float) -> bool:
    """True if a word is an Election Period Code cell entry (e.g. 'S' or 'E,')."""
    if x0 < COL_EP_MIN:
        return False
    token = text.strip().rstrip(",")
    return len(token) == 1 and token in ELECTION_LETTERS


def _election_rows(words) -> list[dict]:
    """Group election-code words into ordered rows: [{y, code}]."""
    ec_words = [
        (y0, x0, text)
        for (x0, y0, x1, y1, text, *_ ) in words
        if _is_election_word(text, x0)
    ]
    ec_words.sort(key=lambda w: (w[0], w[1]))

    rows: list[dict] = []
    for y0, x0, text in ec_words:
        if rows and abs(y0 - rows[-1]["_y_first"]) <= ROW_Y_TOL:
            rows[-1]["parts"].append((x0, text))
        else:
            rows.append({"_y_first": y0, "parts": [(x0, text)]})

    out = []
    for r in rows:
        parts = sorted(r["parts"], key=lambda p: p[0])
        code = _clean(" ".join(t for _, t in parts))
        out.append({"y": r["_y_first"], "code": code})
    out.sort(key=lambda r: r["y"])
    return out


def _footer_ys(words) -> set[float]:
    """Return the rounded y of any boilerplate footer line (© / 'Page x of y')."""
    lines: dict[float, list[str]] = defaultdict(list)
    for x0, y0, x1, y1, text, *_ in words:
        lines[round(y0, 1)].append(text)
    ys = set()
    for y, toks in lines.items():
        line = " ".join(toks)
        if "\u00a9" in line or _FOOTER_RE.search(line):
            ys.add(y)
    return ys


def _extract_page(page) -> list[dict]:
    """Return ordered record dicts for one page."""
    words = page.get_text("words")  # (x0, y0, x1, y1, text, block, line, wno)
    ec_rows = _election_rows(words)
    if not ec_rows:
        return []

    ec_y = [r["y"] for r in ec_rows]
    first_y = ec_y[0]
    footer_ys = _footer_ys(words)
    text_words: list[list[tuple]] = [[] for _ in ec_rows]
    code_words: list[list[tuple]] = [[] for _ in ec_rows]

    for x0, y0, x1, y1, text, *_ in words:
        if _is_election_word(text, x0):
            continue
        if x0 >= COL_EP_MIN:
            continue  # stray in the election column but not a valid letter
        if round(y0, 1) in footer_ys:
            continue  # page footer boilerplate
        if y0 < first_y - HEADER_PAD:
            continue  # column header / title above the first data row
        # The code and election letter are vertically centered within each
        # record, so assign every word to the nearest election-code row.
        idx = min(range(len(ec_y)), key=lambda i: abs(ec_y[i] - y0))
        if x0 >= COL_CODE_MIN:
            code_words[idx].append((y0, x0, text))
        else:
            text_words[idx].append((y0, x0, text))

    records = []
    for i, row in enumerate(ec_rows):
        tw = sorted(text_words[i], key=lambda w: (round(w[0], 1), w[1]))
        cw = sorted(code_words[i], key=lambda w: (round(w[0], 1), w[1]))
        attestation = _clean(" ".join(t for _, _, t in tw))
        code = _clean(" ".join(t for _, _, t in cw))
        if not attestation and not code:
            continue
        records.append(
            {
                "attestation": attestation,
                "attestation_code": code,
                "election_period_code": row["code"],
                "oec": "[OEC]" in attestation,
                "route_to_snp": "*" in code,
            }
        )
    return records


def _extract_meta(doc) -> dict:
    """Pull the title, last-update, purpose text, and SNP routing note."""
    page0_text = doc[0].get_text()
    collapsed = _clean(page0_text)

    last_update = ""
    m = re.search(r"Last Update:\s*([0-9./]+)", collapsed)
    if m:
        last_update = m.group(1).strip(" .")

    purpose = ""
    m = re.search(
        r"(Use this guide to reference.*?Training Hub\.)", collapsed, re.IGNORECASE
    )
    if m:
        purpose = _clean(m.group(1))

    snp_note = ""
    m = re.search(r"(\*Denotes to route.*?(?:NW|N\.W)\.)", collapsed, re.IGNORECASE)
    if m:
        snp_note = _clean(m.group(1))

    return {
        "title": "Attestation Quick Guide",
        "last_update": last_update,
        "purpose": purpose,
        "snp_routing_note": snp_note,
        "columns": {
            "attestation": "The exact member statement / attestation wording.",
            "attestation_code": "The code entered in EEViewer for that attestation.",
            "election_period_code": "The Medicare election period code that applies.",
        },
        "markers": {
            "oec": "True when the source attestation is tagged '[OEC]'; the tag is "
            "preserved verbatim in the 'attestation' text.",
            "route_to_snp": "True when the attestation code carries a trailing '*'. "
            "Per the guide, route the enrollment form to SNP unless the member is "
            "in Big Island, Northern CO, or NW.",
        },
        "fallback": "If the needed SEP code is not listed here, check the SEP "
        "Reason Code Matrix in the Training Hub.",
    }


def extract(path: str) -> dict:
    doc = pymupdf.open(path)
    records: list[dict] = []
    for page in doc:
        records.extend(_extract_page(page))
    meta = _extract_meta(doc)
    doc.close()
    return {"meta": meta, "attestations": records}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert the Attestation Quick Guide PDF into AI-readable JSON."
    )
    parser.add_argument(
        "pdf",
        nargs="?",
        default="Attestation Quick Guide.pdf",
        help="Path to the Attestation Quick Guide PDF "
        "(default: 'Attestation Quick Guide.pdf').",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="Attestation_Quick_Guide.json",
        help="Output JSON path (default: Attestation_Quick_Guide.json). "
        "Use '-' for stdout.",
    )
    parser.add_argument("--indent", type=int, default=2, help="JSON indent (default: 2).")
    args = parser.parse_args(argv)

    data = extract(args.pdf)
    payload = json.dumps(data, indent=args.indent, ensure_ascii=False)

    if args.output == "-":
        sys.stdout.write(payload + "\n")
    else:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(payload + "\n")

    print(
        f"Extracted {len(data['attestations'])} attestations "
        f"(last update {data['meta']['last_update'] or 'unknown'}).",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

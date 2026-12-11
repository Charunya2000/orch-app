"""
Convert loosely-formatted Medicare contract data into CSV.

Input records look like either of these two shapes (mixed freely):

    H9411
    National
    PACE 01/01/2025

    H5272 Local CCP 01/01/2026

Each logical record is: a contract id (letter + 4 digits, e.g. H9411 / R6694),
a plan type (e.g. "National PACE", "Local CCP", "Regional CCP"), and an
effective date (MM/DD/YYYY). Records may be split across several lines or sit
on a single line, so the parser works on the whitespace-separated token stream
rather than on line boundaries.

Usage:
    python contract_to_csv.py input.txt > output.csv
    python contract_to_csv.py input.txt -o output.csv
    Get-Content input.txt | python contract_to_csv.py > output.csv
"""

import argparse
import csv
import json
import re
import sys

# A contract id: one letter followed by exactly four digits (H9411, R6694).
ID_RE = re.compile(r"^[A-Za-z]\d{4}$")
# An effective date: MM/DD/YYYY.
DATE_RE = re.compile(r"^\d{2}/\d{2}/\d{4}$")


def parse_records(text: str):
    """Yield (contract_id, plan_type, date) tuples from the raw text.

    The text is flattened to a single stream of tokens. A new record starts at
    each contract id; every token between that id and the trailing date is the
    plan type; the date closes the record.
    """
    tokens = text.split()
    records = []

    current_id = None
    type_parts = []

    for tok in tokens:
        if ID_RE.match(tok):
            # Starting a new record; the previous one should already be closed
            # by its date. If not, skip the incomplete leftover.
            current_id = tok
            type_parts = []
        elif DATE_RE.match(tok):
            if current_id is not None:
                records.append((current_id, " ".join(type_parts), tok))
            current_id = None
            type_parts = []
        else:
            if current_id is not None:
                type_parts.append(tok)

    return records


def main():
    parser = argparse.ArgumentParser(
        description="Convert loosely-formatted contract data into CSV."
    )
    parser.add_argument(
        "input",
        nargs="?",
        help="Input text file. Reads from stdin if omitted.",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Output CSV file. Writes to stdout if omitted.",
    )
    parser.add_argument(
        "--no-header",
        action="store_true",
        help="Omit the header row (CSV output only).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output JSON (a list of record objects) instead of CSV.",
    )
    args = parser.parse_args()

    if args.input:
        with open(args.input, "r", encoding="utf-8") as fh:
            text = fh.read()
    else:
        text = sys.stdin.read()

    records = parse_records(text)

    out = open(args.output, "w", newline="", encoding="utf-8") if args.output else sys.stdout
    try:
        if args.json:
            payload = [
                {
                    "Contract Number": contract_id,
                    "Organization Type": plan_type,
                    "Contract Effective Date": date,
                }
                for contract_id, plan_type, date in records
            ]
            json.dump(payload, out, indent=2)
            out.write("\n")
        else:
            writer = csv.writer(out)
            if not args.no_header:
                writer.writerow(
                    ["Contract Number", "Organization Type", "Contract Effective Date"]
                )
            writer.writerows(records)
    finally:
        if args.output:
            out.close()

    print(f"Parsed {len(records)} records.", file=sys.stderr)


if __name__ == "__main__":
    main()

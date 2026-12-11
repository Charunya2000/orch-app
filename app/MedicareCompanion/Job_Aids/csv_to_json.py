"""
Convert a column-oriented CSV (e.g. the Election Period Hierarchy job aid)
into a JSON array for model readability.

Each CSV row becomes one JSON object keyed by the header row, so a file like:

    Tier,Election Period,Tier Notes,...
    1,"IEP for Part D ...","...",...

becomes:

    [
      { "Tier": "1", "Election Period": "IEP for Part D ...", ... },
      ...
    ]

Multi-line quoted cells are handled by the csv module. Cell whitespace is
tidied by default (internal runs of spaces/newlines collapsed to a single
space and the value trimmed) so the JSON reads cleanly for a model; pass
--raw to keep the original cell text verbatim.

Usage:
    python csv_to_json.py input.csv > output.json
    python csv_to_json.py input.csv -o output.json
    python csv_to_json.py input.csv --raw -o output.json
"""

import argparse
import csv
import json
import re
import sys

_WS_RE = re.compile(r"\s+")


def _clean(value: str) -> str:
    """Collapse internal whitespace/newlines to single spaces and trim."""
    if value is None:
        return ""
    return _WS_RE.sub(" ", value).strip()


def _read_text(path: str, encoding: str | None) -> str:
    """Read a CSV file, tolerating common Windows encodings.

    Job-aid exports are frequently saved as Windows-1252 (curly quotes and
    apostrophes as bytes like 0x92), which is not valid UTF-8. When no explicit
    encoding is given, utf-8-sig is tried first and cp1252 is used as a fallback.
    """
    encodings = [encoding] if encoding else ["utf-8-sig", "cp1252"]
    last_err = None
    for enc in encodings:
        try:
            with open(path, "r", encoding=enc, newline="") as fh:
                return fh.read()
        except UnicodeDecodeError as e:
            last_err = e
    raise last_err


def csv_to_records(text: str, clean: bool = True):
    """Parse CSV text into a list of dicts keyed by the header row."""
    reader = csv.DictReader(text.splitlines())
    records = []
    for row in reader:
        record = {}
        for key, val in row.items():
            if key is None:
                # Extra columns beyond the header land under a None key; skip.
                continue
            header = key.strip() if key else key
            record[header] = _clean(val) if clean else (val if val is not None else "")
        records.append(record)
    return records


def main():
    parser = argparse.ArgumentParser(
        description="Convert a column CSV into a JSON array of row objects."
    )
    parser.add_argument(
        "input",
        nargs="?",
        help="Input CSV file. Reads from stdin if omitted.",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Output JSON file. Writes to stdout if omitted.",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="Keep original cell text verbatim (do not collapse whitespace).",
    )
    parser.add_argument(
        "--indent",
        type=int,
        default=2,
        help="JSON indent width (default: 2).",
    )
    parser.add_argument(
        "--encoding",
        help="Force a specific input encoding (e.g. utf-8, cp1252). "
        "By default utf-8-sig is tried first, then cp1252.",
    )
    args = parser.parse_args()

    if args.input:
        text = _read_text(args.input, args.encoding)
    else:
        text = sys.stdin.read()

    records = csv_to_records(text, clean=not args.raw)
    payload = json.dumps(records, indent=args.indent, ensure_ascii=False)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(payload)
    else:
        sys.stdout.write(payload + "\n")

    print(f"Converted {len(records)} rows.", file=sys.stderr)


if __name__ == "__main__":
    main()

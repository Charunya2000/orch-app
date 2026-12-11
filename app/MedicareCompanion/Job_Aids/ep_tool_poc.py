"""
Election Period Tool — Option B proof-of-concept (standalone)
─────────────────────────────────────────────────────────────
Recalculates the "Election Period Tool v62" Excel workbook entirely in Python
using the `formulas` library (no Excel install, no VBA, no COM — safe to run on
a server). It writes the H-column inputs (plus L13), recalculates the native
formula cascade, and reads back the 4-row output table.

This is intentionally standalone so the input/output contract can be tested in
isolation BEFORE wiring it into Medicare Companion. The sample values below
reproduce the workbook's shipped example and should print:

    2026-08-01 | IEP
    2026-09-01 | SEP needed
    2026-10-01 | SEP needed
    2026-11-01 | Out of Election Period

Later, `member_data` from the DB query will supply these values instead of the
hard-coded SAMPLE_INPUTS.

Cell mapping (label → cell), confirmed against the workbook XML
──────────────────────────────────────────────────────────────
Inputs (H-column; L13 is the merged L13:M13 cell):
    dob                         H4
    part_a                      H6
    part_b                      H7
    part_d                      H8
    kp_receipt_date             H10
    effective_date              H11
    group_stamp_date            H12   (may be blank)
    active_on_part_d_per_marx   H13   ("Yes"/"No")
    enroll_part_d               H15   ("Yes"/"No")
    group_sep                   H17   ("Yes"/"No")
    eff_date_part_d_per_marx    L13

Outputs (merged JK/L cells → anchors J/L, rows 6-9):
    J6/L6 , J7/L7 , J8/L8 , J9/L9   →  (elected effective date, election-period result)

Run:
    python "ep_tool_poc.py"
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from typing import Optional, Union

import formulas

# ── Workbook location & identity ─────────────────────────────────────────────
# The `formulas` engine keys every cell as "'[<filename>]<SHEET>'!<cell>", where
# the sheet name is upper-cased. Keep the filename in sync if the workbook is
# renamed/versioned.
_HERE = os.path.dirname(os.path.abspath(__file__))
WORKBOOK_FILENAME = "Election Period Tool v62 - Copy.xlsm"
WORKBOOK_PATH = os.path.join(_HERE, WORKBOOK_FILENAME)
SHEET_NAME = "ELECTION PERIOD TOOL"

# Excel's 1900 date system epoch (accounts for the historical 1900 leap-year
# quirk by anchoring at 1899-12-30, which is what Excel serials count from).
_EXCEL_EPOCH = dt.date(1899, 12, 30)

# ── Field → cell map ─────────────────────────────────────────────────────────
# "date" fields are written as Excel serial numbers; "text" fields as-is.
DATE_FIELDS = {
    "dob": "H4",
    "part_a": "H6",
    "part_b": "H7",
    "part_d": "H8",
    "kp_receipt_date": "H10",
    "effective_date": "H11",
    "group_stamp_date": "H12",
    "eff_date_part_d_per_marx": "L13",
}
TEXT_FIELDS = {
    "active_on_part_d_per_marx": "H13",
    "enroll_part_d": "H15",
    "group_sep": "H17",
}

# Output anchors (merged cells resolve to their top-left anchor).
# For now only the FIRST output row (J6/L6) is read; rows 7-9 are ignored.
OUTPUT_ROWS = (6,)

# ── Sample inputs (the workbook's shipped example) ───────────────────────────
SAMPLE_INPUTS = {
    "dob": "4/5/1961",
    "part_a": "4/1/2026",
    "part_b": "4/1/2026",
    "part_d": "4/1/2026",
    "kp_receipt_date": "7/22/2026",
    "effective_date": "8/1/2026",
    "group_stamp_date": "",            # blank in the example
    "active_on_part_d_per_marx": "No",
    "enroll_part_d": "Yes",
    "group_sep": "No",
    "eff_date_part_d_per_marx": "8/1/2026",
}


# ── Date helpers ─────────────────────────────────────────────────────────────

def _parse_date(value: Union[str, dt.date, dt.datetime, None]) -> Optional[dt.date]:
    """Parse a date input. Blank/None → None. Accepts date/datetime or a string
    in M/D/YYYY, YYYY-MM-DD, MM/DD/YY, or ISO datetime (with time) form.

    Member data from the Oracle queries arrives as stringified datetimes such as
    "2026-04-01 00:00:00", so those are accepted too."""
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    s = str(value).strip()
    if not s:
        return None
    for fmt in (
        "%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%m-%d-%Y",
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%m/%d/%Y %H:%M:%S",
    ):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date format: {value!r}")


def _to_serial(d: dt.date) -> int:
    """Convert a date to an Excel 1900-system serial number."""
    return (d - _EXCEL_EPOCH).days


def _from_serial(value) -> Optional[dt.date]:
    """Convert an Excel serial number back to a date (best effort)."""
    try:
        return _EXCEL_EPOCH + dt.timedelta(days=int(round(float(value))))
    except (TypeError, ValueError):
        return None


# ── Engine plumbing ──────────────────────────────────────────────────────────

def _cell_key(cell: str) -> str:
    """Build the fully-qualified `formulas` key for a cell on the tool sheet."""
    return f"'[{WORKBOOK_FILENAME}]{SHEET_NAME}'!{cell}"


def _read(sol, cell: str):
    """Read a scalar value out of a `formulas` solution for a single cell."""
    v = sol[_cell_key(cell)]
    try:
        return v.value[0, 0]
    except Exception:
        return v


def run_election_period_tool(inputs: dict) -> list[dict]:
    """
    Feed `inputs` (logical field names → values) into the workbook, recalculate,
    and return the 4-row output table.

    Returns a list of dicts, one per output row:
        {"row", "effective_date" (ISO or None), "effective_date_serial",
         "result"}
    """
    # Build the engine input map: dates → serials, text → passthrough, blanks → "".
    engine_inputs: dict[str, object] = {}
    for field, cell in DATE_FIELDS.items():
        d = _parse_date(inputs.get(field))
        engine_inputs[_cell_key(cell)] = "" if d is None else _to_serial(d)
    for field, cell in TEXT_FIELDS.items():
        val = inputs.get(field)
        engine_inputs[_cell_key(cell)] = "" if val is None else str(val).strip()

    output_cells = [f"J{r}" for r in OUTPUT_ROWS] + [f"L{r}" for r in OUTPUT_ROWS]

    xl = formulas.ExcelModel().loads(WORKBOOK_PATH).finish()
    sol = xl.calculate(
        inputs=engine_inputs,
        outputs=[_cell_key(c) for c in output_cells],
    )

    rows: list[dict] = []
    for r in OUTPUT_ROWS:
        raw_date = _read(sol, f"J{r}")
        d = _from_serial(raw_date)
        rows.append(
            {
                "row": r,
                "effective_date": d.isoformat() if d else None,
                "effective_date_serial": raw_date,
                "result": _read(sol, f"L{r}"),
            }
        )
    return rows


# ── CLI ──────────────────────────────────────────────────────────────────────

def _print_table(rows: list[dict]) -> None:
    print(f"{'Effective Date':<16} | Election Period")
    print(f"{'-'*16}-+-{'-'*24}")
    for row in rows:
        date_str = row["effective_date"] or "(none)"
        print(f"{date_str:<16} | {row['result']}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Recalculate the Election Period Tool workbook in Python."
    )
    parser.add_argument(
        "--inputs",
        metavar="JSON",
        help="JSON object of field→value overrides (defaults to the sample).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the result rows as JSON instead of a table.",
    )
    args = parser.parse_args()

    inputs = dict(SAMPLE_INPUTS)
    if args.inputs:
        inputs.update(json.loads(args.inputs))

    if not os.path.exists(WORKBOOK_PATH):
        raise SystemExit(f"Workbook not found: {WORKBOOK_PATH}")

    rows = run_election_period_tool(inputs)

    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print("\nInputs:")
        for k, v in inputs.items():
            print(f"  {k:<28} {v!r}")
        print("\nOutput:")
        _print_table(rows)


if __name__ == "__main__":
    main()

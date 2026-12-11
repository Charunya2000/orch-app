"""
Part D Enrollment / Product Lookup
───────────────────────────────────
Determines whether a member's plan includes Part D, and what product the
member is (or should be) enrolled in.

Primary source: the member's OWN record (PEP side, NOT the MP/HCFA side)
──────────────────────────────────────────────────────────────────────────
    * `pep_application_data_coverage_type`          — e.g. ABD / BD / D / AB / B
                                                        (same format as the legacy
                                                        PBP reference table's col H)
    * `pep_application_data_plan_name_option1`      — the member's Option 1 plan name
    * `pep_application_data_product_name_option1`   — the member's Option 1 product
                                                        name (the human-readable
                                                        name surfaced to the user)
    * `pep_application_data_product_type_option1`   — always populated; the product
                                                        type (Medicare Advantage or
                                                        Advantage Plus) for Option 1
    * `pep_application_data_plan_name_option2`      — the Option 2 plan name; ONLY
                                                        populated when this contract
                                                        + PBP has a SECOND valid option
    * `pep_application_data_product_name_option2`   — the Option 2 product name; ONLY
                                                        populated when this contract
                                                        + PBP has a SECOND valid option
    * `pep_application_data_product_type_option2`   — the Option 2 product type; ONLY
                                                        populated when this contract
                                                        + PBP is offered as both
                                                        Medicare Advantage AND
                                                        Advantage Plus

    Option 1 fields only correlate with each other, and Option 2 fields only
    correlate with each other — never mix an Option 1 value with an Option 2
    value. The product name (NOT the plan name) is what gets surfaced to the
    user, rendered as "Option N: <product name> (<product type>)".

These come from the PEP query (sc_base.PACKAGE_LIBRARY, joined via the
member's PEP contract_number + pbp_id) and are used DIRECTLY whenever
populated. The equivalent MP/HCFA-side fields are NOT used here (they were
the wrong source; PEP is authoritative for product/coverage-type).

Two valid product options (Advantage vs Advantage Plus)
──────────────────────────────────────────────────────── 
When the Option 2 fields are populated, this contract + PBP is offered as
BOTH Medicare Advantage and Advantage Plus — which one actually applies
depends on what the member selected during enrollment, which this data does
NOT tell us. `lookup_pbp_row()` / `build_product_lookup_block()` surface BOTH
options (as "Option N: <product name> (<product type>)") with status
"ambiguous_product_type" instead of guessing. (Part D enrollment itself is
unaffected — `compute_part_d_enrolled()` still answers from the single
`coverage_type` field, which applies regardless of which of the two product
options the member chose.)

PBP(PBP).csv fallback — TEMPORARILY DEPRECATED
────────────────────────────────────────────────────────
The PEP fields above are expected to carry enough information on their own to
determine Part D enrollment and the product to enroll a member in. The
PBP(PBP).csv reference-table lookup below is a now-unused fallback — its data
has proven insufficient, so it is temporarily disabled via
`_PBP_TABLE_FALLBACK_ENABLED`. The lookup functions (`_load_table`,
`_load_full_table`, `resolve_contract_and_pbp`) are left in place, unused,
so the fallback can be re-enabled later without having to rebuild it. While
disabled, a blank PEP coverage type / product name returns "Unknown" / status
"pep_data_insufficient" instead of falling through to the CSV table.

Source table (kept for when the fallback is re-enabled)
────────────────────────────────────────────────────────
`Job Aids/PBP(PBP).csv`. Relevant columns:
    * Col C  "CONTRACT"       — the CMS contract number (e.g. H0524)
    * Col D  "PBP"            — the Plan Benefit Package id (3-digit, e.g. 003)
    * Col H  "COVERAGE TYPE"  — e.g. ABD / BD / D / AB / B
    * "MBE PRODUCT NAME"      — the human-readable product name

Part D rule (col H / coverage_type — same format)
─────────────────────────────────────────────────
If the coverage type ENDS WITH the letter "D" ("ABD", "BD", "D") the plan
INCLUDES Part D → "Yes". Otherwise ("AB", "B") it is a non-D / Part C only
plan → "No".

This module exposes `compute_part_d_enrolled(member_data)` and
`lookup_pbp_row(member_data)` / `build_product_lookup_block(member_data)`,
each returning a result dict with a `source` field ("member_data",
"pep_data", or "pbp_table") recording which path actually produced the
answer.
"""

from __future__ import annotations

import csv
import io
import logging
import os

logger = logging.getLogger(__name__)

# ── Source table location (unused while the fallback is disabled) ───────────
_HERE = os.path.dirname(os.path.abspath(__file__))
_PBP_CSV_PATH = os.path.join(_HERE, "Job_Aids", "PBP(PBP).csv")

# Column indices (0-based) in PBP(PBP).csv.
_COL_CONTRACT = 2   # Col C
_COL_PBP = 3        # Col D
_COL_COVERAGE = 7   # Col H

# Temporarily disables the PBP(PBP).csv fallback in compute_part_d_enrolled()
# and lookup_pbp_row() — see module docstring. Flip back to True to
# re-enable the CSV-table fallback path.
_PBP_TABLE_FALLBACK_ENABLED = False

# ── Member-data keys the contract / PBP may live under (fallback path only) ──
_CONTRACT_KEYS = ("mp_contract_number", "pep_application_data_contract_number")
_PBP_KEYS = ("mp_pbp_id", "pep_application_data_pbp_id")

# ── Member-data keys for the PEP-side product/coverage fields ────────────────
# Option 1 and Option 2 each form a self-contained triple (plan name, product
# name, product type). Option 2 is populated ONLY when the contract + PBP is
# offered as more than one product option. Option 1 fields must never be mixed
# with Option 2 fields. The PRODUCT name is what is surfaced to the user.
_PEP_PLAN_NAME_OPTION1_KEY = "pep_application_data_plan_name_option1"
_PEP_PLAN_NAME_OPTION2_KEY = "pep_application_data_plan_name_option2"
_PEP_PRODUCT_NAME_OPTION1_KEY = "pep_application_data_product_name_option1"
_PEP_PRODUCT_NAME_OPTION2_KEY = "pep_application_data_product_name_option2"
_PEP_PRODUCT_TYPE_OPTION1_KEY = "pep_application_data_product_type_option1"
_PEP_PRODUCT_TYPE_OPTION2_KEY = "pep_application_data_product_type_option2"
_PEP_COVERAGE_TYPE_KEY = "pep_application_data_coverage_type"

# Process-wide cache of the parsed table: {(contract, pbp): coverage_type}.
_TABLE_CACHE: dict | None = None

# Process-wide cache of the parsed table keeping the FULL row:
# {(contract, pbp): {csv_header_name: cell_value}}.
_FULL_TABLE_CACHE: dict | None = None

# The column that carries the human-readable product name.
_COL_PRODUCT_NAME = "MBE PRODUCT NAME"

# Substrings that, when present in the raw question, mark it as a product
# lookup question (e.g. "what product should this member enroll in?").
_PRODUCT_QUESTION_TRIGGERS = ("product",)


# ── Normalization helpers ────────────────────────────────────────────────────

def _norm_contract(value) -> str:
    """Uppercase, trimmed contract number ("" when blank/None)."""
    if value is None:
        return ""
    return str(value).strip().upper()


def _norm_pbp(value) -> str:
    """Normalize a PBP id to the table's 3-digit zero-filled form.

    Member data may carry the PBP as "3", "03", "003", or an integer; the table
    stores it zero-padded to 3 digits ("003"). Non-numeric values are only
    trimmed/upper-cased so nothing is silently dropped.
    """
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    if s.isdigit():
        return s.zfill(3)
    return s.upper()


def _coverage_is_part_d(coverage: str) -> bool:
    """True when the coverage type ends with 'D' (ABD / BD / D)."""
    return coverage.strip().upper().endswith("D")


# ── Product-question detection ───────────────────────────────────────────────

def is_product_question(prompt: str) -> tuple[bool, str | None]:
    """Return (matched, trigger) if the raw prompt is asking about a product."""
    text = (prompt or "").lower()
    for trigger in _PRODUCT_QUESTION_TRIGGERS:
        if trigger in text:
            return True, trigger
    return False, None


# ── Table loading ────────────────────────────────────────────────────────────

def _load_table() -> dict:
    """Parse PBP(PBP).csv into {(contract, pbp): coverage_type}, cached.

    Blank spacer rows (no contract / pbp / coverage) are skipped. If the same
    (contract, pbp) appears on multiple rows (e.g. base and "w/AP" variants),
    the first row carrying a non-blank coverage type wins; they agree in the
    source data.
    """
    global _TABLE_CACHE
    if _TABLE_CACHE is not None:
        return _TABLE_CACHE

    table: dict[tuple[str, str], str] = {}
    try:
        with open(_PBP_CSV_PATH, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
    except FileNotFoundError:
        logger.warning("part_d_lookup: PBP table not found at %s", _PBP_CSV_PATH)
        _TABLE_CACHE = table
        return table

    reader = csv.reader(io.StringIO(text))
    next(reader, None)  # skip header
    for row in reader:
        if len(row) <= _COL_COVERAGE:
            continue
        contract = _norm_contract(row[_COL_CONTRACT])
        pbp = _norm_pbp(row[_COL_PBP])
        coverage = row[_COL_COVERAGE].strip().upper()
        if not contract or not pbp or not coverage:
            continue
        table.setdefault((contract, pbp), coverage)

    _TABLE_CACHE = table
    return table


def _load_full_table() -> dict:
    """Parse PBP(PBP).csv into {(contract, pbp): {header: cell_value}}, cached.

    Unlike `_load_table` (which only keeps the coverage type), this keeps the
    ENTIRE row so callers can surface any column — in particular the product
    name (col "MBE PRODUCT NAME") — for a matched contract + PBP. Same
    first-row-wins / blank-row-skip rules as `_load_table`.
    """
    global _FULL_TABLE_CACHE
    if _FULL_TABLE_CACHE is not None:
        return _FULL_TABLE_CACHE

    table: dict[tuple[str, str], dict] = {}
    try:
        with open(_PBP_CSV_PATH, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
    except FileNotFoundError:
        logger.warning("part_d_lookup: PBP table not found at %s", _PBP_CSV_PATH)
        _FULL_TABLE_CACHE = table
        return table

    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        contract = _norm_contract(row.get("CONTRACT"))
        pbp = _norm_pbp(row.get("PBP"))
        coverage = (row.get("COVERAGE TYPE") or "").strip().upper()
        if not contract or not pbp or not coverage:
            continue
        table.setdefault((contract, pbp), dict(row))

    _FULL_TABLE_CACHE = table
    return table


# ── Input resolution ─────────────────────────────────────────────────────────

def _first_populated(member_data: dict, keys) -> tuple[str, str | None]:
    """Return (value, source_key) for the first populated key, else ("", None)."""
    for key in keys:
        raw = member_data.get(key)
        if raw is not None and str(raw).strip() != "":
            return str(raw).strip(), key
    return "", None


def resolve_contract_and_pbp(member_data: dict) -> dict:
    """Pull the contract and PBP from the member data (MP or PEP side).

    Returns a dict with the normalized values, their source keys, and a
    `complete` flag (True only when BOTH a contract and a PBP are present).
    """
    member_data = member_data or {}
    contract_raw, contract_src = _first_populated(member_data, _CONTRACT_KEYS)
    pbp_raw, pbp_src = _first_populated(member_data, _PBP_KEYS)
    contract = _norm_contract(contract_raw)
    pbp = _norm_pbp(pbp_raw)
    return {
        "contract_number": contract or None,
        "contract_source": contract_src,
        "pbp": pbp or None,
        "pbp_source": pbp_src,
        "complete": bool(contract and pbp),
    }


# ── Public API ───────────────────────────────────────────────────────────────

def compute_part_d_enrolled(member_data: dict) -> dict:
    """
    Decide whether the member's plan includes Part D.

    Source: `pep_application_data_coverage_type` on the member's own PEP
    record — used directly (no table lookup) whenever it's populated, since
    it's already in the exact same format as the legacy reference table's
    coverage-type column (e.g. "ABD").

    NOTE: the PBP(PBP).csv reference-table fallback is temporarily disabled
    (see `_PBP_TABLE_FALLBACK_ENABLED` in the module docstring) — PEP's own
    fields are expected to be sufficient on their own. When the PEP coverage
    type is blank, this returns "Unknown" / status "pep_data_insufficient"
    instead of falling through to the CSV table.

    Returns:
        {
          "part_d_enrolled": "Yes" | "No" | "Unknown",
          "status": "matched" | "pep_data_insufficient" | "missing_inputs"
                    | "not_found" | "table_unavailable",
          "source": "member_data" | "pep_data" | "pbp_table",
          "contract_number": <str|None>,   # only populated on the pbp_table path
          "pbp": <str|None>,                # only populated on the pbp_table path
          "contract_source": <member-data key or None>,
          "pbp_source": <member-data key or None>,
          "coverage_type": <str|None>,
        }
    """
    member_data = member_data or {}

    coverage_raw = member_data.get(_PEP_COVERAGE_TYPE_KEY)
    coverage = str(coverage_raw).strip().upper() if coverage_raw is not None else ""
    if coverage:
        return {
            "part_d_enrolled": "Yes" if _coverage_is_part_d(coverage) else "No",
            "status": "matched",
            "source": "member_data",
            "contract_number": None,
            "pbp": None,
            "contract_source": None,
            "pbp_source": None,
            "coverage_type": coverage,
        }

    if not _PBP_TABLE_FALLBACK_ENABLED:
        return {
            "part_d_enrolled": "Unknown",
            "status": "pep_data_insufficient",
            "source": "pep_data",
            "contract_number": None,
            "pbp": None,
            "contract_source": None,
            "pbp_source": None,
            "coverage_type": None,
        }

    # ── Fallback: PBP(PBP).csv lookup by contract + PBP (currently disabled) ──
    resolved = resolve_contract_and_pbp(member_data)
    result = {
        "part_d_enrolled": "Unknown",
        "status": "missing_inputs",
        "source": "pbp_table",
        "contract_number": resolved["contract_number"],
        "pbp": resolved["pbp"],
        "contract_source": resolved["contract_source"],
        "pbp_source": resolved["pbp_source"],
        "coverage_type": None,
    }

    if not resolved["complete"]:
        return result

    table = _load_table()
    if not table:
        result["status"] = "table_unavailable"
        return result

    coverage = table.get((resolved["contract_number"], resolved["pbp"]))
    if coverage is None:
        result["status"] = "not_found"
        return result

    result["coverage_type"] = coverage
    result["status"] = "matched"
    result["part_d_enrolled"] = "Yes" if _coverage_is_part_d(coverage) else "No"
    return result


# ── Product (full-row) lookup ────────────────────────────────────────────────

def lookup_pbp_row(member_data: dict) -> dict:
    """
    Resolve the member's product(s) for a "what product should they enroll in"
    question.

    Source: the member's own PEP record. Each option is a self-contained triple
    (plan name, product name, product type). Option 1 is the primary option;
    Option 2 is populated ONLY when this contract + PBP is offered as BOTH
    Medicare Advantage and Advantage Plus. Option 1 fields are never mixed with
    Option 2 fields.

    When BOTH options are populated, which one the member actually selected
    during enrollment isn't something this data tells us (that's an AAR PEP
    lookup, not an AI inference), so the status is "ambiguous_product_type" and
    both options are returned for the model to present plainly.

    NOTE: the PBP(PBP).csv reference-table fallback is temporarily disabled
    (see `_PBP_TABLE_FALLBACK_ENABLED` in the module docstring) — PEP's own
    fields are expected to be sufficient on their own. When no option has a
    product name, this returns status "pep_data_insufficient" instead of
    falling through to the CSV table.

    Returns:
        {
          "status": "matched" | "ambiguous_product_type" | "pep_data_insufficient"
                    | "missing_inputs" | "not_found" | "table_unavailable",
          "source": "member_data" | "pep_data" | "pbp_table",
          "contract_number": <str|None>,   # only populated on the pbp_table path
          "pbp": <str|None>,                # only populated on the pbp_table path
          "options": [                      # one entry per populated option
              {"plan_name": <str|None>, "product_name": <str>, "product_type": <str|None>},
              ...
          ],
          "product_name": <str|None>,       # Option 1's product name (convenience)
          "product_type": <str|None>,       # Option 1's product type (convenience)
          "row": <dict of CSV column name -> value> | None,   # only on the pbp_table path
        }
    """
    member_data = member_data or {}

    def _clean(key):
        return (member_data.get(key) or "").strip() or None

    # Build each option strictly from its OWN fields — never mix option 1 and
    # option 2. An option is considered present when it has a product name.
    options = []
    opt1_product = _clean(_PEP_PRODUCT_NAME_OPTION1_KEY)
    if opt1_product:
        options.append({
            "plan_name": _clean(_PEP_PLAN_NAME_OPTION1_KEY),
            "product_name": opt1_product,
            "product_type": _clean(_PEP_PRODUCT_TYPE_OPTION1_KEY),
        })
    opt2_product = _clean(_PEP_PRODUCT_NAME_OPTION2_KEY)
    if opt2_product:
        options.append({
            "plan_name": _clean(_PEP_PLAN_NAME_OPTION2_KEY),
            "product_name": opt2_product,
            "product_type": _clean(_PEP_PRODUCT_TYPE_OPTION2_KEY),
        })

    if options:
        return {
            "status": "ambiguous_product_type" if len(options) > 1 else "matched",
            "source": "member_data",
            "contract_number": None,
            "pbp": None,
            "options": options,
            "product_name": options[0]["product_name"],
            "product_type": options[0]["product_type"],
            "row": None,
        }

    if not _PBP_TABLE_FALLBACK_ENABLED:
        return {
            "status": "pep_data_insufficient",
            "source": "pep_data",
            "contract_number": None,
            "pbp": None,
            "options": [],
            "product_name": None,
            "product_type": None,
            "row": None,
        }

    # ── Fallback: PBP(PBP).csv lookup by contract + PBP (currently disabled) ──
    resolved = resolve_contract_and_pbp(member_data)
    result = {
        "status": "missing_inputs",
        "source": "pbp_table",
        "contract_number": resolved["contract_number"],
        "pbp": resolved["pbp"],
        "options": [],
        "product_name": None,
        "product_type": None,
        "row": None,
    }

    if not resolved["complete"]:
        return result

    table = _load_full_table()
    if not table:
        result["status"] = "table_unavailable"
        return result

    row = table.get((resolved["contract_number"], resolved["pbp"]))
    if row is None:
        result["status"] = "not_found"
        return result

    result["row"] = row
    result["product_name"] = (row.get(_COL_PRODUCT_NAME) or "").strip() or None
    result["status"] = "matched"
    return result


def build_product_lookup_block(member_data: dict) -> tuple[str, dict]:
    """
    Build the `<pbp_product_lookup>` context block for a product question.

    Returns (block, audit). `block` is "" whenever no match is found (PEP
    data insufficient, plan not in table, or table unavailable) — callers
    should skip adding anything to the prompt in that case, per the "don't
    append anything here if a match isn't found" requirement. When the
    product type is ambiguous (this contract + PBP offers both Medicare
    Advantage and Advantage Plus), the block still renders — it plainly
    states both options and notes that confirming which one the member chose
    is a quick PEP lookup. `audit` always carries the full lookup result for
    debug logging regardless of outcome.
    """
    audit = lookup_pbp_row(member_data)

    if audit["status"] not in ("matched", "ambiguous_product_type"):
        return "", audit

    # member_data path: render each populated option as its own line in the
    # exact "Option N: <product name> (<product type>)" shape. The PRODUCT name
    # (not the plan name) is what's surfaced. Option 1 values come only from
    # Option 1 fields and Option 2 values only from Option 2 fields.
    options = audit.get("options") or []
    if audit["source"] == "member_data" and options:
        lines = ["Matched product directly from the member's own PEP enrollment data:"]
        for i, opt in enumerate(options, 1):
            name = opt.get("product_name") or "N/A"
            ptype = opt.get("product_type")
            if ptype:
                lines.append(f"- Option {i}: {name} ({ptype})")
            else:
                lines.append(f"- Option {i}: {name}")
        if audit["status"] == "ambiguous_product_type":
            lines.append(
                "This contract and PBP is offered as more than one product option "
                "(Medicare Advantage and Medicare Advantage Plus). Which one applies "
                "depends on which product type the member actually selected during "
                "enrollment — worth confirming in PEP."
            )
        return "\n".join(lines), audit

    # source == "pbp_table" (fallback path)
    if not audit["row"]:
        return "", audit

    lines = [
        f"Matched PBP reference-table row for contract {audit['contract_number']} "
        f"+ PBP {audit['pbp']} (fallback lookup — member record had no PEP product "
        "name):",
        f"- Product Name: {audit['product_name'] or 'N/A'}",
    ]
    for column, value in audit["row"].items():
        if column == _COL_PRODUCT_NAME:
            continue  # already surfaced above as Product Name
        value = (value or "").strip()
        if not value:
            continue
        lines.append(f"- {column}: {value}")

    return "\n".join(lines), audit


# ── CLI smoke test ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) > 1:
        member = json.loads(sys.argv[1])
        print(json.dumps(compute_part_d_enrolled(member), indent=2))
    else:
        # Built-in examples exercising each branch.
        samples = {
            "MP contract+pbp, Part D (ABD)": {
                "mp_contract_number": "H0524", "mp_pbp_id": "003"},
            "PEP fallback, integer pbp": {
                "pep_application_data_contract_number": "H0524",
                "pep_application_data_pbp_id": 15},
            "missing pbp": {"mp_contract_number": "H0524"},
            "not in table": {"mp_contract_number": "Z9999", "mp_pbp_id": "001"},
        }
        for label, member in samples.items():
            res = compute_part_d_enrolled(member)
            print(f"{label:38} -> {res['part_d_enrolled']:8} "
                  f"({res['status']}, coverage={res['coverage_type']})")

"""
Election Period Tool — runtime wrapper (member data → suggested election period)
────────────────────────────────────────────────────────────────────────────────
Called during the election-period route. Maps a member's queried data onto the
Election Period Tool workbook inputs, recalculates it (pure Python, via the
standalone PoC engine), and returns the calculator's suggested election period.

Intended use / scope
─────────────────────
The calculator's answer is provided ONLY as a **tie-breaker between IEP and
ICEP**. There are exactly four possible outputs:

    1. "IEP"
    2. "ICEP"
    3. "Either IEP or ICEP, but you need to verify Part D enrollment because
       ..." — returned when the PBP lookup is inconclusive (the specific
       reason — missing contract, missing PBP, an unmatched combination, or
       an unreadable reference table — is named in the message itself) AND
       the workbook gives a DIFFERENT answer depending on whether Part D
       enrollment is assumed Yes vs No, so the tool cannot pick.
    4. "FAIL: Not sufficient info for result" — returned when a required input
       is missing, or the workbook returns anything other than IEP/ICEP.

When the PBP lookup CAN determine Part D status, the workbook is run once. When
it CANNOT, the workbook is run BOTH ways (Part D = Yes and Part D = No): if both
runs agree, that shared answer is used verbatim; if they disagree, output #3 is
returned.

Data population
───────────────
DOB and effective date still use the first populated source where applicable.
Part A/B/D dates exist only on the CMS BEQ side. KP receipt date and group
stamp date are taken from PEP ONLY. Any field with no source value is left
blank.

    EP Tool cell  Meaning                         Source (first populated)
    ───────────   ─────────────────────────────   ─────────────────────────────
    H4            DOB                             mp_birth_date / pep_..._birth_date
    H6            Part A date                     beq_response_part_a_entitlement_date
    H7            Part B date                     beq_response_part_b_effective_date
    H8            Part D date                     beq_response_part_d_entitlement_date
    H10           KP Receipt Date                 pep_application_data_date_market_received
    H11           Effective Date                  mp_requested_eff_date / pep_..._requested_eff_date
    L13           Eff Date of Part D per Marx      (same effective date as H11)
    H12           Group Stamp Date                pep_application_data_group_stamp_date
    H13           Active on Part D per Marx?       beq_response_prior_part_d_ind (Y/N → Yes/No)
    H15           Enroll Part D?                  Yes/No from part_d_lookup
                                                   (pep_application_data_coverage_type,
                                                   falling back to the PBP table)
    H17           Group-SEP?                       (left blank)

The "Enroll Part D?" cell must be a capital "Yes" or "No" only; it is left blank
if the PBP lookup could not determine Part D status.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from calendar import monthrange
from datetime import date

from dateutil import parser as _date_parser

from app.MedicareCompanion.part_d_lookup import compute_part_d_enrolled

logger = logging.getLogger(__name__)

_HERE = os.path.dirname(os.path.abspath(__file__))
_POC_PATH = os.path.join(_HERE, "Job_Aids", "ep_tool_poc.py")

# Valid calculator outcomes for our scope. Anything else fails closed: the EP
# calculator is only meant to break the tie between these two.
_VALID_RESULTS = ("IEP", "ICEP")

_FAIL_MESSAGE = "FAIL: Not sufficient info for result"

# Inputs the tool CANNOT produce a determination without. If any is missing from
# the member data the tool fails closed (no decision) instead of guessing.
# `enroll_part_d` is deliberately NOT here: when the PBP lookup is inconclusive
# the tool probes both Yes and No rather than requiring it.
_REQUIRED_INPUT_FIELDS = ("dob", "part_a", "part_b", "part_d", "kp_receipt_date")

# Member-data field sources. Part A/B/D dates come only from the CMS BEQ
# response. Receipt date and group stamp date are PEP-only.
_DOB_KEYS = ("mp_birth_date", "pep_application_data_birth_date")
_PART_A_KEYS = ("beq_response_part_a_entitlement_date",)
_PART_B_KEYS = ("beq_response_part_b_effective_date",)
_PART_D_KEYS = ("beq_response_part_d_entitlement_date",)
# Receipt date is taken from the PEP side ONLY (no MP fallback).
_RECEIPT_KEYS = ("pep_application_data_date_market_received",)
_EFFECTIVE_KEYS = ("mp_requested_eff_date", "pep_application_data_requested_eff_date")
_GROUP_STAMP_KEYS = ("pep_application_data_group_stamp_date",)
# "Active on Part D -plan per Marx?" (H13) — the CMS/Marx Part D activity
# indicator (source column "Prior Part CD Ind", surfaced as Y/N).
_ACTIVE_PART_D_KEYS = ("beq_response_prior_part_d_ind",)

# Fields the workbook consults but that are NOT hard-required (the tool still
# runs without them) — when one of these is blank, a non-IEP/ICEP result (e.g.
# "SEP needed") is NOT necessarily a genuine finding: it may simply be an
# artifact of the workbook running without this value. Each entry is
# (input_field, human description, workbook cell).
_OPTIONAL_CONSULTED_FIELDS = (
    ("group_stamp_date", "PEP group stamp date", "H12"),
    ("active_on_part_d_per_marx", "Active-on-Part-D-per-Marx indicator (BEQ prior Part D ind)", "H13"),
    ("effective_date", "requested/verified effective date", "H11"),
)


def _normalize_yes_no(value: str) -> str:
    """Coerce a Y/N/Yes/No-ish value to a capital "Yes"/"No", else "".

    The EP Tool "Active on Part D -plan per Marx?" cell (H13) requires a capital
    "Yes" or "No" only.
    """
    token = str(value or "").strip().lower()
    if token in ("y", "yes", "true", "1"):
        return "Yes"
    if token in ("n", "no", "false", "0"):
        return "No"
    return ""


def _load_engine():
    """Load the standalone workbook-recalc engine (ep_tool_poc.py).

    It lives in the "Job_Aids" folder and is a loose script rather than an
    imported module, so it is loaded from its file path via importlib — once
    per process.
    """
    spec = importlib.util.spec_from_file_location("ep_tool_poc", _POC_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_engine = _load_engine()


def _first_populated(member_data: dict, keys) -> tuple[str, str | None]:
    """Return (value, source_key) for the first populated key, else ("", None)."""
    for key in keys:
        raw = member_data.get(key)
        if raw is not None and str(raw).strip() != "":
            return str(raw).strip(), key
    return "", None


def build_ep_inputs(member_data: dict, part_d_enrolled: str) -> tuple[dict, dict]:
    """Map member data onto the EP Tool input fields.

    Returns (inputs, sources) where `inputs` uses the logical field names the
    recalc engine expects, and `sources` records which member-data key each
    value came from (for the audit trail).
    """
    member_data = member_data or {}

    dob, dob_src = _first_populated(member_data, _DOB_KEYS)
    part_a, part_a_src = _first_populated(member_data, _PART_A_KEYS)
    part_b, part_b_src = _first_populated(member_data, _PART_B_KEYS)
    part_d, part_d_src = _first_populated(member_data, _PART_D_KEYS)
    receipt, receipt_src = _first_populated(member_data, _RECEIPT_KEYS)
    effective, effective_src = _first_populated(member_data, _EFFECTIVE_KEYS)
    group_stamp, group_stamp_src = _first_populated(member_data, _GROUP_STAMP_KEYS)
    active_part_d_raw, active_part_d_src = _first_populated(member_data, _ACTIVE_PART_D_KEYS)

    # "Enroll Part D?" must be capital Yes/No only; blank if undetermined.
    enroll_part_d = part_d_enrolled if part_d_enrolled in ("Yes", "No") else ""

    # "Active on Part D -plan per Marx?" (H13) must be capital Yes/No only.
    active_on_part_d = _normalize_yes_no(active_part_d_raw)

    inputs = {
        "dob": dob,
        "part_a": part_a,
        "part_b": part_b,
        "part_d": part_d,
        "kp_receipt_date": receipt,
        "effective_date": effective,
        # Effective date is used both as the Effective Date (H11) and the
        # "Eff Date of Part D per Marx" (L13).
        "eff_date_part_d_per_marx": effective,
        "group_stamp_date": group_stamp,        # H12
        "active_on_part_d_per_marx": active_on_part_d,  # H13 — from Marx (Y/N)
        "enroll_part_d": enroll_part_d,           # H15 — from PBP lookup
        "group_sep": "",                          # H17 — left blank
    }
    sources = {
        "dob": dob_src,
        "part_a": part_a_src,
        "part_b": part_b_src,
        "part_d": part_d_src,
        "kp_receipt_date": receipt_src,
        "effective_date": effective_src,
        "group_stamp_date": group_stamp_src,
        "active_on_part_d_per_marx": active_part_d_src,
        "enroll_part_d": "part_d_lookup(PBP)",
    }
    return inputs, sources


def _run_engine_once(inputs: dict) -> tuple[str | None, str | None]:
    """Recalc the workbook once; return (result, effective_date) from row 0."""
    rows = _engine.run_election_period_tool(inputs)
    if not rows:
        return None, None
    first = rows[0]
    return first.get("result"), first.get("effective_date")


def _compute_data_gaps(inputs: dict, part_d_enrolled: str, part_d_known: bool) -> list[dict]:
    """
    List workbook inputs that are blank/uncertain but NOT hard-required.

    The workbook still runs without these, but a non-IEP/ICEP result obtained
    while one of them is blank should NOT be read as a fully-confirmed "Tier 1
    does not apply" finding — it may just be what the workbook produces absent
    that value. Each entry: {"field", "description", "cell"}.
    """
    gaps = []
    for field, description, cell in _OPTIONAL_CONSULTED_FIELDS:
        if not str(inputs.get(field, "")).strip():
            gaps.append({"field": field, "description": description, "cell": cell})
    if not part_d_known:
        gaps.append({
            "field": "enroll_part_d",
            "description": (
                "Part D enrollment status (contract number / PBP id could not be "
                "resolved to a definitive Yes/No via the plan lookup)"
            ),
            "cell": "H15",
        })
    return gaps


def _parse_date(value: str) -> date | None:
    """Best-effort parse of a member-data date string to a plain `date`."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return _date_parser.parse(text).date()
    except (ValueError, OverflowError):
        return None


def _add_months(d: date, months: int) -> date:
    """Return the date `months` away from `d`, clamped to the target month's length."""
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    day = min(d.day, monthrange(year, month)[1])
    return date(year, month, day)


def _seven_month_window(entitlement: date) -> tuple[date, date]:
    """
    The IEP-for-Part-D / ICEP window shape: the 3 full months before the
    entitlement month, the entitlement month itself, and the 3 full months
    after — i.e. the first day of (entitlement_month - 3) through the last
    day of (entitlement_month + 3).
    """
    start_month = _add_months(date(entitlement.year, entitlement.month, 1), -3)
    end_month = _add_months(date(entitlement.year, entitlement.month, 1), 3)
    end = date(end_month.year, end_month.month, monthrange(end_month.year, end_month.month)[1])
    return start_month, end


def _compute_tier1_window_check(inputs: dict) -> dict | None:
    """
    Deterministically (in CODE, not the LLM) compute the Tier-1 candidate
    windows — IEP for Part D and ICEP — from the member's own entitlement
    dates, and test the actual receipt date against both.

    This exists because asking the model to redo this arithmetic itself is
    exactly what produced self-contradicting answers (e.g. calling something
    "a Tier-1 situation" in the bottom line, then correctly computing later in
    the SAME response that the receipt date is years outside the window).
    Because Part A/B/D entitlement dates and the receipt date are all
    REQUIRED inputs (see `_REQUIRED_INPUT_FIELDS`), this check is independent
    of the optional fields tracked in `_compute_data_gaps` (group stamp date,
    Marx Part D indicator) — those fields do not affect entitlement-based
    window timing at all, so this result does not become stale once they are
    filled in.

    Returns None if the required dates can't be parsed (should be rare, since
    they are required inputs by the time this runs). Otherwise returns:
        {
          "receipt_date": "YYYY-MM-DD",
          "iep_partd_window": {"start": ..., "end": ..., "inside": bool},
          "icep_window": {"start": ..., "end": ..., "inside": bool} | None,
          "outside_all": bool,   # True only when computable AND outside both
        }
    """
    receipt = _parse_date(inputs.get("kp_receipt_date"))
    part_d = _parse_date(inputs.get("part_d"))
    part_a = _parse_date(inputs.get("part_a"))
    part_b = _parse_date(inputs.get("part_b"))
    if not receipt or not part_d:
        return None

    iep_start, iep_end = _seven_month_window(part_d)
    iep_inside = iep_start <= receipt <= iep_end
    result = {
        "receipt_date": receipt.isoformat(),
        "iep_partd_window": {
            "start": iep_start.isoformat(),
            "end": iep_end.isoformat(),
            "inside": iep_inside,
        },
        "icep_window": None,
        "outside_all": not iep_inside,
    }

    ab_entitlement = min(d for d in (part_a, part_b) if d) if (part_a or part_b) else None
    if ab_entitlement:
        icep_start, icep_end = _seven_month_window(ab_entitlement)
        icep_inside = icep_start <= receipt <= icep_end
        result["icep_window"] = {
            "start": icep_start.isoformat(),
            "end": icep_end.isoformat(),
            "inside": icep_inside,
        }
        result["outside_all"] = (not iep_inside) and (not icep_inside)

    return result


def _describe_part_d_lookup_gap(part_d: dict) -> str:
    """
    Build an accurate, per-member description of WHY the Part D lookup was
    inconclusive, instead of a static "contract number and/or PBP id" message
    that wrongly blames a field that was actually resolved just fine.

    `part_d` is the dict returned by `compute_part_d_enrolled()`. Its `status`
    is one of "pep_data_insufficient" (the member's PEP record doesn't carry a
    coverage type, and the PBP reference-table fallback is temporarily
    disabled), "missing_inputs" (contract and/or PBP absent from member data —
    only reachable if the fallback is re-enabled), "not_found" (both present
    but that combination isn't in the PBP reference table), or
    "table_unavailable" (the reference table itself couldn't be read) — each
    needs different wording so the AAR is told to verify the RIGHT thing.
    """
    status = part_d.get("status")
    contract = part_d.get("contract_number")
    pbp = part_d.get("pbp")

    if status == "pep_data_insufficient":
        return (
            "the member's PEP enrollment data doesn't show a coverage type, "
            "so Part D enrollment can't be determined from what's available — "
            "worth confirming directly in PEP"
        )
    if status == "missing_inputs":
        missing_contract = not contract
        missing_pbp = not pbp
        if missing_contract and missing_pbp:
            return "the contract number and PBP id were both missing"
        if missing_contract:
            return f"the contract number was missing (PBP id {pbp} was found)"
        return f"the PBP id was missing (contract number {contract} was found)"
    if status == "not_found":
        return (
            f"contract {contract} + PBP {pbp} were both found, but that "
            "specific combination isn't in the PBP reference table"
        )
    if status == "table_unavailable":
        return "the PBP reference table could not be read"
    return "the contract number and/or PBP id could not be resolved"


def run_ep_tool_for_member(member_data: dict) -> dict:
    """
    Run the Election Period Tool for a member and return its suggested result.

    Returns:
        {
          "available": bool,          # True when a usable IEP/ICEP result exists
          "status": <str>,            # "iep"|"icep"|"uncertain_part_d"|"fail"
          "message": <str>,           # one of the four tool outputs (see module doc)
          "suggested_effective_date": <ISO str|None>,   # J6
          "suggested_result": <"IEP"|"ICEP"|None>,      # L6 (only when definitive)
          "is_tiebreaker_valid": bool,   # True only for a definitive IEP/ICEP
          "is_uncertain": bool,          # True for the "either IEP or ICEP" case
          "error": <str|None>,
          "part_d_enrolled": <"Yes"|"No"|"Unknown">,
          "part_d_lookup": <dict>,      # full PBP-lookup audit
          "inputs": <dict>,             # values fed into the workbook
          "input_sources": <dict>,      # which member-data key each came from
          "note": <str>,                # standing usage caveat
        }

    Behaviour:
      * Missing required input  -> status "fail", message = FAIL text.
      * PBP lookup definitive   -> run once; IEP/ICEP used verbatim, else fail.
      * PBP lookup inconclusive -> run BOTH Part D = Yes and Part D = No:
          - both agree (IEP/ICEP) -> use that answer verbatim,
          - disagree (both IEP/ICEP) -> status "uncertain_part_d",
          - anything else         -> status "fail".
    """
    note = (
        "This suggestion comes from the EP calculator and is to be used ONLY as "
        "a tie-breaker between IEP and ICEP."
    )
    part_d = compute_part_d_enrolled(member_data)
    part_d_enrolled = part_d.get("part_d_enrolled", "Unknown")
    inputs, sources = build_ep_inputs(member_data, part_d_enrolled)
    part_d_known = part_d_enrolled in ("Yes", "No")
    data_gaps = _compute_data_gaps(inputs, part_d_enrolled, part_d_known)
    tier1_window_check = _compute_tier1_window_check(inputs)

    audit: dict = {
        "available": False,
        "status": None,
        "message": None,
        "suggested_effective_date": None,
        "suggested_result": None,
        "is_tiebreaker_valid": False,
        "is_uncertain": False,
        "error": None,
        "part_d_enrolled": part_d_enrolled,
        "part_d_lookup": part_d,
        "inputs": inputs,
        "input_sources": sources,
        "note": note,
        "raw_result": None,  # verbatim calculator output, even when not IEP/ICEP
        "data_gaps": data_gaps,  # optional-but-consulted fields that are blank/uncertain
        "tier1_window_check": tier1_window_check,  # code-computed, authoritative window math
    }

    # (3) Fail closed if any explicitly-required input is missing.
    missing = [f for f in _REQUIRED_INPUT_FIELDS if not str(inputs.get(f, "")).strip()]
    if missing:
        audit["status"] = "fail"
        audit["message"] = _FAIL_MESSAGE
        audit["missing_fields"] = missing
        audit["error"] = f"{_FAIL_MESSAGE} (missing required input(s): {', '.join(missing)})"
        return audit

    def _finish_definitive(result: str | None, eff: str | None, context: str) -> dict:
        """Record a single-run outcome (IEP/ICEP used verbatim, else fail)."""
        audit["suggested_effective_date"] = eff
        if result in _VALID_RESULTS:
            audit["available"] = True
            audit["status"] = result.lower()
            audit["message"] = result
            audit["suggested_result"] = result
            audit["is_tiebreaker_valid"] = True
        else:
            audit["status"] = "fail"
            audit["message"] = _FAIL_MESSAGE
            audit["raw_result"] = result
            audit["error"] = (
                f"{_FAIL_MESSAGE} (calculator returned {result!r}{context}, "
                "outside the IEP/ICEP tie-breaker scope)."
            )
        return audit

    try:
        if part_d_known:
            # (Normal path) PBP lookup resolved Part D -> run the workbook once.
            result, eff = _run_engine_once(inputs)
            return _finish_definitive(result, eff, "")

        # (2) PBP lookup inconclusive -> probe both Part D = Yes and Part D = No.
        result_yes, eff_yes = _run_engine_once(dict(inputs, enroll_part_d="Yes"))
        result_no, eff_no = _run_engine_once(dict(inputs, enroll_part_d="No"))
        audit["part_d_probe"] = {
            "enroll_yes": {"result": result_yes, "effective_date": eff_yes},
            "enroll_no": {"result": result_no, "effective_date": eff_no},
        }

        if result_yes == result_no:
            # Same answer regardless of Part D -> safe to use verbatim.
            return _finish_definitive(
                result_yes, eff_yes, " for both Part D = Yes and No"
            )

        if result_yes in _VALID_RESULTS and result_no in _VALID_RESULTS:
            # Both clean, but they disagree: it's IEP or ICEP, tool can't pick.
            gap = _describe_part_d_lookup_gap(part_d)
            audit["status"] = "uncertain_part_d"
            audit["is_uncertain"] = True
            audit["message"] = (
                f"Either IEP or ICEP, but you need to verify Part D enrollment "
                f"because {gap}."
            )
            audit["part_d_lookup_gap"] = gap
            audit["candidate_results"] = sorted({result_yes, result_no})
            audit["suggested_effective_date"] = eff_yes or eff_no
            return audit

        # One (or both) sides is not a clean IEP/ICEP -> insufficient info.
        audit["status"] = "fail"
        audit["message"] = _FAIL_MESSAGE
        if result_yes not in _VALID_RESULTS:
            audit["raw_result"] = result_yes
        elif result_no not in _VALID_RESULTS:
            audit["raw_result"] = result_no
        audit["error"] = (
            f"{_FAIL_MESSAGE} (Part D probe returned {result_yes!r}/{result_no!r}, "
            "not a clean IEP/ICEP pair)."
        )
        return audit

    except Exception as e:
        logger.exception("EP tool recalculation failed: %s", e)
        audit["status"] = "fail"
        audit["message"] = _FAIL_MESSAGE
        audit["error"] = f"EP tool recalculation failed: {type(e).__name__}: {e}"
        return audit


if __name__ == "__main__":
    import json
    import sys

    from app.MedicareCompanion.member_db import get_member_data

    if len(sys.argv) > 1:
        member = get_member_data(sys.argv[1])
        if not member:
            print(f"No member data found for {sys.argv[1]!r}")
            raise SystemExit(1)
        print(json.dumps(run_ep_tool_for_member(member), indent=2))
    else:
        print("Usage: python -m app.MedicareCompanion.ep_tool <MRN-or-MBI>")

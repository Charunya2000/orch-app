"""
Election-Period Job-Aid Enrichment
──────────────────────────────────
When an AAR's question is about Medicare *election periods*, this module
assembles a single, self-contained reference block from the Job-Aid JSON/flat
files and hands it to the router to inject into the LLM message (fenced in an
`<election_period_job_aids>` tag). It also returns a structured **audit trail**
so every decision (was it detected? which contract was used? which documents
were loaded and in what order?) can be verified after the fact.

Assembly order (fixed, per the enrollment desk process):
  1. Attestation Quick Guide                     (Attestation_Quick_Guide.json)
  2. SEP Reason Code Matrix                       (SEP_Reason_Code_Matrix.json)
  3. MA OEP Job Aid                               (MA_OEP_Job_Aid.json)
  4. Member's plan contract → MA Contract Directory lookup
       (contract number taken from member data; matched record + green/red
        Highlight pulled from MA_Contract_Directory.json)
  5. MA OEP Decision Tree — flattened rules       (MA_OEP_Decision_Tree_Flat.txt)
  6. U-P-S SEP Job Aid                            (UPS_SEP_Job_Aid.json)
  7. U-P-S SEP Decision Tree — flattened rules    (UPS_SEP_Decision_Tree_Flat.txt)

Contract handling (never hard-aborts the request):
  * The contract number is read from BOTH the HCFA/MP field
    (`mp_contract_number`) and the PEP field (`pep_application_data_contract_number`).
  * If both are present and EQUAL → use it.
  * If only one is present → use it.
  * If both are present and DIFFER → treat as unresolved (do not trust either),
    record a "mismatch" in the audit.
  * If neither is present → unresolved, recorded as "missing".
  * A resolved number is looked up in the MA Contract Directory; a hit pulls the
    whole record including its green/red Highlight.
  * When the contract is unresolved or not found, the block instructs the model
    to state it could NOT verify MA OEP — but ONLY if it actually reaches the
    green/red contract step while walking the MA OEP Decision Tree.
"""

from __future__ import annotations

import json
import logging
import os

logger = logging.getLogger(__name__)

# Folder that holds the generated Job-Aid artifacts (next to this module).
_JOB_AIDS_DIR = os.path.join(os.path.dirname(__file__), "Job_Aids")

# Filenames of the generated artifacts.
_F_ELECTION_HIERARCHY = "Election_Period_Hierarchy.json"
_F_ATTESTATION = "Attestation_Quick_Guide.json"
_F_SEP_MATRIX = "SEP_Reason_Code_Matrix.json"
_F_MA_OEP_JOB_AID = "MA_OEP_Job_Aid.json"
_F_MA_OEP_TREE_FLAT = "MA_OEP_Decision_Tree_Flat.txt"
_F_UPS_JOB_AID = "UPS_SEP_Job_Aid.json"
_F_UPS_TREE_FLAT = "UPS_SEP_Decision_Tree_Flat.txt"
_F_CONTRACT_DIRECTORY = "MA_Contract_Directory.json"

# Substrings that, when present in the raw question, mark it as election-period
# related. Kept literal for now (per current requirements); centralized here so
# it can later be swapped for a dynamic/LLM classifier without touching callers.
_ELECTION_PERIOD_TRIGGERS = ("election period",)

# Substrings that, when present in the raw question, mark it as an
# *enrollment completeness* question (e.g. "is this enrollment complete?",
# "what's missing from this enrollment?"). These also warrant the full
# job-aid enrichment below — assessing whether an enrollment is complete
# requires knowing which election period applies and whether anything in
# the record is missing, which is exactly what the job aids + EP Tool
# determination are for.
_ENROLLMENT_COMPLETENESS_TRIGGERS = (
    "enrollment completeness",
    "enrollment complete",
    "complete enrollment",
    "completeness of the enrollment",
    "completeness of enrollment",
)

# Member-data keys that carry the plan contract number on each side.
_MP_CONTRACT_KEY = "mp_contract_number"
_PEP_CONTRACT_KEY = "pep_application_data_contract_number"

# Process-wide cache of file contents so the artifacts load once per process.
_FILE_CACHE: dict[str, str] = {}


# ── File loading ─────────────────────────────────────────────────────────────

def _read_file(filename: str) -> tuple[str | None, str | None]:
    """Return (text, error). Text is cached; error is a message on failure."""
    if filename in _FILE_CACHE:
        return _FILE_CACHE[filename], None
    path = os.path.join(_JOB_AIDS_DIR, filename)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        _FILE_CACHE[filename] = text
        return text, None
    except FileNotFoundError:
        msg = f"file not found: {path}"
    except Exception as e:  # pragma: no cover - defensive
        msg = f"{type(e).__name__}: {e}"
    logger.warning("election_period_context: could not load %s (%s)", filename, msg)
    return None, msg


# ── Detection ────────────────────────────────────────────────────────────────

def is_election_period_question(prompt: str) -> tuple[bool, str | None]:
    """Return (matched, trigger) if the raw prompt is election-period related."""
    text = (prompt or "").lower()
    for trigger in _ELECTION_PERIOD_TRIGGERS:
        if trigger in text:
            return True, trigger
    return False, None


def is_enrollment_completeness_question(prompt: str) -> tuple[bool, str | None]:
    """Return (matched, trigger) if the raw prompt is about enrollment completeness."""
    text = (prompt or "").lower()
    for trigger in _ENROLLMENT_COMPLETENESS_TRIGGERS:
        if trigger in text:
            return True, trigger
    return False, None



# ── Contract resolution ──────────────────────────────────────────────────────

def _clean_contract(value) -> str:
    """Normalize a contract number cell (fixed-width CHAR, may be padded/None)."""
    if value is None:
        return ""
    return str(value).strip().upper()


def resolve_contract(member_data: dict) -> dict:
    """
    Reconcile the MP and PEP contract numbers into a single resolved value.

    status is one of:
      * "matched"       – both sides present and equal
      * "single_source" – exactly one side present
      * "mismatch"      – both present but different (unresolved, not trusted)
      * "missing"       – neither side present
    """
    member_data = member_data or {}
    mp = _clean_contract(member_data.get(_MP_CONTRACT_KEY))
    pep = _clean_contract(member_data.get(_PEP_CONTRACT_KEY))

    if mp and pep:
        if mp == pep:
            status, resolved = "matched", mp
        else:
            status, resolved = "mismatch", ""
    elif mp or pep:
        status, resolved = "single_source", (mp or pep)
    else:
        status, resolved = "missing", ""

    return {
        "mp_contract_number": mp or None,
        "pep_contract_number": pep or None,
        "resolved_contract_number": resolved or None,
        "status": status,
    }


def lookup_contract_record(contract_number: str) -> dict:
    """
    Look up a contract number in the MA Contract Directory.

    Returns {"status": "hit"|"miss"|"unavailable", "record": <dict|None>,
    "error": <str|None>}. "record" carries the full directory row (including
    the green/red 'Highlight') on a hit.
    """
    if not contract_number:
        return {"status": "unavailable", "record": None, "error": "no contract number"}

    text, err = _read_file(_F_CONTRACT_DIRECTORY)
    if text is None:
        return {"status": "unavailable", "record": None, "error": err}
    try:
        directory = json.loads(text)
    except Exception as e:  # pragma: no cover - defensive
        return {"status": "unavailable", "record": None, "error": f"parse error: {e}"}

    target = contract_number.strip().upper()
    for row in directory:
        if str(row.get("Contract Number", "")).strip().upper() == target:
            return {"status": "hit", "record": row, "error": None}
    return {"status": "miss", "record": None, "error": None}


# ── Enrichment assembly ──────────────────────────────────────────────────────

def _contract_section(contract: dict, directory: dict) -> str:
    """Render the contract-resolution + directory-lookup narrative + instruction."""
    status = contract["status"]
    resolved = contract["resolved_contract_number"]
    lines = ["## 4. Member's Plan Contract — MA Contract Directory lookup", ""]

    if status == "matched":
        lines.append(
            f"Contract number **{resolved}** (HCFA/MP and PEP agree)."
        )
    elif status == "single_source":
        side = "HCFA/MP" if contract["mp_contract_number"] else "PEP"
        lines.append(
            f"Contract number **{resolved}** (only the {side} side was populated)."
        )
    elif status == "mismatch":
        lines.append(
            "Contract number is UNRESOLVED: the HCFA/MP value "
            f"(**{contract['mp_contract_number']}**) and the PEP value "
            f"(**{contract['pep_contract_number']}**) disagree, so neither is "
            "trusted for the MA Contract Directory lookup."
        )
    else:  # missing
        lines.append(
            "No contract number is present on either the HCFA/MP or PEP side, "
            "so the MA Contract Directory lookup could not be performed."
        )

    lines.append("")
    if directory["status"] == "hit":
        rec = directory["record"]
        highlight = str(rec.get("Highlight", "")).lower()
        lines.append("MA Contract Directory record (full row):")
        lines.append("```json")
        lines.append(json.dumps(rec, indent=2, ensure_ascii=False))
        lines.append("```")
        lines.append(
            f"→ The plan's Highlight status is **{highlight or 'unknown'}** "
            f"({'GREEN = treat the contract step as Yes' if highlight == 'green' else 'RED/other = treat the contract step as No'})."
        )
    elif directory["status"] == "miss":
        lines.append(
            f"The contract number **{resolved}** was NOT found in the MA Contract "
            "Directory. Per the directory rule, a plan that is not listed is "
            "treated as NOT green (i.e. the contract step resolves to No)."
        )
    else:  # unavailable
        lines.append(
            "The MA Contract Directory could not be consulted for this member "
            f"(reason: {directory.get('error') or 'unavailable'})."
        )

    lines.append("")
    lines.append(
        "**How to use this for the MA OEP Decision Tree below:** one step asks "
        "whether the member's current plan is highlighted GREEN in the MA "
        "Contract Directory (green = Yes; red or not listed = No). Resolve that "
        "step using the record above. If — and ONLY if — you actually reach that "
        "step while walking the tree and no trustworthy contract status is "
        "available here (unresolved, mismatched, or the directory was "
        "unavailable), do NOT guess: state plainly that you could not verify MA "
        "OEP eligibility because the plan's contract status is unavailable."
    )
    return "\n".join(lines)


def build_enrichment(member_data: dict) -> tuple[str | None, dict]:
    """
    Assemble the election-period reference block and its audit trail.

    Returns (block_text, audit). block_text is the inner content the caller
    fences in `<election_period_job_aids>`; it is None only if every source
    failed to load. audit is always returned.
    """
    contract = resolve_contract(member_data)
    directory = lookup_contract_record(contract["resolved_contract_number"] or "")

    audit: dict = {
        "contract": contract,
        "contract_directory": {
            "status": directory["status"],
            "record": directory["record"],
            "error": directory["error"],
        },
        "documents": [],  # filled in below, in injection order
    }

    parts: list[str] = [
        "This question involves Medicare election periods. Use the reference "
        "material below — together with <member_data> and "
        "<retrieved_documentation> — to determine how the member should be "
        "enrolled. **Start with the Election Period Hierarchy and work it "
        "strictly top-down by tier: select the HIGHEST tier the member "
        "qualifies for and stop there.** A valid Tier-1 IEP for Part D / 2nd "
        "IEP / ICEP always takes precedence over MA OEP (Tier 2), which takes "
        "precedence over any SEP (Tier 3) — do NOT choose a lower-tier SEP "
        "(e.g. Permanent Move / MOV) when a higher tier is available, even if "
        "the member submitted an attestation for the lower tier. Only consider "
        "the attestation/SEP references to confirm a tier once you have "
        "established it is the highest one that applies. After the hierarchy, "
        "read the attestation and SEP references, then the MA OEP job aid, "
        "resolve the plan's contract status, walk the MA OEP Decision Tree, "
        "then the U-P-S SEP job aid and its decision tree. The decision trees "
        "are flattened into complete rules — find the single rule whose Yes/No "
        "conditions all match the member and read its result.",
        "",
        "**Always close your election-period answer by advising the user to "
        "follow up and confirm the election period using the \"EP Tool\", in "
        "addition to the guidance above.** The material here is decision support "
        "— it does not replace the official EP Tool determination, so make that "
        "verification step explicit every time, even when the job aids point to a "
        "clear answer.",
        "",
    ]

    # (section_title, filename, is_json) in the fixed assembly order. The
    # contract section (step 4) is generated separately and slotted between the
    # MA OEP job aid and the MA OEP decision tree.
    plan: list[tuple[str, str, str, bool]] = [
        ("1", "Election Period Hierarchy (work top-down by tier)", _F_ELECTION_HIERARCHY, True),
        ("2", "Attestation Quick Guide", _F_ATTESTATION, True),
        ("3", "SEP Reason Code Matrix", _F_SEP_MATRIX, True),
        ("4", "MA OEP Job Aid", _F_MA_OEP_JOB_AID, True),
        # step 5 = contract section (injected here)
        ("6", "MA OEP Decision Tree (flattened rules)", _F_MA_OEP_TREE_FLAT, False),
        ("7", "U-P-S SEP Job Aid", _F_UPS_JOB_AID, True),
        ("8", "U-P-S SEP Decision Tree (flattened rules)", _F_UPS_TREE_FLAT, False),
    ]

    any_loaded = False
    for number, title, filename, is_json in plan:
        # Slot the contract section in at position 5, right before the MA OEP
        # tree so the model reads the plan's status just before it needs it.
        if number == "6":
            parts.append(_contract_section(contract, directory))
            parts.append("")

        text, err = _read_file(filename)
        loaded = text is not None
        any_loaded = any_loaded or loaded
        audit["documents"].append(
            {
                "order": number,
                "title": title,
                "source_file": filename,
                "format": "json" if is_json else "flattened_text",
                "loaded": loaded,
                "chars": len(text) if loaded else 0,
                "error": err,
            }
        )

        parts.append(f"## {number}. {title}")
        if not loaded:
            parts.append(f"_(Unavailable: {err})_")
            parts.append("")
            continue
        if is_json:
            parts.append("```json")
            parts.append(text.strip())
            parts.append("```")
        else:
            parts.append(text.strip())
        parts.append("")

    # Record the contract step (5) in the audit document list too, in order.
    audit["documents"].insert(
        4,
        {
            "order": "5",
            "title": "MA Contract Directory lookup",
            "source_file": _F_CONTRACT_DIRECTORY,
            "format": "resolved_record",
            "loaded": directory["status"] in ("hit", "miss"),
            "chars": len(json.dumps(directory["record"])) if directory["record"] else 0,
            "error": directory["error"],
        },
    )

    # ── EP calculator (tie-breaker between IEP and ICEP only) ─────────────────
    # Run the Election Period Tool workbook against the member's data and, when
    # it yields a valid IEP/ICEP result, append it as a clearly-scoped
    # tie-breaker. Imported lazily so a missing optional dependency (the Excel
    # recalc engine) degrades gracefully instead of breaking the whole route.
    ep_calc = None
    try:
        from app.MedicareCompanion.ep_tool import run_ep_tool_for_member
        ep_calc = run_ep_tool_for_member(member_data)
    except Exception as e:  # never let the calculator break enrichment
        logger.exception("EP calculator step failed: %s", e)
        ep_calc = {"available": False, "error": f"{type(e).__name__}: {e}"}
    audit["ep_calculator"] = ep_calc

    if ep_calc and ep_calc.get("is_tiebreaker_valid"):
        result = ep_calc.get("suggested_result")
        parts.append("## EP Calculator suggestion (authoritative IEP vs ICEP tie-breaker)")
        parts.append(
            "The Election Period Tool calculator was run against this member's "
            "data and produced a valid Tier-1 result. Its ONLY job is to "
            "decide, for a Tier-1 member, whether the correct period is **IEP** "
            "or **ICEP** — and for that specific choice it is AUTHORITATIVE.")
        parts.append("")
        parts.append(
            f"- **Calculator result: {result}**")
        if ep_calc.get("suggested_effective_date"):
            parts.append(
                f"- Suggested effective date: {ep_calc.get('suggested_effective_date')}")
        parts.append(
            f"- Part D enrollment used (from PBP lookup): "
            f"{ep_calc.get('part_d_enrolled')}")
        parts.append("")
        parts.append(
            f"**How to apply this:** If your own analysis of the hierarchy "
            f"concludes the member is Tier-1 (i.e. the answer is IEP for Part D "
            f"or ICEP), you MUST use the calculator's result of "
            f"**{result}** for that choice — do not substitute your own pick "
            f"between IEP and ICEP. For example, if you were leaning toward "
            f"ICEP but the calculator says IEP, go with **{result}**, as long "
            f"as that period is still valid for the member (receipt date within "
            f"its window). The calculator does NOT decide whether a non-Tier-1 "
            f"period (MA OEP, any SEP, AEP) applies — only the IEP-vs-ICEP "
            f"choice once you have established Tier-1 is the answer.")
        parts.append("")
    elif ep_calc and ep_calc.get("is_uncertain"):
        gap = ep_calc.get("part_d_lookup_gap") or "the contract number and/or PBP id could not be resolved"
        parts.append("## EP Calculator suggestion (IEP or ICEP — needs verification)")
        parts.append(
            "The Election Period Tool calculator was run, but the member's Part "
            f"D enrollment could NOT be determined because {gap}, so the PBP "
            "lookup was inconclusive. The calculator was therefore run BOTH "
            "ways — assuming Part D = Yes and Part D = No — and the two runs "
            "DISAGREE. That means the answer is either **IEP** or **ICEP**, "
            "but the tool cannot pick between them on its own.")
        parts.append("")
        parts.append(f"- **Calculator result: {ep_calc.get('message')}**")
        cands = ep_calc.get("candidate_results")
        if cands:
            parts.append(f"- Candidate periods: {', '.join(cands)}")
        if ep_calc.get("suggested_effective_date"):
            parts.append(
                f"- Candidate effective date: {ep_calc.get('suggested_effective_date')}")
        parts.append("")
        parts.append(
            "**How to apply this:** Do NOT present a single confirmed IEP/ICEP "
            f"answer. Tell the user the period is either IEP or ICEP and that "
            f"{gap} — that's what needs to be verified (e.g. in MARx or the "
            "BEQ API) to drive the Part D determination that decides between "
            "the two. Do not tell the AAR to re-verify a value that was "
            "already resolved; only the specific gap named above needs "
            "checking. Once it's confirmed, the tie-breaker can be resolved.")
        parts.append("")
    elif ep_calc and ep_calc.get("status") == "fail" and ep_calc.get("raw_result"):
        # The calculator ran successfully and produced a non-IEP/ICEP outcome
        # (the workbook's own free-text result, e.g. "SEP needed"). We deliberately
        # do NOT quote that raw workbook string to the model — it's an internal
        # calculator artifact, not a vetted finding. Instead we always frame this
        # as "could not confirm IEP vs ICEP, may need SEP" and, whenever any
        # optional-but-consulted input (group stamp date, Marx Part D activity
        # indicator, effective date, or Part D enrollment status) was blank,
        # name those fields explicitly — the fact that they're missing is
        # PRECISELY why the tool couldn't confirm Tier 1, and the model should
        # relay that instead of treating the result as a confident ruling.
        #
        # HOWEVER: those optional fields (group stamp date, Marx indicator) only
        # ever affect the IEP-vs-ICEP TIE-BREAK — they have no bearing on whether
        # the receipt date falls inside either Tier-1 window in the first place.
        # `tier1_window_check` is a deterministic, code-computed (not LLM-computed)
        # window test that is completely independent of those gaps. When it
        # conclusively shows the receipt date is outside BOTH windows, Tier-1 can
        # be ruled out with full confidence regardless of the data gaps, and that
        # must take priority over the "provisional" framing below — otherwise the
        # model hedges on a conclusion its own later arithmetic will confirm
        # anyway, producing the exact contradiction this block exists to prevent.
        data_gaps = ep_calc.get("data_gaps") or []
        window_check = ep_calc.get("tier1_window_check") or {}
        window_conclusive_outside = bool(window_check.get("outside_all"))
        parts.append("## EP Calculator finding: could not confirm IEP vs ICEP")

        if window_conclusive_outside:
            iep_w = window_check.get("iep_partd_window") or {}
            icep_w = window_check.get("icep_window")
            gap_clause = ""
            if data_gaps:
                gap_lines = "; ".join(
                    f"{g['description']} (cell {g['cell']})" for g in data_gaps
                )
                gap_clause = f" (it was missing {gap_lines})"
            window_clause = (
                f"IEP-for-Part-D window {iep_w.get('start')} to {iep_w.get('end')}"
            )
            if icep_w:
                window_clause += f", ICEP window {icep_w.get('start')} to {icep_w.get('end')}"
            parts.append(
                "The Election Period Tool calculator could not pick between IEP "
                f"and ICEP{gap_clause} — but that gap does **not** change the "
                "outcome here. The receipt date is deterministically outside "
                "**both** Tier-1 windows, computed directly from this member's "
                f"own entitlement dates: receipt date {window_check.get('receipt_date')} "
                f"vs. {window_clause}. The missing field(s) above would only "
                "affect WHICH of IEP or ICEP applies if the member were still "
                "inside one of these windows — they have no bearing on whether "
                "the receipt date falls inside either window, so this window "
                "determination is NOT provisional."
            )
            parts.append("")
            parts.append(
                "**How to apply this:** Tier-1 (IEP for Part D and ICEP) is "
                "RULED OUT for this member — confidently move down the "
                "hierarchy to the next period they could qualify for (a "
                "specific SEP, MA OEP, or AEP) and determine the answer from "
                "there. Do not hedge on Tier-1 pending the missing field(s) "
                "above; those fields only affect the IEP-vs-ICEP tie-break, "
                "never this window determination. Your own bottom line must "
                "match this — never lead with IEP or ICEP as the answer here."
            )
            parts.append("")
        elif data_gaps:
            gap_lines = "; ".join(
                f"{g['description']} (cell {g['cell']})" for g in data_gaps
            )
            parts.append(
                "The Election Period Tool calculator was run against this "
                "member's data but could **not confirm IEP vs ICEP — this "
                f"member may need SEP instead**. EP tool was missing required "
                f"field(s): {gap_lines}.")
            parts.append("")
            parts.append(
                "**How to apply this:** Do NOT tell the AAR that Tier 1 (IEP/"
                "ICEP) is ruled out, and do NOT name IEP or ICEP as a confident "
                "bottom line either. State plainly that IEP vs ICEP could not "
                "be confirmed and the member may need an SEP instead, name the "
                "specific missing field(s) listed above, and tell the AAR to "
                "verify those values (e.g. in MARx or the BEQ API) — the "
                "result may change once they are confirmed. If you evaluate "
                "other periods in the hierarchy for completeness, present them "
                "as alternates pending that verification, not as the settled "
                "answer.")
            parts.append("")
        else:
            parts.append(
                "The Election Period Tool calculator was run against this "
                "member's data, with every input it consults present — and it "
                "could **not confirm IEP vs ICEP; this member needs SEP "
                "instead**. No required fields were missing.")
            parts.append("")
            parts.append(
                "**How to apply this:** Do NOT name IEP or ICEP as the bottom "
                "line, the 'strongest' option, or something to 'verify and "
                "code' for this member, even provisionally. Move on to the "
                "NEXT period in the hierarchy the member could actually "
                "qualify for (a specific SEP, MA OEP, or AEP) and determine "
                "the answer from there. If you still want to show the "
                "IEP-for-Part-D or ICEP window math for transparency, that is "
                "fine — but it must conclude 'outside the window' and must "
                "never be contradicted by the bottom line.")
            parts.append("")
    elif ep_calc and ep_calc.get("error"):
        # Not appended to the model-facing block (out of IEP/ICEP scope), but
        # recorded in the audit for verification.
        logger.info("EP calculator not used: %s", ep_calc.get("error"))

    if not any_loaded:
        return None, audit

    return "\n".join(parts).strip(), audit

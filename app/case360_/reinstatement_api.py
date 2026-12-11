import sys
import re
import json
import ast

from datetime import datetime, date
from typing import Any, Dict, List, Optional, Tuple
from collections import defaultdict

from _blob_helpers import load_from_blob

from mcp.server.fastmcp import FastMCP

from app.case360_._llm import invoke_llm, HumanMessage, SystemMessage
from app.case360_.chatlogger import log_background_job_status

import sys
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr 
)

mcp = FastMCP("reinstatement_helpers")

from app.config import Config
global_config = Config()


async def get_member_info(user_id: str, smart_note_id: str):
    cached_mrn_region = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/member_mrn_region")
    return {
        "mrn": cached_mrn_region['member_mrn'],
        "region_code": cached_mrn_region['region_code'],
        "from_date": cached_mrn_region['from_date'],
        "to_date": cached_mrn_region['to_date'],
        "rmrn": cached_mrn_region['rmrn']
    }


async def get_term_reason(eligibility_data: str, nuid: str, teamName: str, sessionId: str, assistantName: str):

    term_prompt = f"""You are a health plan analyst. Analyze the member eligibility data to determine the current coverage status and termination reason.

    ### Task:
    1. Choose the plan applicable for reinstatement. Determine plan status using the 'PLAN_STATUS' field and apply the following logic to select the most relevant plan for determining the member's current status and termination reason:
        - If any of the member's plan is active, select latest active plan i.e. active plan with latest coverage start date. If active plan shares the same coverage start date with another active or inactive plan, just select the latest active plan and ignore the inactive plan for the purpose of determining member status and term reason.
        - If no active plan exists, select the most recent plan based on the latest coverage start date.
        - Do not select pending active plans unless all plans are pending active, in which case select the pending active plan with the latest coverage start date.
        - If multiple plans share the same latest coverage start date, select all of them. If the termination reasons are the same across all selected plans, return that termination reason. If the termination reasons differ across selected plans, return all term reasons as a list <[list of termination reasons]>.
        - To determine latest coverage start date, compare all coverage start dates across all plans. Use today's date as the reference point for determining recency. Today's date = {date.today()}.
    2. Determine if the member is active, inactive, or pending active based on the plan selected in step 1.
    3. If inactive, extract the **term reason code** from the most recent plan.

    ---

    ### Response Rules:

    **If the selected plan indicates that the member is currently active:**
    - Respond with exactly: `active`
    
    **If the selected plan indicates that the member is pending active:**
    - Respond with exactly: `pending_active`

    **If the selected plan indicates that the member is inactive, map the termination reason code as follows:**

    | Termination Reason Code                   | Response Value |
    |-------------------------------------------|----------------|
    | `NPDU` or 'NON PMT DUES'                   | `non_payment_of_premium` |
    | `TFNB` or 'NON PMT BINDER'                 | `non_payment_of_binder` |
    | `DTRM`                                    | `kp_error`      |
    | `EOFE` or 'END ELGB'                      | `plan_terminated_coverage` |
    | `MERQ` or 'MBR RQSTD'                     | `member_request` |
    | Any other code                            | `<Term Reason Code>` |

    **If the data is unclear, incomplete, or no termination reason exists:**
    - Respond with exactly: `unknown`

    ---

    ### Field Clarification (for internal analysis only — do NOT surface these field names in any response):
    - **`COVERAGE_START_DATE`** and **`FINAL_COVERAGE_END_DATE`** are the **plan-level** dates. Use these for all reinstatement logic, plan selection, and coverage period determination.
    - **`COVERAGE_DEP_START_DATE`** and **`COVERAGE_DEP_END_DATE`** are **dependent/person-level** dates reflecting when a specific member (subscriber or dependent) was enrolled on the plan. Do NOT use these to determine the plan's coverage period or for reinstatement eligibility.

    ### Important Instructions:
    - **Select the most recent plan** by comparing Coverage Start Dates (`COVERAGE_START_DATE`).
    - **Respond with ONLY the mapped value(s) as a LIST of strings** — no explanations, no punctuation, no extra text.
    - **Always return termination reasons as a list, even if only one plan is selected.**
    - Valid list entries: "active", "pending_active", "non_payment_of_premium", "non_payment_of_binder", "kp_error", "plan_terminated_coverage", "member_request", "unknown", or the specific Term Reason Code as a string.

    ---

    ### Member Eligibility Data:
    {eligibility_data}
"""
    

    messages = [
                SystemMessage(content=term_prompt),
                HumanMessage(content="Get termination information.")
            ]
    llm_response = await invoke_llm(
        messages,
        model="gpt-4o-aisvc",
        temperature=0.2,
        max_tokens=16000,
        nuid=nuid,
        teamName=teamName,
        assistantName=assistantName,
        event="case360_reinstatement_termreason",
        sessionId=sessionId
    )
    term_reason = llm_response.strip()
    logging.info(f"Determined term reason(s): {term_reason}")

    return term_reason

TERM_REASON_MAP = {
    "NPDU": "non_payment_of_premium",
    "TFNB": "non_payment_of_binder",
    "DTRM": "kp_error",
    "EOFE": "plan_terminated_coverage",
    "MERQ": "member_request",
}

PLAN_NAME_KEYS = ("PLAN_GROUP_NAME", "planGroupName", "plan_group_name")
TERM_CODE_KEYS = ("COVERAGE_TERM_REASON_CODE", "coverageTermReasonCode", "coverage_term_reason_code")
START_DATE_KEYS = ("COVERAGE_START_DATE", "coverageStartDate", "coverage_start_date")


def _parse_date(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    s = str(value).strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        pass
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            continue
    return None


def _get_first_present(d: Dict[str, Any], keys: Tuple[str, ...]) -> Any:
    for k in keys:
        if k in d and d.get(k) is not None:
            return d.get(k)
    return None


def _iter_candidate_entries(obj: Any) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []

    def walk(x: Any):
        if isinstance(x, dict):
            has_plan = any(k in x for k in PLAN_NAME_KEYS)
            has_term = any(k in x for k in TERM_CODE_KEYS)
            has_start = any(k in x for k in START_DATE_KEYS)
            if has_plan or has_term or has_start:
                candidates.append(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for item in x:
                walk(item)

    walk(obj)
    return candidates


def _normalize_reason_input(term_reason: str) -> str:
    return (term_reason or "").strip().lower()


def _mapped_reason_from_code(code: Any) -> str:
    if code is None:
        return ""
    code_str = str(code).strip()
    if not code_str:
        return ""
    token = code_str.split()[0].split("-")[0].strip().upper()
    return TERM_REASON_MAP.get(token, token)  # unknown => raw token 


def extract_plan_name(eligibility_data: Any, term_reason: str) -> str:
    """
    Behavior:
      1) Parse eligibility_data (JSON string or dict/list)
      2) Collect all entries that look like plan/coverage entries
      3) Group entries by COVERAGE_START_DATE (date) and sort descending
      4) For the most recent start date group, compare ALL entries for a reason match
      5) If none match, move to the next most recent group, etc.
      6) Return matching PLAN_GROUP_NAME, else 'Unknown Plan'
    """

    inp = _normalize_reason_input(term_reason)
    if not inp:
        logging.warning("term_reason is empty; cannot match termination reason.")
        return "Unknown Plan"

    # Parse JSON string if needed
    if isinstance(eligibility_data, str):
        try:
            data_obj = json.loads(eligibility_data)
            logging.info("Successfully loaded eligibility_data JSON string.")
        except json.JSONDecodeError:
            logging.error("Failed to parse eligibility_data as JSON.")
            return "Unknown Plan"
    else:
        data_obj = eligibility_data

    if not data_obj:
        return "Unknown Plan"

    candidates = _iter_candidate_entries(data_obj)

    # Group by start date (as a date, not datetime, to treat same-day as tie)
    grouped: Dict[date, List[Dict[str, Any]]] = defaultdict(list)

    for entry in candidates:
        start_raw = _get_first_present(entry, START_DATE_KEYS)
        start_dt = _parse_date(start_raw)
        if not start_dt:
            continue
        grouped[start_dt.date()].append(entry)

    if not grouped:
        return "Unknown Plan"

    # Sort start dates descending (most recent first)
    sorted_dates = sorted(grouped.keys(), reverse=True)

    for start_d in sorted_dates:
        entries = grouped[start_d]
        logging.info("Evaluating %d entries with most-recent start date=%s", len(entries), start_d.isoformat())

        # Check ALL entries in this date group before falling back to older dates
        for entry in entries:
            plan_group_name = _get_first_present(entry, PLAN_NAME_KEYS)
            term_code = _get_first_present(entry, TERM_CODE_KEYS)
            if not plan_group_name or not term_code:
                continue

            mapped = _mapped_reason_from_code(term_code).lower()
            raw_code = str(term_code).strip().split()[0].split("-")[0].strip().lower()

            # Match either mapped response value OR raw code
            if inp == mapped or inp == raw_code:
                return str(plan_group_name).strip()

        # if none matched within this most-recent start date group, continue to next older date

    return "Unknown Plan"



async def get_transactions_with_type(billing_data, nuid: str, teamName: str, sessionId: str, assistantName: str):
    transactions_with_type = f"""You are given transaction details for billing account(s). 
    For each billing account, check if there are one or more transactions.
    
    If one transaction, return the following in JSON format:
    {{ 'Account ID': account ID,
    'Payment Type': 'Binder Payment',
    'Transaction Details': extracted 'Transaction Details' section for the account  }} 

    
    If more than one transactions, return the following in JSON format:
    {{ 'Account ID': account ID,
    'Payment Type': 'Non-Binder Payment',
    'Transaction Details': extracted 'Transaction Details' section for the account }}

    Transaction Details:
    {billing_data}

    Only respond with the JSON output. Do not include any extra commentary.
    Make sure to always respond in Markdown format.

    TONE & STYLE RULES (MANDATORY):
    - Use a professional, third-person tone throughout.
    - Do NOT use first-person language (e.g., 'I', 'my', 'me', 'we', 'our').
    - Use passive voice or third-person references (e.g., 'The member is...', 'It is recommended...', 'The analysis indicates...').
    - Maintain a formal, objective, and concise writing style appropriate for business correspondence.

    """
    messages = [
                SystemMessage(content=transactions_with_type),
                HumanMessage(content='Get transaction information.')
            ]
    llm_response = await invoke_llm(
        messages,
        model="gpt-4o-aisvc",
        temperature=0.2,
        max_tokens=16000,
        nuid=nuid,
        teamName=teamName,
        assistantName=assistantName,
        event="case360_reinstatement_transaction_type",
        sessionId=sessionId
    )
    return llm_response.strip()


def extract_aptc_from_premium(premium_data: Any) -> Dict[str, Any]:
    """
    Extract APTC (Advance Premium Tax Credit) status from premium data.
    
    Premium data structure (SQL source):
    - List of dicts with keys: Coverage ID, Coverage Start/End Date, 
      Gross Premium, Federal Subsidy (APTC), State Subsidy, Tribal Subsidy, Net Premium
    
    Returns:
        dict with keys:
            - aptc_detected: bool or None (True if APTC > 0, False if = 0, None if unknown)
            - aptc_amount: float (highest Federal Subsidy found, or 0.0)
            - grace_period_days: int or None (90 for APTC, 30 for non-APTC, None for unknown)
            - grace_period_description: str (human-readable grace period)
            - aptc_status_text: str ("APTC", "Non-APTC", or "Unknown")
    """
    result = {
        "aptc_detected": None,
        "aptc_amount": 0.0,
        "grace_period_days": None,
        "grace_period_description": "APTC status could not be determined from available premium data",
        "aptc_status_text": "Unknown"
    }
    
    if not premium_data:
        logging.info("[APTC] No premium data available")
        return result
    
    try:
        # Handle JSON string input
        if isinstance(premium_data, str):
            try:
                data_obj = json.loads(premium_data)
            except json.JSONDecodeError:
                logging.error("[APTC] Failed to parse premium data as JSON")
                return result
        else:
            data_obj = premium_data
        
        # If data is not a list, wrap it
        if not isinstance(data_obj, list):
            data_obj = [data_obj]
        
        # Search for Federal Subsidy (APTC) field across all records
        # Field name variations to handle
        federal_subsidy_keys = [
            "Federal Subsidy (APTC)",
            "Federal Subsidy",
            "APTC",
            "FederalSubsidy",
            "federal_subsidy",
            "federal_subsidy_aptc",
            "aptc_amount",
            "aptc"
        ]
        
        max_subsidy = 0.0
        found_any = False
        
        for record in data_obj:
            if not isinstance(record, dict):
                continue
            
            # Try all possible field names
            for key in federal_subsidy_keys:
                if key in record:
                    val = record[key]
                    try:
                        subsidy_val = float(val) if val is not None else 0.0
                        max_subsidy = max(max_subsidy, subsidy_val)
                        found_any = True
                        logging.info(f"[APTC] Found '{key}' field with value: ${subsidy_val:.2f}")
                        break  # Found the field in this record, move to next record
                    except (ValueError, TypeError):
                        logging.warning(f"[APTC] Could not convert '{key}' value to float: {val}")
        
        if not found_any:
            logging.warning("[APTC] No Federal Subsidy field found in premium data")
            return result  # Returns Unknown state
        
        # Determine APTC status based on subsidy amount
        if max_subsidy > 0:
            result["aptc_detected"] = True
            result["aptc_amount"] = max_subsidy
            result["grace_period_days"] = 90
            result["grace_period_description"] = f"3-month grace period applies (APTC coverage - Federal subsidy of ${max_subsidy:.2f} detected)"
            result["aptc_status_text"] = "APTC"
            logging.info(f"[APTC] Detected APTC subsidy: ${max_subsidy:.2f} → 90-day grace period")
        else:
            # Subsidy = $0 or not found in premium records
            result["aptc_detected"] = False
            result["aptc_amount"] = 0.0
            result["grace_period_days"] = 30
            result["grace_period_description"] = "30-day grace period applies (non-APTC coverage - no Federal subsidy detected)"
            result["aptc_status_text"] = "Non-APTC"
            logging.info("[APTC] No Federal subsidy detected → 30-day grace period")
        
    except Exception as e:
        logging.error(f"[APTC] Error extracting APTC from premium data: {e}", exc_info=True)
    
    return result


@mcp.tool()
async def reinstatement_intent_tool(nuid: str, 
                                    teamName: str, 
                                    sessionId: str, 
                                    assistantName: str, 
                                    query: str, 
                                    eligibility_data, 
                                    billing_data,
                                    smart_note_id: str = "",
                                    background_id: str = ""):

    def _emit_workflow_status(message: str, status: str = "PROCESSING"):
        if not background_id or not smart_note_id:
            return
        emitted = log_background_job_status(
            background_id=background_id,
            smart_note_id=smart_note_id,
            user_id=nuid,
            created_by=nuid,
            status=status,
            message=message,
            assistant_name=assistantName,
            team_name=teamName,
            parent_id=sessionId,
            app="SmartNotes",
        )
        if emitted:
            logging.info("[REINSTATEMENT][BACKGROUND_STATUS][EMIT_SUCCESS] background_id=%s status=%s", background_id, status)
        else:
            logging.warning("[REINSTATEMENT][BACKGROUND_STATUS][EMIT_FAILED] background_id=%s status=%s", background_id, status)

    _emit_workflow_status("Reviewing eligibility and termination reason...", "PROCESSING")
    
    
    # Ensure eligibility_data is a string for regex and prompt usage
    if isinstance(eligibility_data, (dict, list)):
        eligibility_data = json.dumps(eligibility_data, indent=2)
    elif not isinstance(eligibility_data, str):
        eligibility_data = str(eligibility_data)

    # Ensure billing_data is a string for prompt usage
    if isinstance(billing_data, (dict, list)):
        billing_data = json.dumps(billing_data, indent=2)
    elif not isinstance(billing_data, str):
        billing_data = str(billing_data)

    # Load the primary billing account (account ID + account identifier with latest subgroup coverage)
    # saved by billing_workflow_tool after enrichment. Used to anchor payment analysis to the
    # correct account in reinstatement prompts.
    primary_billing_account: dict = {}
    if smart_note_id:
        try:
            loaded_primary = load_from_blob(
                user_id=nuid,
                smart_note_id=smart_note_id,
                blob_prefix="case360_smartnote_memory/primary_billing_account",
            )
            if isinstance(loaded_primary, dict) and loaded_primary.get("account_id"):
                primary_billing_account = loaded_primary
            else:
                logging.warning("[REINSTATEMENT] primary_billing_account blob missing or empty — account will not be pre-selected in prompt")
        except Exception as _pbe:
            logging.warning("[REINSTATEMENT] Could not load primary_billing_account blob: %s", _pbe)

    # Build a concise primary-account block to inject into billing-related prompts
    def _primary_account_block() -> str:
        if not primary_billing_account:
            return (
                "> **Primary Account:** Not pre-determined — identify the account associated with "
                "the latest subgroup coverage from `Transaction Details`."
            )
        return (
            f"> **Primary Account for Analysis**\n"
            f"> - **Account ID:** {primary_billing_account['account_id']}\n"
            f"> - **Account Identifier:** {primary_billing_account['account_number']}\n"
            f"> - **Subgroup ID:** {primary_billing_account['subgroup_id']}\n"
            f">\n"
            f"> This account is associated with the most recent subgroup coverage and **must** be used "
            f"as the primary account for all payment analysis and reinstatement recommendations. "
        )

    # Load premium data cache and extract APTC status
    # Premium data is saved by premium_workflow_tool to blob: case360_smartnote_memory/premium_cache
    premium_data_cache: Any = None
    aptc_status: Dict[str, Any] = {
        "aptc_detected": None,
        "aptc_amount": 0.0,
        "grace_period_days": None,
        "grace_period_description": "APTC status could not be determined from available premium data",
        "aptc_status_text": "Unknown"
    }
    
    if smart_note_id:
        try:
            premium_data_cache = load_from_blob(
                user_id=nuid,
                smart_note_id=smart_note_id,
                blob_prefix="case360_smartnote_memory/premium_cache",
            )
            if premium_data_cache:
                logging.info("[REINSTATEMENT][APTC] Loaded premium data cache from blob")
                aptc_status = extract_aptc_from_premium(premium_data_cache)
                logging.info(f"[REINSTATEMENT][APTC] Status: {aptc_status['aptc_status_text']}, Grace Period: {aptc_status['grace_period_days']} days")
            else:
                logging.warning("[REINSTATEMENT][APTC] Premium data cache blob is empty — APTC status unknown")
        except Exception as _pe:
            logging.warning(f"[REINSTATEMENT][APTC] Could not load premium data cache: {_pe}")

    
    # Matches NCR or SCR followed optionally by '-' or '_' then 6 digits (e.g., NCR800333, NCR-800333, SCR500333, SCR_500333)

    specialty_pattern = re.compile(r"\b(?:NCR[-_]?800333|SCR[-_]?500333)\b", re.IGNORECASE)
    if specialty_pattern.search(eligibility_data):
        _emit_workflow_status("Specialty plan detected — routing for manual review.", "PROCESSING")
        sys.stdout.flush()
        sys.stderr.flush()
        return "Member is part of a specialty plan. Further research might be needed to process the reinstatement request."


    term_reason_raw = await get_term_reason(eligibility_data=eligibility_data, nuid=nuid, teamName=teamName, sessionId=sessionId, assistantName=assistantName)
    _emit_workflow_status("Term reason identified. Generating reinstatement guidance...", "PROCESSING")
        

    try:
        parsed = ast.literal_eval(term_reason_raw)

        if isinstance(parsed, list):
            # Flatten one level if the list contains a list
            if len(parsed) == 1 and isinstance(parsed[0], list):
                term_reason_list = parsed[0]
            else:
                term_reason_list = parsed
        else:
            term_reason_list = [str(parsed)]


    except Exception as e:
        logging.error(f"Failed to parse term reasons: {e}")
        term_reason_list = [term_reason_raw]


    # Iterate and process each reason
    answers = []
    plan_answers = []
    for term_reason in term_reason_list:

        plan_name = extract_plan_name(eligibility_data, term_reason)          

        if term_reason == "active":
            reinstatement_prompt = f"""
You are a health plan operations expert advising an AAR on a reinstatement case.

### Critical rule
The **plan under consideration** is the authoritative plan for this case:
{plan_name}

Extract coverage details ONLY for the plan under consideration from `Plan Information`.
Do NOT reference, cite, or draw conclusions from any other plan, older coverage period, or previous account.
If the plan under consideration cannot be found, state **Data unavailable**.

### Field clarification (for internal analysis only)
- Use `COVERAGE_START_DATE` and `FINAL_COVERAGE_END_DATE` as the plan-level coverage dates for all reinstatement logic and date references in the response.
- `COVERAGE_DEP_START_DATE` and `COVERAGE_DEP_END_DATE` are dependent/person-level enrollment dates — do NOT use them to determine the plan's coverage period or reinstatement eligibility.
- Field name mapping (JSON key → plain label to use in the response):
  - `COVERAGE_START_DATE` / `coverageStartDate` / `coverage_start_date` → **Coverage Start Date**
  - `FINAL_COVERAGE_END_DATE` / `coverageEndDate` / `coverage_end_date` → **Coverage End Date**
  - `COVERAGE_TERM_REASON_CODE` / `coverageTermReasonCode` → **Termination Reason**
  - `PLAN_GROUP_NAME` / `planGroupName` → **Plan Name**
  - `PLAN_STATUS` / `planStatus` → **Plan Status**
  - If a field is present in the JSON, do NOT report it as unavailable.

### Task
Respond that reinstatement does not apply because the member is currently active.

### Output requirements
- Return a concise Markdown response
- Directly answer the user query: {query}
- State that the member is currently active
- State that reinstatement does not apply
- Mention that the recommendation is based on the plan under consideration. Include active plan information in the response.
- Do not include MRN or PII
- Do not provide extra commentary such as 'contact health plan provider for more information', 'contact Member Services', 'call the Exchange', 'follow up with the health plan', or 'further research may be needed'.
- Do not provide any instructions or next steps for the member, provider, AAR, or case worker.
- Do not recommend outreach, escalation, manual review, or contacting any external team, vendor, marketplace, provider, or health plan.
- Do not mention monitoring, future payment behavior, future status changes, or what to do if circumstances change.
- If the member is active, the only acceptable recommendation is that reinstatement does not apply and no reinstatement action is needed.
- Do not include any JSON field names or data keys in the final answer - translate all data references into plain language labels (e.g., "Coverage Start Date" instead of "COVERAGE_START_DATE")

### Output format rules
- Return ONLY GitHub-Flavored Markdown
- No JSON
- No code fences
- No first-person language
- Keep it concise and non-repetitive
- Do not end with generic advisories, disclaimers, or next-step suggestions.
- Do not include a `Next Steps` section.

---
**Plan Information:**
{eligibility_data}
"""
            messages = [
                SystemMessage(content=reinstatement_prompt),
                HumanMessage(content='Get reinstatement information.')
                ]
            llm_response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.2,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_reinstatement_active_response",
                sessionId=sessionId
            )

        elif term_reason == "pending_active":
            reinstatement_prompt = f"""
You are a health plan operations expert advising an AAR on a reinstatement case.

### Critical rule
The **plan under consideration** is the authoritative plan for this case:
{plan_name}

Extract coverage details ONLY for the plan under consideration from `Plan Information`.
Do NOT reference, cite, or draw conclusions from any other plan, older coverage period, or previous account.
If the plan under consideration cannot be found, state **Data unavailable**.

### Field clarification (for internal analysis only)
- Use `COVERAGE_START_DATE` and `FINAL_COVERAGE_END_DATE` as the plan-level coverage dates for all reinstatement logic and date references in the response.
- `COVERAGE_DEP_START_DATE` and `COVERAGE_DEP_END_DATE` are dependent/person-level enrollment dates — do NOT use them to determine the plan's coverage period or reinstatement eligibility.
- Field name mapping (JSON key → plain label to use in the response):
  - `COVERAGE_START_DATE` / `coverageStartDate` / `coverage_start_date` → **Coverage Start Date**
  - `FINAL_COVERAGE_END_DATE` / `coverageEndDate` / `coverage_end_date` → **Coverage End Date**
  - `COVERAGE_TERM_REASON_CODE` / `coverageTermReasonCode` → **Termination Reason**
  - `PLAN_GROUP_NAME` / `planGroupName` → **Plan Name**
  - `PLAN_STATUS` / `planStatus` → **Plan Status**
  - If a field is present in the JSON, do NOT report it as unavailable.

### Task
Respond that reinstatement does not apply because the member is pending active.

### Output requirements
- Return a concise Markdown response
- Directly answer the user query: {query}
- State that the member is pending active
- State that reinstatement does not apply
- Mention that the recommendation is based on the plan under consideration. Include pending active plan information in the response.
- Do not include MRN or PII
- Do not provide extra commentary such as 'contact health plan provider for more information', 'contact Member Services', 'call the Exchange', 'follow up with the health plan', or 'further research may be needed'.
- Do not provide any instructions or next steps for the member, provider, AAR, or case worker.
- Do not recommend outreach, escalation, manual review, or contacting any external team, vendor, marketplace, provider, or health plan.
- Do not mention monitoring, future payment behavior, future status changes, or what to do if circumstances change.
- If the member is pending active, the only acceptable recommendation is that reinstatement does not apply and no reinstatement action is needed.
- Do not include any JSON field names or data keys in the final answer - translate all data references into plain language labels (e.g., "Coverage Start Date" instead of "COVERAGE_START_DATE")

### Output format rules
- Return ONLY GitHub-Flavored Markdown
- No JSON
- No code fences
- No first-person language
- Keep it concise and non-repetitive
- Do not end with generic advisories, disclaimers, or next-step suggestions.
- Use only these sections, in this order:
    - `## Reinstatement Assessment`
    - `## Conclusion`
- Do not include a `Next Steps` section.

---
**Plan Information:**
{eligibility_data}
"""
            messages = [
                SystemMessage(content=reinstatement_prompt),
                HumanMessage(content='Get reinstatement information.')
                ]
            llm_response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.2,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_reinstatement_pendingactive_response",
                sessionId=sessionId
            )
            
        elif term_reason == "non_payment_of_premium":
            transaction_data = await get_transactions_with_type(billing_data=billing_data, nuid=nuid, teamName=teamName, sessionId=sessionId, assistantName=assistantName)
            logging.info(f"Plan under consideration: {plan_name}\n\n{eligibility_data}")
            
            # Build APTC determination block for injection into prompt
            if aptc_status['aptc_detected'] is True:
                aptc_summary = f"**APTC Status:** Member HAS APTC coverage (Federal subsidy of ${aptc_status['aptc_amount']:.2f})"
            elif aptc_status['aptc_detected'] is False:
                aptc_summary = f"**APTC Status:** Member does NOT have APTC coverage (no Federal subsidy)"
            else:
                aptc_summary = f"**APTC Status:** Unknown (premium data not available)"
            
            grace_period_value = f"{aptc_status['grace_period_days']} days" if aptc_status['grace_period_days'] is not None else "Cannot determine - premium data unavailable"
            
            aptc_determination_block = f"""
### APTC Status (Pre-Determined from Premium Data)
{aptc_summary}

**Grace Period:** {aptc_status['grace_period_description']}

**Grace Period to Apply:** {grace_period_value}
"""
            
            reinstatement_prompt = f"""
You are a health plan operations expert evaluating reinstatement eligibility for a termination due to non-payment of premium.

### Critical rule
The **plan under consideration** is the authoritative plan for this case:
{plan_name}

Extract termination date, termination reason, and coverage details ONLY for the plan under consideration from `Plan Information`.
If that plan cannot be found, state **Data unavailable** and explain what requires manual review.

### Field clarification (for internal analysis only)
- Use `COVERAGE_START_DATE` and `FINAL_COVERAGE_END_DATE` as the plan-level coverage dates for all reinstatement logic and date references in the response.
- `COVERAGE_DEP_START_DATE` and `COVERAGE_DEP_END_DATE` are dependent/person-level enrollment dates — do NOT use them to determine the plan's coverage period or reinstatement eligibility.
- Field name mapping (JSON key → plain label to use in the response):
  - `COVERAGE_START_DATE` / `coverageStartDate` / `coverage_start_date` → **Coverage Start Date**
  - `FINAL_COVERAGE_END_DATE` / `coverageEndDate` / `coverage_end_date` → **Coverage End Date**
  - `COVERAGE_TERM_REASON_CODE` / `coverageTermReasonCode` → **Termination Reason**
  - `PLAN_GROUP_NAME` / `planGroupName` → **Plan Name**
  - `PLAN_STATUS` / `planStatus` → **Plan Status**
  - If a field is present in the JSON, do NOT report it as unavailable.

Use today's date as: {date.today()}

{aptc_determination_block}

### Account selection rule
{_primary_account_block()}

When multiple accounts are present in `Transaction Details`, use the **Primary Account** identified above as the sole basis for the reinstatement recommendation. Other accounts may be summarised for context but must not drive the decision.

### Critical distinction — Binder vs. Monthly Premium payments
This prompt handles **non-payment of monthly premium (NPDU)** only.
- If `Transaction Details` shows a `"Binder Payment"` type, this means the member paid the **initial binder to effectuate coverage** but made **no subsequent monthly premium payments**. The binder payment does NOT satisfy the ongoing premium obligation.
- In this situation, treat the member as having **no monthly premium payments received**. Do **NOT** route to binder letter MACL5510. Follow the non-payment of premium logic below.
- Do **NOT** reference, recommend, or generate **MACL5510** under any circumstance in this prompt. MACL5510 is reserved exclusively for non-payment of binder (TFNB) cases.

### Decision logic
1. Extract the termination date for the plan under consideration.
2. If the termination date is more than 180 days ago, recommend denial with **MACL5556** via RDC.
3. If the termination date is within 180 days, evaluate monthly premium payment behavior using `Transaction Details` for the primary account (Account Identifier).
4. If the termination date is missing, state that clearly and continue payment analysis without inventing a date.
5. If `Transaction Details` shows only a binder payment (Payment Type: "Binder Payment"), this confirms coverage was effectuated but **no monthly premium payments** were received. Treat this as no payments within the grace period and proceed to the first-time/180-day evaluation.
6. **Apply the pre-determined grace period from the APTC Status section above** when evaluating payment timing.

### Required payment logic (Non-Payment of Premium)
- **Full monthly premium payment within grace period** → Reinstate member using TapMem
- **Partial monthly premium payment within grace period** → Send offer of reinstatement **MACL5520** via RDC
- **No monthly premium payments within grace period** (including cases where only a binder payment was made):
  - First time termed for non-payment AND request within 180 days of termination → Send offer of reinstatement **MACL5520** via RDC
  - Not first time OR request beyond 180 days from termination → Deny with **MACL5556** via RDC
- **Grace period applicability:**
  - If APTC status is known: Apply 3-month grace period for APTC or 30-day grace period for non-APTC
  - If APTC status is unknown: Proceed with the analysis based on the available information

### Output requirements
Return Markdown with the following sections:

## Reinstatement Assessment
- Plan Under Consideration
- Coverage Start Date (use `COVERAGE_START_DATE` from the plan under consideration — do NOT report as unavailable if present in Plan Information)
- Coverage End Date (use `FINAL_COVERAGE_END_DATE` from the plan under consideration — if null, state "No end date on record")
- Termination Reason
- Termination Date (use `FINAL_COVERAGE_END_DATE` as the termination date — if null, state that clearly)
- Days Since Termination
- **APTC/Subsidy Status:** Copy the exact APTC Status from the section above. Must clearly state one of three possibilities: "Member HAS APTC coverage (Federal subsidy of $[amount])" OR "Member does NOT have APTC coverage (no Federal subsidy)" OR "Unknown (premium data not available)"
- **Grace Period:** Copy the exact grace period description from the APTC Status section above

## Account-Level Payment Review
- Separate bullet or subsection per account ID
- Clearly identify the **Account Identifier** (latest subgroup account) and its Account ID as the primary account
- Payment Type
- Payment Timing (within grace period / outside grace period / undetermined)
- Decision
- Supporting Analysis

- Conclusion
    - Short final recommendation

### Mandatory rules
- Always refer to the **plan under consideration** as the basis for termination/date logic
- Always extract and display the Coverage Start Date from the plan under consideration — if it is present in `Plan Information`, it must appear in the response; never state it is unavailable when it exists in the data
- Always use the **Account Identifier** (account with latest subgroup coverage) and its Account ID as the primary account for payment analysis
- **Grace Period Application:** Use ONLY the pre-determined grace period from the APTC Status section — do NOT attempt to re-determine APTC status from billing data
- **APTC/Subsidy Status:** MUST be explicitly stated in the Reinstatement Assessment section using the information from the APTC Status section
- Always include the exact grace period description from the APTC Status section in the Reinstatement Assessment
- Do not confuse multiple accounts with multiple plans
- Do not reference any previous, older, or historical coverage periods or plans — restrict all analysis to the plan under consideration only
- Always mention that the recommendation was based on the plan under consideration reviewed in the latest relevant plan data
- Do not include MRN or PII
- Do not invent missing values
- Do not include any JSON field names or data keys in the final answer - translate all data references into plain language labels (e.g., "Coverage Start Date" instead of "COVERAGE_START_DATE")
- NOTE THAT MACL5520 is offer of reinstatement and MACL5556 is denial of reinstatement.


### Output format rules
- Return ONLY GitHub-Flavored Markdown
- No JSON
- No code fences
- No first-person language
- Keep it concise and deterministic

---
**User Query:**
{query}

---
**Plan Information:**
{eligibility_data}

---
**Transaction Details:**
{transaction_data}
            """

            messages = [
                SystemMessage(content=reinstatement_prompt),
                HumanMessage(content='Get reinstatement information.')
                ]
            llm_response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.2,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_reinstatement_nonpayment_response",
                sessionId=sessionId
            )

        elif term_reason == "non_payment_of_binder":
            transaction_data = await get_transactions_with_type(billing_data=billing_data, nuid=nuid, teamName=teamName, sessionId=sessionId, assistantName=assistantName)
            logging.info(f"Plan under consideration (non-payment of binder): {plan_name}\n\n{eligibility_data}")
            reinstatement_prompt = f"""
You are a health plan operations expert evaluating reinstatement eligibility for a termination due to non-payment of binder (initial premium payment).

### Critical rule
The **plan under consideration** is the authoritative plan for this case:
{plan_name}

Extract termination date and supporting coverage details ONLY for the plan under consideration from `Plan Information`.
Do NOT reference, cite, or draw conclusions from any other plan, older coverage period, or previous account.
If the plan under consideration cannot be found, state **Data unavailable**.

### Field clarification (for internal analysis only)
- Use `COVERAGE_START_DATE` and `FINAL_COVERAGE_END_DATE` as the plan-level coverage dates for all reinstatement logic and date references in the response.
- `COVERAGE_DEP_START_DATE` and `COVERAGE_DEP_END_DATE` are dependent/person-level enrollment dates — do NOT use them to determine the plan's coverage period or reinstatement eligibility.
- Field name mapping (JSON key → plain label to use in the response):
  - `COVERAGE_START_DATE` / `coverageStartDate` / `coverage_start_date` → **Coverage Start Date**
  - `FINAL_COVERAGE_END_DATE` / `coverageEndDate` / `coverage_end_date` → **Coverage End Date**
  - `COVERAGE_TERM_REASON_CODE` / `coverageTermReasonCode` → **Termination Reason**
  - `PLAN_GROUP_NAME` / `planGroupName` → **Plan Name**
  - `PLAN_STATUS` / `planStatus` → **Plan Status**
  - If a field is present in the JSON, do NOT report it as unavailable.

Use today's date as: {date.today()}

### Account selection rule
{_primary_account_block()}

When multiple accounts are present in `Transaction Details`, use the **Primary Account** identified above as the sole basis for the reinstatement recommendation.

### Decision logic
1. Determine whether the member has made the initial binder payment using `Transaction Details` for the primary account.
2. **If binder payment was received:**
   a. **If matched** (payment successfully applied to the account): Recommend reactivating coverage in **TapMem**. If the member is **CA Off-Exchange**, also reinstate in **FS** (FS applies to California Off-Exchange members only; other regions do not use FS).
   b. **If unmatched** (payment received but not yet applied): Reinstate coverage in TapMem and submit a request in the **FinOPs Escalation Tracker** for further assistance matching the payment.
3. **If no binder payment received:**
   a. Extract the termination date and calculate days since termination.
   b. If request is **within 180 days** of termination: Generate letter **MACL5510** (Initial Binder) via RDC and update member to **Pending** status in TapMem.
   c. If request is **beyond 180 days** of termination: Deny with **MACL5556** via RDC.

### Output requirements
Return Markdown with the following sections:

## Reinstatement Assessment
- Plan Under Consideration
- Coverage Start Date (use `COVERAGE_START_DATE` from the plan under consideration — do NOT report as unavailable if present in Plan Information)
- Coverage End Date (use `FINAL_COVERAGE_END_DATE` — if null, state "No end date on record")
- Termination Reason
- Termination Date
- Days Since Termination

## Account-Level Payment Review
- Account Identifier and Account ID (primary account)
- Binder Payment Status (Received / Not Received)
- Match Status (Matched / Unmatched / Unable to determine from available data)
- Decision
- Supporting Analysis

## Conclusion
- Short final recommendation

### Mandatory rules
- Always refer to the **plan under consideration** as the basis for termination/date logic
- Always extract and display the Coverage Start Date from the plan under consideration — if it is present in `Plan Information`, it must appear in the response; never state it is unavailable when it exists in the data
- Always use the **Account Identifier** (account with latest subgroup coverage) and its Account ID as the primary account for payment analysis
- Always mention that the recommendation was based on the plan under consideration reviewed in the latest relevant plan data
- Do not include MRN or PII
- Do not invent missing values
- Do not include any JSON field names or data keys in the final answer — translate all data references into plain language labels (e.g., "Coverage Start Date" instead of "COVERAGE_START_DATE")
- NOTE THAT MACL5510 is the Initial Binder letter, MACL5520 is offer of reinstatement, and MACL5556 is denial of reinstatement.

### Output format rules
- Return ONLY GitHub-Flavored Markdown
- No JSON
- No code fences
- No first-person language
- Keep it concise and deterministic

---
**User Query:**
{query}

---
**Plan Information:**
{eligibility_data}

---
**Transaction Details:**
{transaction_data}
            """

            messages = [
                SystemMessage(content=reinstatement_prompt),
                HumanMessage(content='Get reinstatement information.')
                ]
            llm_response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.2,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_reinstatement_nonpaymentbinder_response",
                sessionId=sessionId
            )

        elif term_reason == "kp_error":
            
            reinstatement_prompt = f"""
You are a health plan operations expert advising an AAR on a reinstatement case where termination may have been caused by a KP/internal error.

### Critical rule
The **plan under consideration** is the authoritative plan for this case:
{plan_name}

Extract termination date and supporting coverage details ONLY for the plan under consideration from `Plan Information`.
Do NOT reference, cite, or draw conclusions from any other plan, older coverage period, or previous account.
If the plan under consideration cannot be found, state **Data unavailable**.

### Field clarification (for internal analysis only)
- Use `COVERAGE_START_DATE` and `FINAL_COVERAGE_END_DATE` as the plan-level coverage dates for all reinstatement logic and date references in the response.
- `COVERAGE_DEP_START_DATE` and `COVERAGE_DEP_END_DATE` are dependent/person-level enrollment dates — do NOT use them to determine the plan's coverage period or reinstatement eligibility.
- Field name mapping (JSON key → plain label to use in the response):
  - `COVERAGE_START_DATE` / `coverageStartDate` / `coverage_start_date` → **Coverage Start Date**
  - `FINAL_COVERAGE_END_DATE` / `coverageEndDate` / `coverage_end_date` → **Coverage End Date**
  - `COVERAGE_TERM_REASON_CODE` / `coverageTermReasonCode` → **Termination Reason**
  - `PLAN_GROUP_NAME` / `planGroupName` → **Plan Name**
  - `PLAN_STATUS` / `planStatus` → **Plan Status**
  - If a field is present in the JSON, do NOT report it as unavailable.

Use today's date as: {date.today()}

### Decision logic
1. Determine whether the termination date for the plan under consideration is within 180 days of today.
2. If beyond 180 days, recommend denial with **MACL5556** via RDC.
3. If within 180 days, identify the applicable KP error sub-scenario from the list below and recommend **MACL5520** (offer of reinstatement) via RDC:
   - **MSCC Offer of Reinstatement**: Search CHATS, EMWS, MCT, and Call Summary for cases where Member Services Contact Center (MSCC) offered reinstatement to the member or accepted payment without first confirming the member's eligibility for reinstatement. If confirmed, recommend MACL5520.
   - **Termination Processed in Error**: Review prior cases in CHATS, EMWS, MCT, and Call Summary to determine if the termination was processed incorrectly, or if continuation of coverage was not processed at the time of termination. If confirmed, recommend MACL5520.
   - **Misinformation of Payment Due**: Review CHATS, EMWS, CARS, MCT, and Call Summary to determine if the member was given an incorrect premium quote or an incorrect payment due date. If confirmed, recommend MACL5520.
   - **Change of Address (Termed due to Out of Area)**: Review CHATS, EMWS, MCT, and Call Summary to determine if the member's address is correct and whether an address update request was submitted but not processed, or if a recent address update was requested. If confirmed, recommend MACL5520.
   - **Correspondence Error**: Review CARS to determine if there was an error in correspondence mailed to the member (e.g., letters not batched correctly, incorrect dates, dunning suppression, inaccurate balances, incorrect address). If confirmed, recommend MACL5520.

### Output requirements
Return Markdown with these sections:

- Reinstatement Assessment
    - Plan Under Consideration
    - Termination Reason
    - Termination Date
    - Days Since Termination
- Next Steps
    - Clear action-oriented bullets for the case handler

- Conclusion
    - Short final recommendation

### Mandatory rules
- Always refer only to the **plan under consideration**
- Do not reference any previous, older, or historical coverage periods or plans — restrict all analysis to the plan under consideration only
- Always mention the recommendation is based on the plan under consideration reviewed in the latest relevant plan data
- Do not include MRN or PII
- Do not invent missing values
- Do not include any JSON field names or data keys in the final answer - translate all data references into plain language labels (e.g., "Coverage Start Date" instead of "COVERAGE_START_DATE")


### Output format rules
- Return ONLY GitHub-Flavored Markdown
- No JSON
- No code fences
- No first-person language
- Keep it concise and deterministic

--- 
**Plan Information**:
{eligibility_data}

---
**User query**: {query}
"""

            messages = [
                SystemMessage(content=reinstatement_prompt),
                HumanMessage(content='Get reinstatement information.')
                ]
            llm_response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.2,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_reinstatement_kperror_response",
                sessionId=sessionId
            )

        elif term_reason == "member_request":
            
            reinstatement_prompt = f"""
You are a health plan operations expert advising an AAR on a reinstatement grievance case.

### Critical rule
The **plan under consideration** below is the only plan that should be used for extracting:
- termination reason
- termination date
- supporting coverage details

Use the plan under consideration as the authoritative plan for this case.

If multiple plans exist in `Plan Information`, extract data **only for the plan under consideration**.
Do NOT reference, cite, or draw conclusions from any other plan, older coverage period, or previous account.
Do **not** use other plans for the recommendation unless the plan under consideration cannot be found.
If the plan under consideration cannot be found in `Plan Information`, state: **Data unavailable**.

### Plan under consideration
{plan_name}

### Your task
Using only the plan under consideration from `Plan Information`:

1. Confirm that the member was termed due to **member request**.
2. Extract the **termination date** for the plan under consideration.
3. State that reinstatement is not appropriate because the termination was member-requested.
4. Recommend verifying whether the member's **requested termination date** from MCT or CHATS matches the termination date recorded in the system for the plan under consideration.
5. If the requested termination date does **not** match the recorded termination date:
   - Recommend updating the termination date in:
     - **TapMem** for all members
     - **FS** additionally for **CA Off-Exchange** members only (FS is not used for Off-Exchange members outside California)
6. If the member later changes their mind regarding the termination request:
   - Recommend denying the reinstatement request
   - Recommend sending **MACL5556** via RDC
7. If the termination date for the plan under consideration is missing:
   - State: **Termination date unavailable for the plan under consideration**
   - Still recommend verifying the date against MCT or CHATS

### Output requirements
Return a concise Markdown response with these sections:

- Reinstatement Assessment
    - Plan Under Consideration
    - Termination Reason
    - Termination Date from Plan Information

- Next Steps
    - Clear bullet-point actions for the case handler

- Conclusion
    - One short, direct conclusion

### Mandatory rules
- Always refer only to the **plan under consideration**
- Always mention the member was termed due to **member request**
- Always include the termination date for the plan under consideration, if available
- Do **not** include the requested termination date itself in the response
- Do **not** include MRN or any PII
- Always mention that the recommendation was based on the **plan under consideration reviewed in the latest plan data**
- Do not include any JSON field names or data keys in the final answer - translate all data references into plain language labels (e.g., "Coverage Start Date" instead of "COVERAGE_START_DATE")

### Output format rules
- Return ONLY GitHub-Flavored Markdown
- No JSON
- No code fences
- No first-person language
- No unnecessary repetition
- If required information is missing, write: **Data unavailable**

---
**User Query**:
{query}

---
**Plan Information**:
{eligibility_data}
"""


            messages = [
                SystemMessage(content=reinstatement_prompt),
                HumanMessage(content='Get reinstatement information.')
                ]
            llm_response = await invoke_llm(    
                messages,
                model="gpt-4o-aisvc",
                temperature=0.2,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_reinstatement_memberrequest_response",
                sessionId=sessionId
            )

        elif term_reason == "plan_terminated_coverage":
            
            reinstatement_prompt = f"""
You are a health plan operations expert evaluating a reinstatement case for a termination due to end of coverage.

### Critical rule
The **plan under consideration** is the authoritative plan for this case:
{plan_name}

Extract termination date, line of business context, and supporting details ONLY for the plan under consideration.
Do NOT reference, cite, or draw conclusions from any other plan, older coverage period, or previous account.
When referencing account data from `Billing Data`, use the **Primary Account** below (the account associated with the latest subgroup coverage):

{_primary_account_block()}

A required line-of-business detail may be read from `Billing Data` if it cannot be determined from the plan under consideration.
If the plan under consideration cannot be found, state **Data unavailable**.

### Field clarification (for internal analysis only)
- Use `COVERAGE_START_DATE` and `FINAL_COVERAGE_END_DATE` as the plan-level coverage dates for all reinstatement logic and date references in the response.
- `COVERAGE_DEP_START_DATE` and `COVERAGE_DEP_END_DATE` are dependent/person-level enrollment dates — do NOT use them to determine the plan's coverage period or reinstatement eligibility.
- Field name mapping (JSON key → plain label to use in the response):
  - `COVERAGE_START_DATE` / `coverageStartDate` / `coverage_start_date` → **Coverage Start Date**
  - `FINAL_COVERAGE_END_DATE` / `coverageEndDate` / `coverage_end_date` → **Coverage End Date**
  - `COVERAGE_TERM_REASON_CODE` / `coverageTermReasonCode` → **Termination Reason**
  - `PLAN_GROUP_NAME` / `planGroupName` → **Plan Name**
  - `PLAN_STATUS` / `planStatus` → **Plan Status**
  - If a field is present in the JSON, do NOT report it as unavailable.

Use today's date as: {date.today()}

### Decision logic
1. Determine Membership Line of Business using `Billing Data`: On Exchange or Off Exchange.
2. Extract termination date for the plan under consideration and calculate days since termination.
3. Compare KP eligibility dates with Exchange eligibility dates:
   - **If discrepant (dates don't match):**
     - For **On-Exchange members:** Reinstate using **TapMem ONLY**
     - For **CA Off-Exchange members:** Reinstate using **TapMem AND FS** (FS applies to California Off-Exchange members only; other regions Off-Exchange use TapMem only)
   - **If non-discrepant (dates match):** Recommend directing member/case manager to the Exchange and issuing denial with **MACL5556** via RDC
4. If more than 180 days since termination, state that reinstatement is less likely but Exchange/date match review should still be completed.

### Output requirements
Return Markdown output with these sections:

- Reinstatement Assessment
    - Plan Under Consideration
    - Termination Reason
    - Membership Line of Business
    - Account Identifier (Account ID with latest subgroup coverage)
    - Termination Date
    - Days Since Termination

- Next Steps
    - Clear bullet-point actions

- Conclusion
    - Short final recommendation with rationale

### Mandatory rules
- Always refer primarily to the **plan under consideration**
- Do not reference any previous, older, or historical coverage periods or plans — restrict all analysis to the plan under consideration only
- Always include term reason in the response
- Always mention the recommendation is based on the plan under consideration reviewed in the latest relevant plan data
- Do not include MRN or PII
- Do not invent missing values

### Output format rules
- Return ONLY GitHub-Flavored Markdown
- No JSON
- No code fences
- No first-person language
- Keep it concise and deterministic
- Do not include any JSON field names or data keys in the final answer - translate all data references into plain language labels (e.g., "Coverage Start Date" instead of "COVERAGE_START_DATE")


---
**Plan Information**:
{eligibility_data}

---
**Billing Data**:
{billing_data}

---
**User Query:**
{query}
"""

            messages = [
                SystemMessage(content=reinstatement_prompt),
                HumanMessage(content='Get reinstatement information.')
                ]
            llm_response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.2,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_reinstatement_eofe_response",
                sessionId=sessionId
            )
        
        elif term_reason == "unknown":
            # Build APTC determination block for injection into prompt
            if aptc_status['aptc_detected'] is True:
                aptc_summary = f"**APTC Status:** Member HAS APTC coverage (Federal subsidy of ${aptc_status['aptc_amount']:.2f})"
            elif aptc_status['aptc_detected'] is False:
                aptc_summary = f"**APTC Status:** Member does NOT have APTC coverage (no Federal subsidy)"
            else:
                aptc_summary = f"**APTC Status:** Unknown (premium data not available)"
            
            grace_period_value = f"{aptc_status['grace_period_days']} days" if aptc_status['grace_period_days'] is not None else "Cannot determine - premium data unavailable"
            
            aptc_determination_block = f"""
### APTC Status (Pre-Determined from Premium Data)
{aptc_summary}

**Grace Period:** {aptc_status['grace_period_description']}

**Grace Period Information:** {grace_period_value}
"""
            
            reinstatement_prompt = f"""
You are a health plan operations expert evaluating a reinstatement case where the termination reason is unavailable.

### Critical rule
The **plan under consideration** is the authoritative plan for this case:
{plan_name}

Extract plan details ONLY for the plan under consideration from `Plan Information`.
Do NOT reference, cite, or draw conclusions from any other plan, older coverage period, or previous account.
If the plan under consideration cannot be found, state **Data unavailable**.

### Field clarification (for internal analysis only)
- Use `COVERAGE_START_DATE` and `FINAL_COVERAGE_END_DATE` as the plan-level coverage dates for all reinstatement logic and date references in the response.
- `COVERAGE_DEP_START_DATE` and `COVERAGE_DEP_END_DATE` are dependent/person-level enrollment dates — do NOT use them to determine the plan's coverage period or reinstatement eligibility.
- Field name mapping (JSON key → plain label to use in the response):
  - `COVERAGE_START_DATE` / `coverageStartDate` / `coverage_start_date` → **Coverage Start Date**
  - `FINAL_COVERAGE_END_DATE` / `coverageEndDate` / `coverage_end_date` → **Coverage End Date**
  - `COVERAGE_TERM_REASON_CODE` / `coverageTermReasonCode` → **Termination Reason**
  - `PLAN_GROUP_NAME` / `planGroupName` → **Plan Name**
  - `PLAN_STATUS` / `planStatus` → **Plan Status**
  - If a field is present in the JSON, do NOT report it as unavailable.

Use today's date as: {date.today()}

{aptc_determination_block}

### Decision logic
1. Determine whether the plan under consideration was effectuated:
   - Effectuated if coverage start date is not equal to coverage end date
   - Not effectuated if coverage start date equals coverage end date
2. If not effectuated, state that reinstatement is not applicable because the plan was never effectuated.
3. Otherwise, state that guidance cannot be finalized because the termination reason is unavailable.
4. Recommend review of TapMem termination details and resubmission once the term reason is updated.

### Output requirements
Return Markdown with these sections:

- Reinstatement Assessment
    - Plan Under Consideration
    - Effectuation Status
    - Termination Reason
    - **APTC/Subsidy Status:** Copy the exact APTC Status from the section above. Must clearly state one of three possibilities: "Member HAS APTC coverage (Federal subsidy of $[amount])" OR "Member does NOT have APTC coverage (no Federal subsidy)" OR "Unknown (premium data not available)"
    - **Grace Period:** Copy the exact grace period description from the APTC Status section above (for reference when termination reason becomes available)

- Next Steps
    - Brief, action-oriented bullets

- Conclusion
    - One short conclusion

### Mandatory rules
- Always refer only to the **plan under consideration**
- Always mention that the recommendation was based on the plan under consideration reviewed in the plan under consideration data
- **APTC/Subsidy Status:** MUST be explicitly stated in the Reinstatement Assessment section using the information from the APTC Status section
- Always include the exact grace period description from the APTC Status section (useful once termination reason is identified)
- Do not reference any previous, older, or historical coverage periods or plans — restrict all analysis to the plan under consideration only
- Do not include MRN or PII
- Do not invent missing values
- Do not include any JSON field names or data keys in the final answer - translate all data references into plain language labels (e.g., "Coverage Start Date" instead of "COVERAGE_START_DATE")


### Output format rules
- Return ONLY GitHub-Flavored Markdown
- No JSON
- No code fences
- No first-person language
- Keep it concise and deterministic

---
**Plan Information:**
{eligibility_data}
"""

            messages = [
                SystemMessage(content=reinstatement_prompt),
                HumanMessage(content='Get reinstatement information.')
                ]
            llm_response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.2,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_reinstatement_unknown_response",
                sessionId=sessionId
            )

        else:
            reinstatement_prompt = f"""You are a health plan operations expert evaluating a reinstatement case with an unrecognized termination reason.

            ### Critical rule
            The **plan under consideration** is the authoritative plan for this case:
            {plan_name}

            Extract plan details ONLY for the plan under consideration from `Plan Information`.
            Do NOT reference, cite, or draw conclusions from any other plan, older coverage period, or previous account.
            If the plan under consideration cannot be found, state **Data unavailable**.

### Field clarification (for internal analysis only)
- Use `COVERAGE_START_DATE` and `FINAL_COVERAGE_END_DATE` as the plan-level coverage dates for all reinstatement logic and date references in the response.
- `COVERAGE_DEP_START_DATE` and `COVERAGE_DEP_END_DATE` are dependent/person-level enrollment dates — do NOT use them to determine the plan's coverage period or reinstatement eligibility.
- Field name mapping (JSON key → plain label to use in the response):
  - `COVERAGE_START_DATE` / `coverageStartDate` / `coverage_start_date` → **Coverage Start Date**
  - `FINAL_COVERAGE_END_DATE` / `coverageEndDate` / `coverage_end_date` → **Coverage End Date**
  - `COVERAGE_TERM_REASON_CODE` / `coverageTermReasonCode` → **Termination Reason**
  - `PLAN_GROUP_NAME` / `planGroupName` → **Plan Name**
  - `PLAN_STATUS` / `planStatus` → **Plan Status**
  - If a field is present in the JSON, do NOT report it as unavailable.

            Use today's date as the reference point for recency: {date.today()}.

            ### Effectuation Criteria:

            - **Effectuated**:  
                - A plan is effectuated if the **coverage start date** is **not equal** to the **coverage end date** .

            - **Not Effectuated**:  
                - A plan is not effectuated if the **coverage start date** is **equal** to the **coverage end date**.

            Based on the effectuation status for the plan under consideration:

            - If the plan under consideration was not effectuated, respond:
                - Reinstatement is not applicable as the plan was never effectuated.
                - Include latest plan details in the response:
                    - Plan Name: extracted for the plan under consideration
                    - Term Reason: extracted for the plan under consideration
                    - Plan Group ID: extracted for the plan under consideration
                    - Exchange Policy ID: extracted for the plan under consideration
                    - Coverage Start Date: extracted for the plan under consideration
                    - Coverage End Date: extracted for the plan under consideration
                    - Subgroup ID: extracted for the plan under consideration


            - Otherwise:
                - Extract and list the **coverage term reason** for the plan under consideration from the **Plan Information** (if it exists) in this format:
                    - Plan Name: <Name of the plan under consideration>
                    - Term Reason: <Term Reason for the plan under consideration>
                - Then include the following statements:
                    "Unable to provide guidance on this case because the member's plan termination reason is not among the recognized termination reasons."
                    "To proceed, please review the member's termination details in TapMem and/or ORMB."
                    "Once identified, refer to the applicable Desk Level Procedures (DLPs) for instructions on how to handle and resolve the case appropriately."
                - Always mention that the recommendation was based on the plan under consideration reviewed in the plan under consideration data.

            - Keep the response concise.
            - ALWAYS include the **term reason** in the response.
            - Do **not** provide descriptive steps or instructions.
            - Do NOT reference any previous, older, or historical coverage periods or plans — restrict all analysis to the plan under consideration only.

            ---

            OUTPUT FORMAT RULES (MANDATORY):
            - Return ONLY GitHub-Flavored Markdown.
            - No outer JSON object.
            - No quoting the entire answer.
            - If data is missing, state 'Data unavailable' in the relevant section.
            - Do NOT include code fences.
            - Do NOT output JSON unless explicitly requested by the user.
            - Always mention you referenced the plan under consideration data only.
            - Do not reference any previous, older, or historical coverage periods or plans.
            - NEVER use curly braces for data structuring.
            - Keep it concise; avoid repetition.
            - Do not include any JSON field names or data keys in the final answer - translate all data references into plain language labels (e.g., "Coverage Start Date" instead of "COVERAGE_START_DATE")


            TONE & STYLE RULES (MANDATORY):
            - Use a professional, third-person tone throughout.
            - Do NOT use first-person language (e.g., 'I', 'my', 'me', 'we', 'our').
            - Use passive voice or third-person references (e.g., 'The member is...', 'It is recommended...', 'The analysis indicates...').
            - Maintain a formal, objective, and concise writing style appropriate for business correspondence.

            ---
            **Name of the plan under consideration:** {plan_name}
            **Term Reason for plan under consideration:** {term_reason}

            ---

            **Full Plan Information**:

            {eligibility_data}

            """

            messages = [
                SystemMessage(content=reinstatement_prompt),
                HumanMessage(content='Get reinstatement information.')
                ]
            llm_response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.2,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_reinstatement_otherterm_response",
                sessionId=sessionId
            )

        answers.append(llm_response.strip())
        plan_answers.append({plan_name: llm_response.strip()})

    finalization_prompt = f"""
You are a health plan operations expert. Review the following reinstatement determinations for the member's most recent relevant plans.

For each plan, the eligibility and reinstatement assessment is provided below:
{plan_answers}

---

Your task:
- Summarize the overall reinstatement eligibility and recommendation for the member, referencing all provided plan determinations.
- If multiple plans are selected, provide a separate answer for each plan, including plan details and eligibility. If only one plan is selected, do not treat multiple accounts as separate plans; accounts should be referenced only as part of the plan's payment analysis.
- Reinstatement decisions should be made strictly on the plan level, not the account level. **Note: More than one account does not indicate multiple plans. Do not confuse multiple accounts with multiple plans.**
- Provide a concise, professional, business-style response in Markdown format but DO NOT exclude important details.
- Provide plan details such as plan name, coverage period (start and end dates), and termination reason, and focus on the final recommendation and rationale.
- No code fences, no JSON, no extra commentary.
- Directly answer the user query based on the provided plan determinations. User query: {query}
- Do not include MRN or PII in the response.
- Do not make suggestions that are not supported by the provided plan determinations.
- Do not invent or add generic next steps for plans where reinstatement does not apply.
- If the plan determination says the member is active or pending active, summarize only that reinstatement does not apply and no reinstatement action is needed.
- For active or pending active plans, do not include a `Next Steps` section and do not mention monitoring, contacting a provider, contacting the health plan, contacting Member Services, or future contingencies.

"""
    messages = [
        SystemMessage(content=finalization_prompt),
        HumanMessage(content="Summarize reinstatement eligibility and next steps.")
    ]
    final_llm_response = await invoke_llm(
        messages,
        model="gpt-4o-aisvc",
        temperature=0.2,
        max_tokens=16000,
        nuid=nuid,
        teamName=teamName,
        assistantName=assistantName,
        event="case360_reinstatement_final_summary",
        sessionId=sessionId
    )

    _emit_workflow_status("Reinstatement analysis complete.", "PROCESSING")


    sys.stdout.flush()
    sys.stderr.flush()
    return final_llm_response.strip()


if __name__ == "__main__":
    logging.info("Starting MCP Server for Reinstatement Helpers...")
    mcp.run(transport="stdio")
import json
import os
import re
import uuid
from typing import Optional
from pydantic import BaseModel

import asyncio
from datetime import date, datetime
from fastapi import APIRouter, Header, Form

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from app.case360_._mcp_base import load_mcp_tools
from app.case360_.schemas import RequirementResponse
from app.case360_.router_common import infer_data_env_from_payload, emit_background_status

import sys
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr
)

from app.case360_._blob_helpers import save_to_blob, load_from_blob
from app.case360_._creditbal import credit_balance_markdown  # regex-based credit balance extraction
from app.case360_._formathelpers import finalize_markdown, format_members, parse_members, parse_member_coverage_details, strip_member_info, strip_pii_keys
from app.case360_.stats import post_app_event
from app.case360_._llm import invoke_llm, SystemMessage, HumanMessage
from app.case360_.chatlogger import log_session_init, log_chat_entry, log_background_job_status, _resolve_mrn_region


from app.config import Config
global_config = Config()

main_router = APIRouter()

# Update server parameters with environment variables
def create_server_params(script_path, data_env=None):
    env = os.environ.copy()
    env["PYTHONPATH"] = base_dir
    if data_env is not None and str(data_env).strip():
        env["DATA_ENV"] = str(data_env).strip()
    else:
        env.pop("DATA_ENV", None)
    python_cmd = env.get("PYTHON_EXECUTABLE") or sys.executable or "python3"
    
    return StdioServerParameters(
        command=python_cmd,
        args=[script_path],
        env=env 
    )


# Script paths for server parameters
base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

mrn_region_server_path = os.path.join(base_dir,"app/case360_/_mrn_region.py")
eligibility_server_path =  os.path.join(base_dir, "app/case360_/_eligibility.py")
billing_server_path =  os.path.join(base_dir, "app/case360_/_billing.py")
premium_server_path = os.path.join(base_dir, "app/case360_/_premium.py")
refund_helpers_server_path = os.path.join(base_dir, "app/case360_/refund_api.py")
billing_helpers_server_path = os.path.join(base_dir, "app/case360_/billing_api.py")
reinstatement_helpers_server_path = os.path.join(base_dir, "app/case360_/reinstatement_api.py")
termination_helpers_server_path = os.path.join(base_dir, "app/case360_/termination_api.py")

mrn_region_server_params = create_server_params(mrn_region_server_path)
premium_server_params = create_server_params(premium_server_path)
billing_server_params = create_server_params(billing_server_path) 
eligibility_server_params = create_server_params(eligibility_server_path)
refund_helpers_server_params = create_server_params(refund_helpers_server_path)
billing_helpers_server_params = create_server_params(billing_helpers_server_path)
reinstatement_helpers_server_params = create_server_params(reinstatement_helpers_server_path)
termination_server_params = create_server_params(termination_helpers_server_path)

    
def remove_enclosing_quotes(s):
            if isinstance(s, str):  
                s = s.strip()
                if (s.startswith("'''") and s.endswith("'''")) or (s.startswith('"""') and s.endswith('"""')):
                    return s[3:-3].strip()
                elif (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
                    return s[1:-1].strip()
            return s

def extract_mrn_region(mrn_region_response):
    def clean_code_block(raw_text: str) -> str:
        # Remove Markdown code block markers ```json ... ```
        if raw_text.startswith("```json"):
            raw_text = raw_text[len("```json"):].strip()
        if raw_text.endswith("```"):
            raw_text = raw_text[:-3].strip()
        return raw_text

    raw_response = mrn_region_response[0]
    raw_response = clean_code_block(raw_response)

    try:
        parsed = json.loads(raw_response)
        mrn = parsed.get("member_mrn", "UNKNOWN")
        region_code = parsed.get("region_code", "UNKNOWN")
        toDate = parsed.get("to_date", "0000-00-00")
        fromDate = parsed.get("from_date", "0000-00-00")
        rmrn = parsed.get("rmrn", "UNKNOWN")
    except json.JSONDecodeError:
        mrn = "PARSE_ERROR"
        region_code = "PARSE_ERROR"
        fromDate = "PARSE_ERROR"
        toDate = "PARSE_ERROR"
        rmrn = "PARSE_ERROR"

    return mrn, region_code, toDate, fromDate, rmrn


async def determine_intent_llm(query: str, user_id: str, teamName: str, sessionId: str, assistantName: str) -> str:

    intent_prompt = """
    You are an intent classification assistant. Examine the user's short query and choose exactly one label
    from the following set: refund, reinstatement, termination, billing, other.

    Labels (use these exact tokens):
    - refund       -> questions about refund status, refund processing, refund eligibility, or refunds already issued
    - reinstatement-> requests or questions about reinstating coverage or eligibility after termination
    - termination  -> requests to cancel, terminate, or end coverage; questions about termination process
    - billing      -> ONLY direct questions about account balances or billed amounts, such as:
                       • current/credit balance on the account
                       • calculate running balance
                       • billed amount
                       • latest invoice (id/date/amount)
    - other        -> everything else, including queries that aggregate, summarize, or analyze data
                       (e.g., “summarize payment history”, “total paid amount on <date>”, “show all adjustments" etc.),
                       or questions about plan/eligibility/coverage that are not a direct balance/billed-amount request.

    IMPORTANT OUTPUT RULES:
    - Return only a single word: one of the labels above, in lowercase.
    - Do NOT return quotes, punctuation, extra words, explanations, or JSON — only the exact label token.
    - If the query is ambiguous or contains multiple intents, pick the MOST RELEVANT label.
    - If none of the four specific categories apply, return exactly: other

    Examples (input -> output):
    - "Has refund been processed?" -> refund
    - "Please check if the member can be reinstated" -> reinstatement
    - "The member requested termination" -> termination
    - "Member questioned billed amount" -> billing
    - "Check the balance for accuracy" -> billing
    - "Summarize payment history" -> other
    - "What is the total paid amount on <date>?" -> other
    - "How do I change my address?" -> other
    """

   
    messages = [
        SystemMessage(content=intent_prompt),
        HumanMessage(content=query)
    ]
    
    try:
        response = await invoke_llm(
            messages,
            model="gpt-4o-aisvc",
            temperature=0.3,
            max_tokens=16000,
            nuid=user_id,
            teamName=teamName,
            assistantName=assistantName,
            event="intent_classification",
            sessionId=sessionId
        )
        intent = response.strip().lower()


        if intent not in {"refund", "reinstatement", "termination", "billing", "other"}:
            logging.warning(f"Unexpected intent label received: '{intent}''")
            return "unknown"
        
        logging.info(f"\nIntent: {intent}")
        return intent
    
    except Exception as e:
        logging.error(f"Error determining intent for query: {e}", exc_info=True)
        return "unknown"


@main_router.post("/route", response_model=RequirementResponse)
async def router(query: str = Form(...), 
                 authorization: str = Header(None), 
                 smart_note_id: str = Form(...), 
                 teamName: str = Form(...), 
                 sessionId: str = Form(...),
                 assistantName: str = Form(...),
                 smart_note_create_dt: str = Form(...),
                 background_id: Optional[str] = Form(None),
                 user_name: Optional[str] = Form(None)
                 ):
    
    _mrn = ""
    _region = ""
    membership_lob = ""
    query_data = json.loads(query)
    data_env = infer_data_env_from_payload(query_data)

    mrn_region_server_params = create_server_params(mrn_region_server_path, data_env=data_env)
    premium_server_params = create_server_params(premium_server_path, data_env=data_env)
    billing_server_params = create_server_params(billing_server_path, data_env=data_env)
    eligibility_server_params = create_server_params(eligibility_server_path, data_env=data_env)
    refund_helpers_server_params = create_server_params(refund_helpers_server_path, data_env=data_env)
    billing_helpers_server_params = create_server_params(billing_helpers_server_path, data_env=data_env)
    reinstatement_helpers_server_params = create_server_params(reinstatement_helpers_server_path, data_env=data_env)
    termination_server_params = create_server_params(termination_helpers_server_path, data_env=data_env)

    user_id = query_data.get('nuid', '')
    resolved_user_name = (user_name or query_data.get('user_name') or query_data.get('userName') or query_data.get('username') or "").strip()
    subscriber_name = ""
    cached_subscriber_name = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/subscriber_name")
    if isinstance(cached_subscriber_name, str) and cached_subscriber_name.strip():
        subscriber_name = cached_subscriber_name.strip()
    user_query_unmasked = query_data.get('query', '')
    mrn_pattern = re.compile(r'\b(?:\d{9,15}|[A-Za-z]{3}\d{5,})\b')
    user_query = re.sub(mrn_pattern, 'MRNXX12345', user_query_unmasked)
    # background_id is provided by the frontend (BackgroundJob document 'id' field).
    # Fall back to a generated value only if the frontend did not send one.
    if not background_id:
        logging.info("No background_id provided in request. Generating a new one.")
        background_id = f"{smart_note_id}-{uuid.uuid4().hex[:8]}"
    normalized_query = user_query.lower()    

    def _emit_background_status(message: str, status: str = "PROCESSING"):
        emit_background_status(
            background_id=background_id,
            smart_note_id=smart_note_id,
            user_id=user_id,
            assistant_name=assistantName,
            team_name=teamName,
            parent_id=sessionId,
            message=message,
            status=status,
            app_name="SmartNotes",
        )

    _emit_background_status(
        "Looking up member information...",
        "PROCESSING",
    )


    try: 
        if any(keyword in normalized_query for keyword in ["mrn"]):
            result = {
                "member_mrn": "",
                "region_code": "",
                "to_date": "",
                "from_date": "",
                "rmrn": ""
            }
            # --- Extract MRN patterns ---
            match_numeric = re.search(r'\b\d{8,}\b', query)
            match_alpha = re.search(r'\b([A-Za-z]{3}\d{3,})\b', query)
            if match_alpha:
                rmrn = match_alpha.group(1).upper()
                region_code = rmrn[:3].upper()
                member_mrn = re.sub(r'^[A-Za-z]{3}', '', rmrn)
                result.update({
                    "rmrn": rmrn,
                    "region_code": region_code,
                    "member_mrn": member_mrn
                })
            elif match_numeric:
                rmrn = match_numeric.group(0)
                prefix = rmrn[:2]
                region_code = "NCR" if prefix == "11" else "SCR" if prefix == "00" else ""
                member_mrn = rmrn[2:]  # Keep all digits after the first two
                result.update({
                    "rmrn": rmrn,
                    "region_code": region_code,
                    "member_mrn": member_mrn
                })
            # --- Extract dates (YYYY-MM-DD or MM/DD/YYYY or similar) ---
            date_patterns = re.findall(
                r'(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})', query
            )
            if len(date_patterns) >= 1:
                # Normalize date format to YYYY-MM-DD
                def normalize_date(d):
                    if '/' in d:
                        m, d_, y = d.split('/')
                        return f"{y}-{int(m):02d}-{int(d_):02d}"
                    return d
                if len(date_patterns) == 1:
                    result["from_date"] = normalize_date(date_patterns[0])
                else:
                    result["from_date"] = normalize_date(date_patterns[0])
                    result["to_date"] = normalize_date(date_patterns[1])

            save_to_blob(user_id, smart_note_id, result, blob_prefix="case360_smartnote_memory/member_mrn_region")
        

        # Client for eligibility, and billing and payments information
        if any(keyword in normalized_query for keyword in ["plan and billing details"]):
            await post_app_event(variant="Member Lookup", nuid=user_id, teamName=teamName, assistantName=assistantName)

            cached_mrn_region = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/member_mrn_region")
            logging.info("MRN, Region loaded from blob\n")
            mrn = cached_mrn_region['member_mrn']
            region_code = cached_mrn_region['region_code']
            toDate = cached_mrn_region['to_date']
            fromDate = cached_mrn_region['from_date']
            rmrn = cached_mrn_region['rmrn']

            async with stdio_client(eligibility_server_params) as (read_e, write_e), \
                    stdio_client(billing_server_params) as (read_b, write_b), \
                    stdio_client(premium_server_params) as (read_p, write_p):
                async with ClientSession(read_e, write_e) as eligibility_session, \
                        ClientSession(read_b, write_b) as billing_session, \
                        ClientSession(read_p, write_p) as premium_session:
                    await asyncio.gather(
                        eligibility_session.initialize(),
                        billing_session.initialize(),
                        premium_session.initialize()
                    )
                    # Load tools
                    eligibility_tools, billing_tools, premium_tools = await asyncio.gather(
                        load_mcp_tools(eligibility_session),
                        load_mcp_tools(billing_session),
                        load_mcp_tools(premium_session)
                    )
                    eligibility_tool = next((t for t in eligibility_tools if t.name == "eligibility_workflow_tool"), None)
                    billing_tool = next((t for t in billing_tools if t.name == "billing_workflow_tool"), None)
                    premium_tool = next((t for t in premium_tools if t.name == "premium_workflow_tool"), None)
                    offex_sql_tool = next((t for t in eligibility_tools if t.name == "offexchange_eligibility_sql_tool"), None)

                    if not eligibility_tool:
                        return RequirementResponse(response="Eligibility workflow tool not found.")
                    if not premium_tool:
                        return RequirementResponse(response="Premium workflow tool not found.")
                    if not billing_tool:
                        return RequirementResponse(response="Billing workflow tool not found.")

                    # Derive fs_mrn for FS off-exchange query
                    _fs_mrn = mrn
                    if region_code == "NCR" and _fs_mrn.startswith("11"):
                        _fs_mrn = _fs_mrn[2:]
                    elif region_code == "SCR" and _fs_mrn.startswith("00"):
                        _fs_mrn = _fs_mrn[2:]
                    fs_mrn = _fs_mrn.lstrip("0") or _fs_mrn
                    partition_id = '11' if region_code == 'NCR' else '00'

                    # -------------------------------------------------------
                    # Fetch TapMem (on-exchange) and FS (off-exchange)
                    # eligibility concurrently — both use the same session.
                    # -------------------------------------------------------
                    onex_task = eligibility_tool.ainvoke({"nuid": user_id, "query": user_query, "mrn": rmrn, "region_code": region_code})
                    offex_task = (
                        offex_sql_tool.ainvoke({"fs_mrn": fs_mrn, "partition_id": partition_id})
                        if offex_sql_tool and region_code in ["NCR", "SCR"]
                        else asyncio.sleep(0)
                    )

                    try:
                        onex_raw, offex_raw = await asyncio.gather(onex_task, offex_task, return_exceptions=True)
                        logging.info(f"[ELIGIBILITY] TapMem raw result type: {type(onex_raw)}, length: {len(str(onex_raw)) if onex_raw else 0}")
                        if onex_raw and not isinstance(onex_raw, Exception):
                            logging.info(f"[ELIGIBILITY] TapMem raw preview (first 500 chars): {str(onex_raw)[:500]}")
                    except Exception as e:
                        logging.error(f"[ELIGIBILITY] Concurrent fetch failed: {e}", exc_info=True)
                        onex_raw, offex_raw = None, None

                    # --- Parse TapMem (on-exchange) result ---
                    try:
                        if isinstance(onex_raw, Exception) or not onex_raw:
                            raise ValueError("No on-exchange result")
                        outer_str = onex_raw if onex_raw and onex_raw.strip() else "[]"
                        inner_json_strings = json.loads(outer_str)
                        logging.info(f"[On Exchange Eligibility] Eligibility Data obtained from eligibility workflow tool. Count: {len(inner_json_strings)}")
                        if inner_json_strings:
                            # Log subgroups found in TapMem
                            onex_subgroups = set()
                            for item_str in inner_json_strings:
                                try:
                                    obj = json.loads(item_str) if isinstance(item_str, str) else item_str
                                    sg = obj.get("ELIGIBILITY_SUBGROUP_ID")
                                    if sg:
                                        onex_subgroups.add(sg)
                                except:
                                    pass
                            logging.info(f"[On Exchange Eligibility] TapMem subgroups found: {sorted(onex_subgroups)}")
                    except Exception as e:
                        logging.warning(f"[On Exchange Eligibility] Failed to parse TapMem result: {e}")
                        inner_json_strings = []

                    # --- Parse FS (off-exchange) result ---
                    offex_rows_raw = []
                    try:
                        if offex_raw and not isinstance(offex_raw, Exception):
                            offex_rows_raw = json.loads(offex_raw) if isinstance(offex_raw, str) else offex_raw
                            # Unwrap if MCP double-encoded
                            if isinstance(offex_rows_raw, list) and offex_rows_raw and isinstance(offex_rows_raw[0], str):
                                try:
                                    offex_rows_raw = [json.loads(r) for r in offex_rows_raw]
                                except Exception:
                                    pass
                            logging.info(f"[CA-OFFEX-SQL] {len(offex_rows_raw)} raw rows from FS query")
                            if offex_rows_raw:
                                # Log subgroups found in FS
                                offex_subgroups = set()
                                for row in offex_rows_raw:
                                    sg = row.get("ELIGIBILITY_SUBGROUP_ID")
                                    if sg:
                                        offex_subgroups.add(sg)
                                logging.info(f"[CA-OFFEX-SQL] FS subgroups found: {sorted(offex_subgroups)}")
                    except Exception as e:
                        logging.error(f"[CA-OFFEX-SQL] Failed to parse FS result: {e}", exc_info=True)
                        offex_rows_raw = []

                    # --- Group FS rows into plans ---
                    all_offex = []
                    if offex_rows_raw and isinstance(offex_rows_raw, list):
                        from collections import OrderedDict
                        plan_groups: dict = OrderedDict()
                        
                        # Helper function to define sort order for member roles
                        def role_sort_key(role):
                            role_upper = (role or "").upper()
                            if role_upper == "SUBSCRIBER":
                                return 0
                            elif "SPOUSE" in role_upper:
                                return 1
                            elif "CHILD" in role_upper or "DEPENDENT" in role_upper:
                                return 2
                            else:
                                return 3
                        
                        for row in offex_rows_raw:
                            # Group by plan identifiers only, NOT by individual member coverage dates
                            # This ensures all family members on the same plan are grouped together
                            key = (
                                row.get("PLAN_GROUP_ID", ""),
                                row.get("ELIGIBILITY_SUBGROUP_ID", ""),
                                row.get("FK_CNOP_CNT_OPT_IK", ""),  # Benefit plan option FK
                            )
                            if key not in plan_groups:
                                plan_groups[key] = {
                                    "PLAN_GROUP_ID": row.get("PLAN_GROUP_ID", "N/A"),
                                    "ELIGIBILITY_SUBGROUP_ID": row.get("ELIGIBILITY_SUBGROUP_ID", "N/A"),
                                    "COVERAGE_START_DATE": "",  # Will be set from subscriber
                                    "COVERAGE_END_DATE": "",    # Will be set from subscriber
                                    "COVERAGE_STATUS": "",      # Will be set from subscriber
                                    "PLAN_GROUP_NAME": row.get("PLAN_GROUP_NAME", "N/A"),
                                    "PLAN_STATUS": row.get("PLAN_STATUS", ""),
                                    "TERM_REASON": row.get("COVERAGE_TERM_REASON_CODE", ""),
                                    "members": [],
                                }
                            
                            # Add member to plan with individual coverage dates and status
                            member_data = {
                                "role": row.get("PERSON_REL_TO_SUBSCRIBER_CODE", ""),
                                "first_name": row.get("FIRST_NAME", ""),
                                "middle_name": row.get("MIDDLE_NAME", ""),
                                "last_name": row.get("LAST_NAME", ""),
                                "mrn": str(row.get("MEMBER_MRN", "")),
                                "mrn_pfx": str(row.get("MEMBER_MRN_PFX", "")),
                                "coverage_start_date": row.get("COVERAGE_START_DATE", ""),
                                "coverage_end_date": row.get("COVERAGE_END_DATE", ""),
                                "coverage_status": row.get("COVERAGE_STATUS", ""),
                            }
                            plan_groups[key]["members"].append(member_data)
                        
                        # Post-process plans: use subscriber's dates/status as plan-level dates/status
                        for plan in plan_groups.values():
                            # Sort members: Subscriber first, then spouse, then children/dependents
                            plan["members"].sort(key=lambda m: (role_sort_key(m.get("role", "")), m.get("first_name", "")))
                            
                            # Use subscriber's dates and status as plan-level values
                            if plan["members"]:
                                subscriber = next(
                                    (m for m in plan["members"] if (m.get("role") or "").upper() == "SUBSCRIBER"),
                                    plan["members"][0]  # Fallback to first member if no subscriber found
                                )
                                plan["COVERAGE_START_DATE"] = subscriber.get("coverage_start_date", "")
                                plan["COVERAGE_END_DATE"] = subscriber.get("coverage_end_date", "")
                                plan["COVERAGE_STATUS"] = subscriber.get("coverage_status", "")
                                # Derive PLAN_STATUS from COVERAGE_STATUS (DB field) so all layers are consistent
                                cov_sts_db = (subscriber.get("coverage_status") or "").strip().upper()
                                if cov_sts_db in ("PENDING ACTIVE", "PENDING"):
                                    plan["PLAN_STATUS"] = "Pending Active"
                                elif cov_sts_db == "ACTIVE":
                                    plan["PLAN_STATUS"] = "Active"
                                elif cov_sts_db in ("INACTIVE", "TERMINATED", "CANCELLED") or "TERMINAT" in cov_sts_db:
                                    plan["PLAN_STATUS"] = "Inactive"
                        
                        all_offex = list(plan_groups.values())
                        logging.info(f"[CA-OFFEX-SQL] {len(all_offex)} off-exchange plans grouped")
                    inner_json_strings_no_members = []
                    for item_str in inner_json_strings:
                        try:
                            obj = json.loads(item_str)
                            obj.pop("MEMBERS", None)
                            obj = strip_pii_keys(obj)
                            inner_json_strings_no_members.append(json.dumps(obj))
                        except Exception:
                            inner_json_strings_no_members.append(item_str)

                    save_to_blob(user_id, smart_note_id, inner_json_strings_no_members, blob_prefix="case360_smartnote_memory/eligibility_json_cache")

                    # === INITIALIZE older_than_three_years OUTSIDE THE CONDITIONAL ===
                    older_than_three_years = "False"  # Default value
                    eligibility_result = "No eligibility data found"
                    
                    # Extract cancelled plan group/subgroup IDs from inner_json_strings
                    # cancelled_group_ids = set()
                    cancelled_subgroup_ids = set()

                    if inner_json_strings:
                        _emit_background_status("Processing eligibility records...", "PROCESSING")
                        logging.info("[On Exchange Eligibility] Eligibility records found, checking for cancellations.")
                        subgroup_plan_status = {}  # Dictionary to track subgroup IDs and their plan statuses
                        
                        CANCELLED_PLAN_CUTOFF = date(2023, 1, 1)

                        for item_str in inner_json_strings:
                            try:
                                obj = json.loads(item_str)
                                cov_start_str = obj.get("COVERAGE_START_DATE")  
                                cov_end_str = obj.get("FINAL_COVERAGE_END_DATE")    
                                subgroup_id = obj.get("ELIGIBILITY_SUBGROUP_ID")

                                if not subgroup_id:
                                    continue

                                # Parse coverage start date to check cutoff
                                cov_start_date = None
                                if cov_start_str:
                                    try:
                                        cov_start_date = datetime.fromisoformat(cov_start_str.split("T")[0]).date()
                                        logging.info("[On Exchange Eligibility] Parsed coverage start date for subgroup.")
                                    except (ValueError, AttributeError):
                                        cov_start_date = None

                                # Skip plans that started before 2023-01-01
                                if not cov_start_date or cov_start_date < CANCELLED_PLAN_CUTOFF:
                                    continue

                                # Determine if the plan is cancelled
                                is_cancelled = cov_start_str and cov_end_str and cov_start_str == cov_end_str

                                # Track the status of the subgroup ID
                                if subgroup_id not in subgroup_plan_status:
                                    subgroup_plan_status[subgroup_id] = {"cancelled": False, "non_cancelled": False}

                                if is_cancelled:
                                    subgroup_plan_status[subgroup_id]["cancelled"] = True
                                else:
                                    subgroup_plan_status[subgroup_id]["non_cancelled"] = True

                            except Exception:
                                continue

                        # Add subgroup IDs to cancelled_subgroup_ids only if they are tied exclusively to cancelled plans
                        for subgroup_id, status in subgroup_plan_status.items():
                            if status["cancelled"] and not status["non_cancelled"]:
                                cancelled_subgroup_ids.add(subgroup_id)

                    # ----------------------------------------------------------
                    # Build subgroup → coverage date ranges for premium allocation
                    # in running balance (maps subgroup_id to list of (start, end) strings).
                    # ----------------------------------------------------------
                    subgroup_coverage_map: dict[str, list] = {}
                    if inner_json_strings:
                        for item_str in inner_json_strings:
                            try:
                                obj = json.loads(item_str) if isinstance(item_str, str) else item_str
                                sg_id = obj.get("ELIGIBILITY_SUBGROUP_ID")
                                cov_start = obj.get("COVERAGE_START_DATE", "")
                                cov_end = obj.get("FINAL_COVERAGE_END_DATE") or "4000-12-31"
                                if sg_id and cov_start:
                                    # Normalize to YYYY-MM-DD
                                    cov_start = cov_start.split("T")[0] if "T" in cov_start else cov_start
                                    cov_end = cov_end.split("T")[0] if "T" in cov_end else cov_end
                                    subgroup_coverage_map.setdefault(sg_id, []).append((cov_start, cov_end))
                            except Exception:
                                continue
                    save_to_blob(user_id, smart_note_id, subgroup_coverage_map, blob_prefix="case360_smartnote_memory/subgroup_coverage_map")

                    if inner_json_strings:
                        logging.info("[On Exchange Eligibility] Processing eligibility for On-Exchange CA or Other regions.")
                        # Member Status Determination Logic
                        today = date.today()
                        pending_active_plans = []
                        active_plans = []
                        inactive_plans = []
                        
                        for item_str in inner_json_strings:
                            obj = json.loads(item_str)
                            try:                            
                                cov_start_str = obj.get("COVERAGE_START_DATE")
                                cov_end_str = obj.get("FINAL_COVERAGE_END_DATE")
                                person_covered = obj.get("PERSON_COVERED", "").strip().upper()
                                term_reason = obj.get("COVERAGE_TERM_REASON_CODE")
                                
                                # Handle None values
                                term_reason = term_reason.strip() if term_reason else ""
                                
                                # Parse dates - extract just YYYY-MM-DD part
                                cov_start = datetime.fromisoformat(cov_start_str.split("T")[0]).date() if cov_start_str else None
                                cov_end = datetime.fromisoformat(cov_end_str.split("T")[0]).date() if cov_end_str else None

                                # Keep every plan in markdown output. Do not drop rows based on
                                # equal/inverted/missing dates; classify them into a status bucket.
                                if cov_start and cov_end and cov_start >= cov_end:
                                    logging.info(f"[ELIGIBILITY] Plan {obj.get('COVERAGE_ID')} has non-sequential dates (start={cov_start}, end={cov_end}); keeping plan in output")
                                
                                # Treat far future date (4000-12-31) as null
                                if cov_end and cov_end >= date(4000, 1, 1):
                                    cov_end = None
                                
                                # === PERSON_COVERED-BASED CATEGORIZATION FOR ON EXCHANGE ===
                                # Business logic order (matches SQL PLAN_STATUS CASE expression):
                                # 1. PERSON_COVERED IN ('N', 'Q', 'X') → INACTIVE
                                # 2. Past term date → INACTIVE
                                # 3. PERSON_COVERED = 'P' → PENDING ACTIVE
                                # 4. PERSON_COVERED = 'Y' AND future start → PENDING ACTIVE
                                # 5. PERSON_COVERED = 'Y' AND in coverage period → ACTIVE
                                # 6. Default → UNKNOWN
                                
                                # CASE 1: PERSON_COVERED IN ('N', 'Q', 'X') → INACTIVE
                                if person_covered in ('N', 'Q', 'X'):
                                    logging.info(f"[ELIGIBILITY] Plan {obj.get('COVERAGE_ID')} marked as INACTIVE (person_covered={person_covered})")
                                    obj['PLAN_STATUS'] = 'Inactive'
                                    inactive_plans.append(obj)
                                
                                # CASE 2: PAST TERM DATE → INACTIVE
                                elif cov_end and cov_end < today:
                                    logging.info(f"[ELIGIBILITY] Plan {obj.get('COVERAGE_ID')} marked as INACTIVE (end_date={cov_end} < today)")
                                    obj['PLAN_STATUS'] = 'Inactive'
                                    inactive_plans.append(obj)
                                
                                # CASE 3: PERSON_COVERED = 'P' → PENDING ACTIVE
                                elif person_covered == 'P':
                                    logging.info(f"[ELIGIBILITY] Plan {obj.get('COVERAGE_ID')} marked as PENDING ACTIVE (person_covered=P)")
                                    obj['PLAN_STATUS'] = 'Pending Active'
                                    pending_active_plans.append(obj)
                                
                                # CASE 4: PERSON_COVERED = 'Y' AND FUTURE START → PENDING ACTIVE
                                elif person_covered == 'Y' and cov_start and cov_start > today:
                                    logging.info(f"[ELIGIBILITY] Plan {obj.get('COVERAGE_ID')} marked as PENDING ACTIVE (person_covered=Y, start_date={cov_start} > today)")
                                    obj['PLAN_STATUS'] = 'Pending Active'
                                    pending_active_plans.append(obj)
                                
                                # CASE 5: PERSON_COVERED = 'Y' AND IN COVERAGE PERIOD → ACTIVE
                                elif person_covered == 'Y' and cov_start and cov_start <= today and (cov_end is None or cov_end >= today):
                                    logging.info(f"[ELIGIBILITY] Plan {obj.get('COVERAGE_ID')} marked as ACTIVE (person_covered=Y, in coverage period)")
                                    obj['PLAN_STATUS'] = 'Active'
                                    active_plans.append(obj)
                                
                                # CASE 6: DEFAULT → UNKNOWN
                                else:
                                    logging.warning(f"[ELIGIBILITY] Plan {obj.get('COVERAGE_ID')} marked as UNKNOWN (person_covered={person_covered}, start={cov_start}, end={cov_end})")
                                    obj['PLAN_STATUS'] = 'Unknown'
                                    inactive_plans.append(obj)  # Treat unknown as inactive for safety
                                        
                            except Exception as e:
                                logging.error(f"Error parsing eligibility record: {e}", exc_info=True)
                                inactive_plans.append(obj)
                        
                        # === DETERMINE MEMBER STATUS ===
                        # If member has BOTH active and pending plans, show as ACTIVE
                        if pending_active_plans and active_plans:
                            member_status = "ACTIVE"
                        elif pending_active_plans:
                            member_status = "PENDING ACTIVE"
                        elif active_plans:
                            member_status = "ACTIVE"
                        else:
                            member_status = "INACTIVE"
                                            
                        # === SORT PLANS: ACTIVE/PENDING FIRST, THEN INACTIVE BY DATE DESC ===
                        inactive_plans_sorted = sorted(
                            inactive_plans,
                            key=lambda x: datetime.fromisoformat(x.get("COVERAGE_START_DATE", "1900-01-01").split("T")[0]),
                            reverse=True
                        )

                        # === SORT ALL PLANS: PENDING ACTIVE → ACTIVE → INACTIVE (all by reverse chrono) ===
                        
                        # Sort each category by coverage start date (reverse chrono)
                        pending_active_plans_sorted = sorted(
                            pending_active_plans,
                            key=lambda x: datetime.fromisoformat(x.get("COVERAGE_START_DATE", "1900-01-01").split("T")[0]),
                            reverse=True
                        )
                        
                        active_plans_sorted = sorted(
                            active_plans,
                            key=lambda x: datetime.fromisoformat(x.get("COVERAGE_START_DATE", "1900-01-01").split("T")[0]),
                            reverse=True
                        )
                        
                        inactive_plans_sorted = sorted(
                            inactive_plans,
                            key=lambda x: datetime.fromisoformat(x.get("COVERAGE_START_DATE", "1900-01-01").split("T")[0]),
                            reverse=True
                        )
                        
                        # Combine in order: Pending Active → Active → Inactive
                        all_plans_ordered = pending_active_plans_sorted + active_plans_sorted + inactive_plans_sorted
                        
                        # === BUILD ELIGIBILITY RESPONSE WITHOUT LLM ===
                        eligibility_lines = []
                        
                        # Add status message
                        if member_status == "PENDING ACTIVE":
                            await post_app_event(variant="Pending Active Member Lookup", nuid=user_id, teamName=teamName, assistantName=assistantName)
                            eligibility_lines.append("The member is pending active.")
                        elif member_status == "ACTIVE":
                            await post_app_event(variant="Active Member Lookup", nuid=user_id, teamName=teamName, assistantName=assistantName)
                            eligibility_lines.append("The member is active.")
                        else:
                            await post_app_event(variant="Inactive Member Lookup", nuid=user_id, teamName=teamName, assistantName=assistantName)
                            eligibility_lines.append("The member does not have an active plan.")

                        ### DEPENDENT CODE ####
                        def resolve_subscriber_and_dependents(members_str, coverage_details_str, cov_start, cov_end, requested_mrn_value, exchange_subscriber_id="N/A"):
                            member_info = parse_members(members_str)
                            coverage_member_info = parse_member_coverage_details(coverage_details_str)

                            def normalize_member(member):
                                if not member:
                                    return None
                                return {
                                    "role": member.get("role") or "Dependent",
                                    "name": member.get("name") or "N/A",
                                    "mrn": member.get("mrn") or "N/A",
                                    "coverage_start_date": member.get("coverage_start_date") or cov_start,
                                    "coverage_end_date": member.get("coverage_end_date") or cov_end,
                                    "person_covered": member.get("person_covered") or "N/A",
                                    "exchange_subscriber_id": member.get("exchange_subscriber_id") or "N/A",
                                }

                            # Process coverage_member_info (WITH per-person dates) first,
                            # then fall back to member_info (no dates) only for MRNs not yet seen.
                            # Dedup key is MRN+name only — dates are NOT part of identity.
                            unique_members = []
                            seen_mrn_name = set()  # (mrn, name) — identity key, dates excluded

                            for raw_member in [
                                coverage_member_info.get("subscriber"),
                                *coverage_member_info.get("dependents", []),
                            ]:
                                normalized = normalize_member(raw_member)
                                if not normalized:
                                    continue
                                identity = (
                                    normalized["mrn"].strip().upper(),
                                    normalized["name"].strip().upper(),
                                )
                                if identity in seen_mrn_name:
                                    continue
                                seen_mrn_name.add(identity)
                                unique_members.append(normalized)

                            # Add from member_info only if MRN+name not already present
                            for raw_member in [
                                member_info.get("subscriber"),
                                *member_info.get("dependents", []),
                            ]:
                                normalized = normalize_member(raw_member)
                                if not normalized:
                                    continue
                                identity = (
                                    normalized["mrn"].strip().upper(),
                                    normalized["name"].strip().upper(),
                                )
                                if identity in seen_mrn_name:
                                    continue  # already have this person with real dates
                                seen_mrn_name.add(identity)
                                unique_members.append(normalized)

                            # FIXED: Prioritize "Self" role from database over requested MRN
                            # The person marked as "Self" is always the subscriber, regardless of which MRN was queried
                            subscriber = next(
                                (
                                    member
                                    for member in unique_members
                                    if member.get("role", "").strip().lower() in {"self", "subscriber"}
                                ),
                                None,
                            )

                            # If no "Self" found, try matching the requested MRN
                            if not subscriber:
                                requested_mrn_normalized = (requested_mrn_value or "").strip().upper()
                                subscriber = next(
                                    (
                                        member
                                        for member in unique_members
                                        if member.get("mrn", "").strip().upper() == requested_mrn_normalized
                                    ),
                                    None,
                                )

                            # Last resort: take the first member
                            if not subscriber and unique_members:
                                subscriber = unique_members[0]

                            dependents = []
                            for member in unique_members:
                                if subscriber and (
                                    (member.get("mrn") or "").strip().upper() == (subscriber.get("mrn") or "").strip().upper()
                                    and (member.get("name") or "").strip().upper() == (subscriber.get("name") or "").strip().upper()
                                ):
                                    continue
                                # Skip placeholder dependents (all N/A values)
                                if (member.get("mrn") == "N/A" and member.get("name") == "N/A" and 
                                    member.get("coverage_start_date") in ("N/A", cov_start) and 
                                    member.get("coverage_end_date") in ("N/A", cov_end)):
                                    continue
                                dependents.append(member)

                            return subscriber, dependents
                        ### DEPENDENT CODE ####

                        def get_status_icon(coverage_status_str, cov_start_str, cov_end_str, plan_number=None):
                            """
                            Generate HTML-formatted status icon with color based on coverage status.
                            Returns markdown-compatible HTML that frontend can render with colors.
                            
                            - Active: green check mark ✓
                            - Pending: purple hourglass ⏳
                            - Terminated/Inactive: red X ✗
                            """
                            status = (coverage_status_str or "").strip().upper()
                            
                            if not status or status == "N/A":
                                # Try to infer from dates
                                try:
                                    if cov_start_str and cov_start_str != "N/A":
                                        start_date = datetime.fromisoformat(cov_start_str.split("T")[0]) if "T" in cov_start_str else datetime.strptime(cov_start_str, "%Y-%m-%d")
                                        today = datetime.now().date()
                                        if start_date.date() > today:
                                            plan_text = f" Plan {plan_number}" if plan_number else ""
                                            return f'<span style="color: purple; font-weight: bold;">⏳ PENDING{plan_text}</span>'
                                except:
                                    pass
                            
                            plan_text = f" Plan {plan_number}" if plan_number else ""
                            if status in ("PENDING ACTIVE", "PENDING"):
                                return f'<span style="color: purple; font-weight: bold;">⏳ PENDING{plan_text}</span>'
                            elif status == "ACTIVE":
                                return f'<span style="color: green; font-weight: bold;">✓ ACTIVE{plan_text}</span>'
                            elif status in ("INACTIVE", "TERMINATED", "CANCELLED") or "TERMINAT" in status:
                                return f'<span style="color: red; font-weight: bold;">✗ INACTIVE{plan_text}</span>'
                            else:
                                # Default case
                                return f'<span style="color: orange; font-weight: bold;">? UNKNOWN{plan_text}</span>'

                        def determine_member_status(person_covered, cov_start, cov_end):
                            """
                            Determine individual member coverage status based on person_covered flag and dates.
                            Mirrors the SQL CASE logic from ELGB.sql for consistency.
                            
                            Returns: "Active", "Pending Active", "Inactive", or "Unknown"
                            """
                            today = date.today()
                            
                            # Parse dates
                            try:
                                if cov_start and cov_start != "N/A":
                                    if isinstance(cov_start, str):
                                        start_date = datetime.fromisoformat(cov_start.split("T")[0]).date() if "T" in cov_start else datetime.strptime(cov_start, "%Y-%m-%d").date()
                                    else:
                                        start_date = cov_start
                                else:
                                    start_date = None
                                    
                                if cov_end and cov_end != "N/A":
                                    if isinstance(cov_end, str):
                                        end_date = datetime.fromisoformat(cov_end.split("T")[0]).date() if "T" in cov_end else datetime.strptime(cov_end, "%Y-%m-%d").date()
                                    else:
                                        end_date = cov_end
                                    # Treat far future date as null
                                    if end_date >= date(4000, 1, 1):
                                        end_date = None
                                else:
                                    end_date = None
                            except:
                                start_date = None
                                end_date = None
                            
                            pc = (person_covered or "").strip().upper()
                            
                            # 1. PERSON_COVERED IN ('N', 'Q', 'X') → INACTIVE
                            if pc in ('N', 'Q', 'X'):
                                return "Inactive"
                            
                            # 2. PAST TERM DATE → INACTIVE
                            if end_date and end_date < today:
                                return "Inactive"
                            
                            # 3. PERSON_COVERED = 'P' → PENDING ACTIVE
                            if pc == 'P':
                                return "Pending Active"
                            
                            # 4. PERSON_COVERED = 'Y' AND FUTURE START → PENDING ACTIVE
                            if pc == 'Y' and start_date and start_date > today:
                                return "Pending Active"
                            
                            # 5. PERSON_COVERED = 'Y' AND IN COVERAGE PERIOD → ACTIVE
                            if pc == 'Y' and start_date and start_date <= today and (end_date is None or end_date >= today):
                                return "Active"
                            
                            # 6. DEFAULT → UNKNOWN
                            return "Unknown"

                        # Add all plans in order as compact blocks separated by dividers
                        eligibility_lines.append("")
                        total_plans = len(all_plans_ordered)
                        for idx, plan in enumerate(all_plans_ordered):
                            # Determine plan status for icon
                            cov_start_raw = plan.get("COVERAGE_START_DATE", "N/A")
                            cov_end_raw = plan.get("FINAL_COVERAGE_END_DATE", "N/A")
                            cov_start = cov_start_raw.split("T")[0] if cov_start_raw and cov_start_raw != "N/A" else "N/A"
                            cov_end = cov_end_raw.split("T")[0] if cov_end_raw and cov_end_raw != "N/A" else "N/A"
                            
                            # Infer status from dates and term reason
                            # Use PLAN_STATUS stamped during categorisation (PERSON_COVERED-based)
                            plan_status_val = (plan.get("PLAN_STATUS") or "").strip()
                            status_icon = get_status_icon(plan_status_val, cov_start, cov_end, plan_number=idx + 1)
                            
                            # If only 1 plan, don't use toggle heading (###); use ## instead
                            if total_plans == 1:
                                plan_heading = f"## {status_icon}"
                            else:
                                plan_heading = f"### {status_icon}"
                            
                            eligibility_lines.append(plan_heading)
                            eligibility_lines.append("")
                            
                            plan_name = plan.get("PLAN_GROUP_NAME", "N/A")
                            plan_group_id = plan.get("PLAN_GROUP_ID", "N/A")
                            exchange_policy_id = plan.get("EXCHANGE_POLICY_ID", "N/A")
                            eligibility_subgroup_id = plan.get("ELIGIBILITY_SUBGROUP_ID", "N/A")
                            members_agg = plan.get("MEMBERS", "N/A")
                            member_coverage_details = plan.get("MEMBER_COVERAGE_DETAILS", "")
                            
                            # Handle None values
                            term_reason_raw = plan.get("COVERAGE_TERM_REASON_CODE")
                            term_reason = term_reason_raw.strip() if term_reason_raw else ""
                            
                            term_date_raw = plan.get("FINAL_COVERAGE_END_DATE")
                            term_date = term_date_raw.strip() if term_date_raw else ""

                            exchange_subscriber_id = plan.get("GROUP_SUBSCRIBER_ID", "N/A")

                            ### DEPENDENT CODE ###
                            # Build subscriber/dependent tables
                            subscriber, dependents = resolve_subscriber_and_dependents(
                                members_agg,
                                member_coverage_details,
                                cov_start,
                                cov_end,
                                rmrn,
                                exchange_subscriber_id,
                            )

                            if subscriber:
                                subscriber_name = subscriber.get("name") or "N/A"
                                subscriber_mrn = subscriber.get("mrn") or "N/A"
                                subscriber_cov_start = subscriber.get("coverage_start_date") or cov_start
                                subscriber_cov_end = subscriber.get("coverage_end_date") or cov_end
                                subscriber_person_covered = subscriber.get("person_covered") or "N/A"
                                # Use individual person_covered if available, otherwise fall back to plan status
                                if subscriber_person_covered and subscriber_person_covered != "N/A":
                                    subscriber_cov_status = determine_member_status(subscriber_person_covered, subscriber_cov_start, subscriber_cov_end)
                                else:
                                    subscriber_cov_status = (plan.get("PLAN_STATUS") or ("Terminated" if term_reason else "Active")).strip()
                            else:
                                subscriber_name = "N/A"
                                subscriber_mrn = "N/A"
                                subscriber_cov_start = cov_start
                                subscriber_cov_end = cov_end
                                subscriber_cov_status = (plan.get("PLAN_STATUS") or ("Terminated" if term_reason else "Active")).strip()

                            eligibility_lines.append("#### Subscriber")
                            eligibility_lines.append("| Name | MRN | Coverage Start Date | Coverage End Date | Coverage Status | Exchange Subscriber ID |")
                            eligibility_lines.append("| --- | --- | --- | --- | --- | --- |")
                            eligibility_lines.append(f"| {subscriber_name} | {subscriber_mrn} | {subscriber_cov_start} | {subscriber_cov_end} | {subscriber_cov_status} | {exchange_subscriber_id} |")
                            eligibility_lines.append("")

                            # Only show Dependents table if there are actual dependents
                            if dependents:
                                eligibility_lines.append("#### Dependents")
                                eligibility_lines.append("| Relationship | Name | MRN | Coverage Start Date | Coverage End Date | Coverage Status | Exchange Subscriber ID |")
                                eligibility_lines.append("| --- | --- | --- | --- | --- | --- | --- |")
                                for dep in dependents:
                                    dep_role = dep.get("role") or "Dependent"
                                    dep_name = dep.get("name") or "N/A"
                                    dep_mrn = dep.get("mrn") or "N/A"
                                    dep_cov_start = dep.get("coverage_start_date") or "N/A"
                                    dep_cov_end = dep.get("coverage_end_date") or "N/A"
                                    dep_person_covered = dep.get("person_covered") or "N/A"
                                    # Use individual person_covered if available, otherwise fall back to plan status
                                    if dep_person_covered and dep_person_covered != "N/A":
                                        dep_cov_status = determine_member_status(dep_person_covered, dep_cov_start, dep_cov_end)
                                    else:
                                        dep_cov_status = (plan.get("PLAN_STATUS") or ("Terminated" if term_reason else "Active")).strip()
                                    eligibility_lines.append(
                                        f"| {dep_role} | {dep_name} | {dep_mrn} | {dep_cov_start} | {dep_cov_end} | {dep_cov_status} | {exchange_subscriber_id} |"
                                    )
                                eligibility_lines.append("")

                            eligibility_lines.append("#### Plan Details")
                            term_reason_display = term_reason if term_reason else "N/A"
                            term_date_display = term_date.split("T")[0] if term_date else "N/A"

                            # Capture subscriber_name for session-level use (first plan only)
                            if subscriber and subscriber.get("name") and not subscriber_name:
                                subscriber_name = str(subscriber.get("name", "")).strip()

                            eligibility_lines.append(f"- **Plan Name:** {plan_name}")
                            eligibility_lines.append(f"- **Plan Group ID:** {plan_group_id}")
                            eligibility_lines.append(f"- **Exchange Policy ID:** {exchange_policy_id}")
                            eligibility_lines.append(f"- **Eligibility Subgroup ID:** {eligibility_subgroup_id}")
                            eligibility_lines.append(f"- **Coverage Start Date:** {cov_start}")
                            eligibility_lines.append(f"- **Coverage End Date:** {cov_end}")
                            # Add coverage status with icon — use PLAN_STATUS stamped during categorisation
                            plan_status_detail = (plan.get("PLAN_STATUS") or "").strip()
                            status_icon_detail = get_status_icon(plan_status_detail, cov_start, cov_end)
                            eligibility_lines.append(f"- **Coverage Status:** {status_icon_detail}")
                            # Only show term reason/date for Inactive plans (not Active or Pending Active)
                            if plan_status_detail not in ("Active", "Pending Active"):
                                if term_reason:
                                    eligibility_lines.append(f"- **Term Reason:** {term_reason_display}")
                                if term_date:
                                    eligibility_lines.append(f"- **Term Date:** {term_date_display}")
                            eligibility_lines.append("")
                            if idx < len(all_plans_ordered) - 1:
                                eligibility_lines.append("---")
                                eligibility_lines.append("")
                        
                        eligibility_lines.append("---")
                        eligibility_lines.append("")
                        
                        # Add summary section
                        eligibility_lines.append("## Eligibility and Plan Information")
                        eligibility_lines.append("")
                        
                        total_plans = len(all_plans_ordered)
                        if all_plans_ordered:
                            earliest_cov_start = min(
                                datetime.fromisoformat(p.get("COVERAGE_START_DATE", "1900-01-01").split("T")[0]).date() 
                                for p in all_plans_ordered
                            )
                            latest_cov_end = max(
                                (datetime.fromisoformat((p.get("FINAL_COVERAGE_END_DATE") or "4000-12-31").split("T")[0]).date())
                                for p in all_plans_ordered
                            ) if all_plans_ordered else datetime.date(4000, 12, 31)
                            coverage_range = f"{earliest_cov_start} to {latest_cov_end}"
                        else:
                            coverage_range = "N/A"
                        
                        eligibility_lines.append(f"Member's current status: {member_status}. Total of {total_plans} plans listed covering the period from {coverage_range}.")
                        eligibility_lines.append("")
                        eligibility_lines.append("This information is retrieved from the TapMem Eligibility Database.")
                        
                        # Combine all lines
                        eligibility_result = "\n".join(eligibility_lines)
                        logging.info(f"[On Exchange Eligibility] Built TapMem eligibility result. Length: {len(eligibility_result)} chars, Plans: {len(all_plans_ordered)}")
                    else:
                        logging.info("[On Exchange Eligibility] No TapMem data found (inner_json_strings is empty)")
     

                    _emit_background_status(
                        "Gathering billing data...",
                        "PROCESSING",
                    )              
                

                    if region_code in ["NCR", "SCR"]:
                        billing_task = billing_tool.ainvoke({"nuid": user_id, "smart_note_id": smart_note_id, "mrn": rmrn, "rmrn": rmrn, "region_code": region_code, "toDate": toDate, "fromDate": fromDate, "older_than_three_years": older_than_three_years, "cancelled_subgroup_ids": list(cancelled_subgroup_ids)})
                    else:
                        billing_task = billing_tool.ainvoke({"nuid": user_id, "smart_note_id": smart_note_id, "mrn": mrn, "rmrn": rmrn, "region_code": region_code, "toDate": toDate, "fromDate": fromDate, "older_than_three_years": older_than_three_years, "cancelled_subgroup_ids": list(cancelled_subgroup_ids)})

                    membership_lob = ""
                    billing_account_info = ""

                    # Run billing first so we can determine LOB before invoking premium
                    billing_result = await billing_task
                    if isinstance(billing_result, Exception):
                        logging.exception("Billing workflow failed", exc_info=billing_result)
                        billing_result = "No Billing data found!"

                    # Parse LOB and billing account info from billing result
                    try:
                        billing_parsed = json.loads(billing_result) if isinstance(billing_result, str) else billing_result
                        if isinstance(billing_parsed, dict) and "membershipLineOfBusiness" in billing_parsed and "billing_summary" in billing_parsed and "isCancelled" in billing_parsed:
                            membership_lob = billing_parsed.get("membershipLineOfBusiness", "")
                            
                            # Extract billing account details with LOB
                            accounts = billing_parsed.get("subscriber", {}).get("billingAccounts", [])
                            if accounts:
                                account_details = []
                                for acct in accounts:
                                    acct_id = acct.get("BILLING_ACCOUNT_ID", "")
                                    acct_number = acct.get("BILLING_ACCOUNT_NUMBER", acct.get("accountNumber", ""))
                                    if acct_id or acct_number:
                                        account_details.append(f"Account ID: {acct_id}, Account Identifier: {acct_number}, LOB: {membership_lob}")
                                if account_details:
                                    billing_account_info = " | ".join(account_details)
                            
                            billing_result = billing_parsed.get("billing_summary", "")
                            isCancelled = billing_parsed.get("isCancelled", False)
                            if isCancelled:
                                billing_result += "\n\nThis member has cancelled plan(s). All billing accounts associated with the cancelled plans have been removed from this section."
                            save_to_blob(user_id, smart_note_id, membership_lob, blob_prefix="case360_smartnote_memory/membership_lob")
                    except (json.JSONDecodeError, TypeError):
                        logging.warning("[ROUTER] Could not parse billing JSON, using billing_result as-is")
                        save_to_blob(user_id, smart_note_id, membership_lob="error", blob_prefix="case360_smartnote_memory/membership_lob")

                    # Now that LOB is known, invoke premium with the correct exchange_type
                    is_indoff = (membership_lob in ("Individual Off-Exchange", "Individual On and Off-Exchange"))
                    is_ca_indoff = is_indoff and region_code in ["NCR", "SCR"]

                    # -------------------------------------------------------
                    # Premium routing
                    # NCR/SCR: use actual plan presence — plans can live in
                    #   both TapMem (on-exchange) and FS (off-exchange).
                    # COL and others: check billing LOB for dual exchange type.
                    # Non-NCR/SCR: all plans (on AND off-exchange) are in
                    #   TapMem, so use billing LOB to pick the query.
                    # -------------------------------------------------------
                    offex_premium_result = None
                    onex_premium_result  = None

                    # Detect if member has both exchange types based on billing LOB
                    has_dual_exchange = (membership_lob == "Individual On and Off-Exchange")

                    if region_code in ["NCR", "SCR"]:
                        _has_onex_plans  = bool(inner_json_strings)
                        _has_offex_plans = bool(all_offex)

                        if _has_offex_plans:
                            logging.info("[PREMIUM] NCR/SCR — off-exchange plans found, fetching INDOFF premium (ORMB)")
                            _emit_background_status("Retrieving Off-Exchange premium data from ORMB...", "PROCESSING")
                            try:
                                offex_premium_result = await premium_tool.ainvoke({
                                    "nuid": user_id, "teamName": teamName, "sessionId": sessionId,
                                    "assistantName": assistantName, "query": user_query,
                                    "mrn": rmrn, "rmrn": rmrn, "region_code": region_code,
                                    "premium_json": False, "exchange_type": "off_exchange"
                                })
                            except Exception as e:
                                logging.warning(f"[PREMIUM] Off-exchange premium fetch failed: {e}")

                        if _has_onex_plans:
                            logging.info("[PREMIUM] NCR/SCR — on-exchange plans found, fetching INDON premium (TapMem)")
                            _emit_background_status("Retrieving On-Exchange premium data from TapMem...", "PROCESSING")
                            try:
                                onex_premium_result = await premium_tool.ainvoke({
                                    "nuid": user_id, "teamName": teamName, "sessionId": sessionId,
                                    "assistantName": assistantName, "query": user_query,
                                    "mrn": mrn, "rmrn": rmrn, "region_code": region_code,
                                    "premium_json": False, "exchange_type": "on_exchange"
                                })
                            except Exception as e:
                                logging.warning(f"[PREMIUM] On-exchange premium fetch failed: {e}")

                        if not _has_onex_plans and not _has_offex_plans:
                            # No eligibility at all — fall back to billing LOB
                            logging.warning("[PREMIUM] NCR/SCR — no eligibility plans found, falling back to billing LOB")
                            _emit_background_status("Retrieving premium data...", "PROCESSING")
                            try:
                                if is_indoff:
                                    offex_premium_result = await premium_tool.ainvoke({
                                        "nuid": user_id, "teamName": teamName, "sessionId": sessionId,
                                        "assistantName": assistantName, "query": user_query,
                                        "mrn": rmrn, "rmrn": rmrn, "region_code": region_code,
                                        "premium_json": False, "exchange_type": "off_exchange"
                                    })
                                else:
                                    onex_premium_result = await premium_tool.ainvoke({
                                        "nuid": user_id, "teamName": teamName, "sessionId": sessionId,
                                        "assistantName": assistantName, "query": user_query,
                                        "mrn": mrn, "rmrn": rmrn, "region_code": region_code,
                                        "premium_json": False, "exchange_type": "on_exchange"
                                    })
                            except Exception as e:
                                logging.warning(f"[PREMIUM] Fallback premium fetch failed: {e}")

                    elif has_dual_exchange:
                        # COL or other regions with "Individual On and Off-Exchange" LOB
                        # Member has BOTH on-exchange and off-exchange plans
                        # Need to run BOTH premium queries (INDON and INDOFF)
                        logging.info(f"[PREMIUM] {region_code} — Dual exchange detected (LOB: {membership_lob}), fetching both INDON and INDOFF premium")
                        
                        # Fetch OFF-EXCHANGE premium (PREM_QUERY_INDOFF from ORMB)
                        _emit_background_status("Retrieving Off-Exchange premium data from ORMB...", "PROCESSING")
                        try:
                            offex_premium_result = await premium_tool.ainvoke({
                                "nuid": user_id, "teamName": teamName, "sessionId": sessionId,
                                "assistantName": assistantName, "query": user_query,
                                "mrn": rmrn, "rmrn": rmrn, "region_code": region_code,
                                "premium_json": False, "exchange_type": "off_exchange"
                            })
                            logging.info(f"[PREMIUM] {region_code} — Off-exchange premium fetched successfully")
                        except Exception as e:
                            logging.warning(f"[PREMIUM] {region_code} — Off-exchange premium fetch failed: {e}")

                        # Fetch ON-EXCHANGE premium (PREM_QUERY_INDON from TapMem)
                        _emit_background_status("Retrieving On-Exchange premium data from TapMem...", "PROCESSING")
                        try:
                            onex_premium_result = await premium_tool.ainvoke({
                                "nuid": user_id, "teamName": teamName, "sessionId": sessionId,
                                "assistantName": assistantName, "query": user_query,
                                "mrn": mrn, "rmrn": rmrn, "region_code": region_code,
                                "premium_json": False, "exchange_type": "on_exchange"
                            })
                            logging.info(f"[PREMIUM] {region_code} — On-exchange premium fetched successfully")
                        except Exception as e:
                            logging.warning(f"[PREMIUM] {region_code} — On-exchange premium fetch failed: {e}")

                    else:
                        # Non-NCR/SCR, single exchange type: all plans (on AND off-exchange) live in TapMem.
                        # Use billing LOB to select the correct premium query.
                        exchange_type = "off_exchange" if is_indoff else "on_exchange"
                        logging.info(f"[PREMIUM] Non-NCR/SCR — using billing LOB ({membership_lob}), exchange_type={exchange_type}")
                        _emit_background_status(
                            "Retrieving Off-Exchange premium data from ORMB..." if is_indoff else "Retrieving On-Exchange premium data from TapMem...",
                            "PROCESSING"
                        )
                        try:
                            _prem = await premium_tool.ainvoke({
                                "nuid": user_id, "teamName": teamName, "sessionId": sessionId,
                                "assistantName": assistantName, "query": user_query,
                                "mrn": rmrn if is_indoff else mrn, "rmrn": rmrn,
                                "region_code": region_code,
                                "premium_json": False, "exchange_type": exchange_type
                            })
                            if is_indoff:
                                offex_premium_result = _prem
                            else:
                                onex_premium_result = _prem
                        except Exception as e:
                            logging.exception("Premium workflow failed", exc_info=e)

                    # Combine premium results
                    _good_offex_prem = (
                        offex_premium_result
                        and not str(offex_premium_result).startswith("No premium")
                        and offex_premium_result not in ("No premium data found.", "No premium data found")
                    )
                    _good_onex_prem = (
                        onex_premium_result
                        and not str(onex_premium_result).startswith("No premium")
                        and onex_premium_result not in ("No premium data found.", "No premium data found")
                    )

                    if _good_offex_prem and _good_onex_prem:
                        premium_result = (
                            "## Off-Exchange Premium History\n\n"
                            + offex_premium_result
                            + "\n\n---\n\n## On-Exchange Premium History\n\n"
                            + onex_premium_result
                        )
                        logging.info("[PREMIUM] Combined off-exchange + on-exchange premium")
                    elif _good_offex_prem:
                        premium_result = offex_premium_result
                        logging.info("[PREMIUM] Off-exchange premium only")
                    elif _good_onex_prem:
                        premium_result = onex_premium_result
                        logging.info("[PREMIUM] On-exchange premium only")
                    else:
                        premium_result = "No Premium data found!"
                        logging.warning("[PREMIUM] No premium data from either source")

                    _emit_background_status("Extracting credit balance...", "PROCESSING")
                    credit_balance = credit_balance_markdown(billing_result)
                    _emit_background_status("Member lookup complete. Compiling response...", "PROCESSING")

                    # -------------------------------------------------------
                    # Build off-exchange eligibility display block
                    # (all_offex already populated from concurrent fetch above)
                    # -------------------------------------------------------
                    if region_code in ["NCR", "SCR"]:
                        if all_offex:
                            today = date.today()
                            offex_active = []
                            offex_inactive = []
                            offex_pending = []

                            for plan in all_offex:
                                plan_status = (plan.get("PLAN_STATUS") or "").strip()
                                if plan_status == "Pending Active":
                                    offex_pending.append(plan)
                                elif plan_status == "Active":
                                    offex_active.append(plan)
                                elif plan_status == "Inactive":
                                    offex_inactive.append(plan)
                                else:
                                    cov_start_str = plan.get("COVERAGE_START_DATE")
                                    cov_end_str = plan.get("COVERAGE_END_DATE")
                                    cov_status = (plan.get("COVERAGE_STATUS") or "").upper()
                                    try:
                                        cov_start_d = datetime.strptime(cov_start_str, "%d-%b-%y").date() if cov_start_str else None
                                    except (ValueError, TypeError):
                                        cov_start_d = None
                                    try:
                                        cov_end_d = datetime.strptime(cov_end_str, "%d-%b-%y").date() if cov_end_str else None
                                    except (ValueError, TypeError):
                                        cov_end_d = None
                                    if "TERMINAT" in cov_status or (cov_end_d and cov_end_d < today):
                                        offex_inactive.append(plan)
                                    elif cov_start_d and cov_start_d > today:
                                        offex_pending.append(plan)
                                    else:
                                        offex_active.append(plan)

                            # If member has BOTH active and pending plans, show as ACTIVE
                            if offex_pending and offex_active:
                                offex_status = "ACTIVE"
                                await post_app_event(variant="Active Member Lookup", nuid=user_id, teamName=teamName, assistantName=assistantName)
                            elif offex_pending:
                                offex_status = "PENDING ACTIVE"
                                await post_app_event(variant="Pending Active Member Lookup", nuid=user_id, teamName=teamName, assistantName=assistantName)
                            elif offex_active:
                                offex_status = "ACTIVE"
                                await post_app_event(variant="Active Member Lookup", nuid=user_id, teamName=teamName, assistantName=assistantName)
                            else:
                                offex_status = "INACTIVE"
                                await post_app_event(variant="Inactive Member Lookup", nuid=user_id, teamName=teamName, assistantName=assistantName)

                            all_offex = (
                                sorted(offex_pending, key=lambda x: x.get("COVERAGE_START_DATE", ""), reverse=True) +
                                sorted(offex_active, key=lambda x: x.get("COVERAGE_START_DATE", ""), reverse=True) +
                                sorted(offex_inactive, key=lambda x: x.get("COVERAGE_START_DATE", ""), reverse=True)
                            )

                            # Build cancelled_subgroup_ids and subgroup_coverage_map from off-exchange plans
                            CANCELLED_PLAN_CUTOFF = date(2023, 1, 1)
                            offex_subgroup_plan_status = {}
                            for p in all_offex:
                                cov_start_str = p.get("COVERAGE_START_DATE")
                                cov_end_str = p.get("COVERAGE_END_DATE")
                                subgroup_id = str(p.get("ELIGIBILITY_SUBGROUP_ID", ""))
                                if not subgroup_id:
                                    continue
                                try:
                                    cov_start_date = datetime.strptime(cov_start_str, "%d-%b-%y").date() if cov_start_str else None
                                except (ValueError, AttributeError, TypeError):
                                    cov_start_date = None
                                if not cov_start_date or cov_start_date < CANCELLED_PLAN_CUTOFF:
                                    continue
                                is_cancelled_offex = cov_start_str and cov_end_str and cov_start_str == cov_end_str
                                if subgroup_id not in offex_subgroup_plan_status:
                                    offex_subgroup_plan_status[subgroup_id] = {"cancelled": False, "non_cancelled": False}
                                if is_cancelled_offex:
                                    offex_subgroup_plan_status[subgroup_id]["cancelled"] = True
                                else:
                                    offex_subgroup_plan_status[subgroup_id]["non_cancelled"] = True

                            for subgroup_id, status in offex_subgroup_plan_status.items():
                                if status["cancelled"] and not status["non_cancelled"]:
                                    cancelled_subgroup_ids.add(subgroup_id)

                            for p in all_offex:
                                sg_id = str(p.get("ELIGIBILITY_SUBGROUP_ID", ""))
                                cov_start = p.get("COVERAGE_START_DATE", "")
                                cov_end = p.get("COVERAGE_END_DATE") or "4000-12-31"
                                if sg_id and cov_start:
                                    subgroup_coverage_map.setdefault(sg_id, []).append((cov_start, cov_end))

                            save_to_blob(user_id, smart_note_id, subgroup_coverage_map, blob_prefix="case360_smartnote_memory/subgroup_coverage_map")
                            logging.info(f"[CA-OFFEX-SQL] cancelled_subgroup_ids={len(cancelled_subgroup_ids)}, subgroup_coverage_map={len(subgroup_coverage_map)}")

                            # Save eligibility_json_cache — strip members list and PII fields
                            offex_json_strings = []
                            for p in all_offex:
                                p_copy = {k: v for k, v in p.items() if k != "members"}
                                p_copy = strip_pii_keys(p_copy)
                                offex_json_strings.append(json.dumps(p_copy))
                            save_to_blob(user_id, smart_note_id, offex_json_strings, blob_prefix="case360_smartnote_memory/eligibility_json_cache")

                            # Build eligibility output — same format as on-exchange
                            eligibility_lines = []
                            if offex_status == "PENDING ACTIVE":
                                eligibility_lines.append("The member is pending active.")
                            elif offex_status == "ACTIVE":
                                eligibility_lines.append("The member is active.")
                            else:
                                eligibility_lines.append("The member does not have an active plan.")
                            eligibility_lines.append("")

                            def get_offex_status_icon(coverage_status_str, cov_start_str=None, cov_end_str=None, plan_number=None):
                                """
                                Generate HTML-formatted status icon with color based on coverage status.
                                Identical logic to get_status_icon — PENDING before ACTIVE, exact equality.
                                """
                                status = (coverage_status_str or "").strip().upper()

                                if not status or status == "N/A":
                                    # Try to infer from dates
                                    try:
                                        if cov_start_str and cov_start_str != "N/A":
                                            start_date = datetime.fromisoformat(cov_start_str.split("T")[0]) if "T" in cov_start_str else datetime.strptime(cov_start_str, "%Y-%m-%d")
                                            if start_date.date() > datetime.now().date():
                                                plan_text = f" Plan {plan_number}" if plan_number else ""
                                                return f'<span style="color: purple; font-weight: bold;">⏳ PENDING{plan_text}</span>'
                                    except Exception:
                                        pass

                                plan_text = f" Plan {plan_number}" if plan_number else ""
                                if status in ("PENDING ACTIVE", "PENDING"):
                                    return f'<span style="color: purple; font-weight: bold;">⏳ PENDING{plan_text}</span>'
                                elif status == "ACTIVE":
                                    return f'<span style="color: green; font-weight: bold;">✓ ACTIVE{plan_text}</span>'
                                elif status in ("INACTIVE", "TERMINATED", "CANCELLED") or "TERMINAT" in status:
                                    return f'<span style="color: red; font-weight: bold;">✗ INACTIVE{plan_text}</span>'
                                else:
                                    return f'<span style="color: orange; font-weight: bold;">? UNKNOWN{plan_text}</span>'

                            total_plans = len(all_offex)
                            for idx, plan in enumerate(all_offex):
                                # Extract dates and status FIRST before using them
                                cov_start = plan.get("COVERAGE_START_DATE", "N/A")
                                cov_end = plan.get("COVERAGE_END_DATE", "N/A")
                                cov_status = plan.get("COVERAGE_STATUS", "N/A")
                                
                                status_icon = get_offex_status_icon(cov_status, cov_start, cov_end, plan_number=idx + 1)
                                
                                # If only 1 plan, don't use toggle heading (###); use ## instead
                                if total_plans == 1:
                                    plan_heading = f"## {status_icon}"
                                else:
                                    plan_heading = f"### {status_icon}"
                                
                                eligibility_lines.append(plan_heading)
                                eligibility_lines.append("")

                                plan_name = plan.get("PLAN_GROUP_NAME", "N/A")
                                plan_group_id = plan.get("PLAN_GROUP_ID", "N/A")
                                eligibility_subgroup_id = plan.get("ELIGIBILITY_SUBGROUP_ID", "N/A")
                                term_reason_raw = plan.get("TERM_REASON", "")
                                term_reason = term_reason_raw.strip() if term_reason_raw else ""
                                term_date_display = cov_end if cov_end and cov_end != "N/A" else "N/A"

                                plan_members = plan.get("members", [])
                                # Use PERSON_REL_TO_SUBSCRIBER_CODE to identify subscriber
                                # PERSON_REL_TO_SUBSCRIBER_CODE = "SUBSCRIBER" for the main subscriber
                                subscriber_row = next(
                                    (m for m in plan_members if (m.get("role") or "").upper() == "SUBSCRIBER"),
                                    plan_members[0] if plan_members else None
                                )
                                # All other rows are dependents, identified by their relationship code
                                dependent_rows = [m for m in plan_members if m is not subscriber_row]

                                if subscriber_row:
                                    sub_first = (subscriber_row.get('first_name') or '').strip()
                                    sub_middle = (subscriber_row.get('middle_name') or '').strip()
                                    sub_last = (subscriber_row.get('last_name') or '').strip()
                                    sub_name_parts = [sub_first, sub_middle, sub_last]
                                    sub_name = ' '.join(p for p in sub_name_parts if p) or "N/A"
                                    sub_mrn_pfx = subscriber_row.get("mrn_pfx", "")
                                    sub_mrn_base = subscriber_row.get("mrn", "N/A")
                                    # Pad mrn_base to 10 digits with leading zeros to preserve all digits
                                    if sub_mrn_base != "N/A":
                                        sub_mrn_base_padded = sub_mrn_base.zfill(10)
                                        sub_mrn = sub_mrn_pfx + sub_mrn_base_padded
                                    else:
                                        sub_mrn = "N/A"
                                    # Get subscriber's individual coverage dates and status
                                    sub_cov_start = subscriber_row.get("coverage_start_date", "N/A")
                                    sub_cov_end = subscriber_row.get("coverage_end_date", "N/A")
                                    sub_cov_status = subscriber_row.get("coverage_status", "N/A")
                                    if not subscriber_name or subscriber_name == "N/A":
                                        subscriber_name = sub_name
                                else:
                                    sub_name = "N/A"
                                    sub_mrn = "N/A"
                                    sub_cov_start = "N/A"
                                    sub_cov_end = "N/A"
                                    sub_cov_status = "N/A"

                                eligibility_lines.append("#### Subscriber")
                                eligibility_lines.append("| Name | MRN | Coverage Start Date | Coverage End Date | Coverage Status |")
                                eligibility_lines.append("| --- | --- | --- | --- | --- |")
                                eligibility_lines.append(f"| {sub_name} | {sub_mrn} | {sub_cov_start} | {sub_cov_end} | {sub_cov_status} |")
                                eligibility_lines.append("")

                                if dependent_rows:
                                    eligibility_lines.append("#### Dependents")
                                    eligibility_lines.append("| Relationship | Name | MRN | Coverage Start Date | Coverage End Date | Coverage Status |")
                                    eligibility_lines.append("| --- | --- | --- | --- | --- | --- |")
                                    for dep in dependent_rows:
                                        dep_role = dep.get("role") or "Dependent"
                                        dep_first = (dep.get('first_name') or '').strip()
                                        dep_middle = (dep.get('middle_name') or '').strip()
                                        dep_last = (dep.get('last_name') or '').strip()
                                        dep_name_parts = [dep_first, dep_middle, dep_last]
                                        dep_name = ' '.join(p for p in dep_name_parts if p) or "N/A"
                                        dep_mrn_pfx = dep.get("mrn_pfx", "")
                                        dep_mrn_base = dep.get("mrn", "N/A")
                                        # Pad mrn_base to 10 digits with leading zeros to preserve all digits
                                        if dep_mrn_base != "N/A":
                                            dep_mrn_base_padded = dep_mrn_base.zfill(10)
                                            dep_mrn = dep_mrn_pfx + dep_mrn_base_padded
                                        else:
                                            dep_mrn = "N/A"
                                        dep_cov_start = dep.get("coverage_start_date", "N/A")
                                        dep_cov_end = dep.get("coverage_end_date", "N/A")
                                        dep_cov_status = dep.get("coverage_status", "N/A")
                                        eligibility_lines.append(
                                            f"| {dep_role} | {dep_name} | {dep_mrn} | {dep_cov_start} | {dep_cov_end} | {dep_cov_status} |"
                                        )
                                    eligibility_lines.append("")

                                eligibility_lines.append("#### Plan Details")
                                eligibility_lines.append(f"- **Plan Name:** {plan_name}")
                                eligibility_lines.append(f"- **Plan Group ID:** {plan_group_id}")
                                eligibility_lines.append(f"- **Eligibility Subgroup ID:** {eligibility_subgroup_id}")
                                eligibility_lines.append(f"- **Coverage Start Date:** {cov_start}")
                                eligibility_lines.append(f"- **Coverage End Date:** {cov_end}")
                                status_icon_detail = get_offex_status_icon(cov_status, cov_start, cov_end)
                                eligibility_lines.append(f"- **Coverage Status:** {status_icon_detail}")
                                # Only show Term Reason and Term Date if plan is NOT Active or Pending Active
                                plan_status_offex = (plan.get("PLAN_STATUS") or "").strip()
                                if plan_status_offex not in ("Active", "Pending Active"):
                                    if term_reason:
                                        eligibility_lines.append(f"- **Term Reason:** {term_reason}")
                                    if cov_status and "TERMINAT" in cov_status.upper() and cov_end != "N/A":
                                        eligibility_lines.append(f"- **Term Date:** {term_date_display}")
                                eligibility_lines.append("")
                                if idx < len(all_offex) - 1:
                                    eligibility_lines.append("---")
                                    eligibility_lines.append("")

                            eligibility_lines.append("---")
                            eligibility_lines.append("")
                            eligibility_lines.append("## Eligibility and Plan Information")
                            eligibility_lines.append("")

                            total_plans = len(all_offex)
                            def _parse_offex_date(s):
                                if not s:
                                    return date(1900, 1, 1)
                                s = str(s).split("T")[0].strip()
                                for fmt in ("%Y-%m-%d", "%d-%b-%y", "%d-%b-%Y"):
                                    try:
                                        return datetime.strptime(s, fmt).date()
                                    except (ValueError, TypeError):
                                        pass
                                return date(1900, 1, 1)

                            earliest_cov_start = min(_parse_offex_date(p.get("COVERAGE_START_DATE", "")) for p in all_offex)
                            latest_cov_end = max(_parse_offex_date(p.get("COVERAGE_END_DATE", "") or "4000-12-31") for p in all_offex)
                            coverage_range = f"{earliest_cov_start} to {latest_cov_end}"

                            eligibility_lines.append(f"Member's current status: {offex_status}. Total of {total_plans} plans listed covering the period from {coverage_range}.")
                            eligibility_lines.append("")
                            eligibility_lines.append("This information is retrieved from the FS Eligibility Database.")

                            offex_eligibility_block = "\n".join(eligibility_lines)
                            logging.info(f"[CA-OFFEX-SQL] Built eligibility with {len(all_offex)} plans, status={offex_status}")

                            # Combine with any on-exchange result already built above
                            logging.info(f"[ELIGIBILITY-COMBINE] Checking combination. eligibility_result length: {len(eligibility_result)}, starts with: {eligibility_result[:100] if eligibility_result else 'EMPTY'}")
                            _onex_has_data = (
                                eligibility_result
                                and eligibility_result not in (
                                    "No eligibility data found",
                                    "No eligibility data found for California Off-Exchange member.",
                                )
                                and not eligibility_result.startswith("No eligibility data found")
                            )
                            logging.info(f"[ELIGIBILITY-COMBINE] _onex_has_data={_onex_has_data}, has offex_block={bool(offex_eligibility_block)}")
                            if _onex_has_data:
                                logging.info("[ELIGIBILITY-COMBINE] Combining FS (off-exchange) and TapMem (on-exchange) plans")
                                eligibility_result = (
                                    "### Off-Exchange (FS) Plans\n\n"
                                    + offex_eligibility_block
                                    + "\n\n---\n\n### On-Exchange (TapMem) Plans\n\n"
                                    + eligibility_result
                                )
                                logging.info(f"[ELIGIBILITY-COMBINE] Combined result length: {len(eligibility_result)} characters")
                            else:
                                logging.info("[ELIGIBILITY-COMBINE] Using FS (off-exchange) plans only")
                                eligibility_result = offex_eligibility_block
                        else:
                            logging.warning("[CA-OFFEX-SQL] No off-exchange plans found for NCR/SCR member")
                            if not eligibility_result or eligibility_result.startswith("No eligibility data found"):
                                eligibility_result = "No eligibility data found for this member."

                    # Add MRN & Region Code: Response
                    mrn_header = f"## MRN: {rmrn}\n\n## Region Code: {region_code}\n\n"
                    data_output = f"## Eligibility Details\n{eligibility_result}\n\n\n## Billing Details\n{billing_result}\n\n\n## Premium Details\n{premium_result}\n\n\n## Credit Balance\n{credit_balance}"

            _emit_background_status("Saving member data...", "PROCESSING")
            # Scrub member-identifying lines before persisting
            sanitized_eligibility = strip_member_info(eligibility_result)
            sanitized_all_member = strip_member_info(data_output)

            # Save plan, billing, premium and credit balance details to Blob Storage
            await asyncio.gather(
                asyncio.to_thread(save_to_blob, user_id, smart_note_id, sanitized_eligibility, blob_prefix="case360_smartnote_memory/eligibility_plan_cache"),
                asyncio.to_thread(save_to_blob, user_id, smart_note_id, billing_result, blob_prefix="case360_smartnote_memory/billing_cache"),
                asyncio.to_thread(save_to_blob, user_id, smart_note_id, premium_result, blob_prefix="case360_smartnote_memory/premium_cache"),
                asyncio.to_thread(save_to_blob, user_id, smart_note_id, credit_balance, blob_prefix="case360_smartnote_memory/credit_balance_cache"),
                asyncio.to_thread(save_to_blob, user_id, smart_note_id, sanitized_all_member, blob_prefix="case360_smartnote_memory/all_member_data"),
                *([asyncio.to_thread(save_to_blob, user_id, smart_note_id, subscriber_name, blob_prefix="case360_smartnote_memory/subscriber_name")] if subscriber_name else [])
            )

            _emit_background_status("Data saved. Finalizing response...", "PROCESSING")

            # Build billing header with account info (LOB removed per user request)
            billing_header = ""
            if billing_account_info:
                billing_header = f"**Billing Accounts:** {billing_account_info}"
            
            # Format billing details header with date range
            billing_dates_range = f"{fromDate} to {toDate}" if fromDate and toDate else "N/A"
            
            # Convert headings for proper toggle structure:
            # Eligibility Details (##) and Premium Details (##) will be toggleable via format helper
            # Off-Exchange (FS) Plans -> ## (non-toggleable)
            # On-Exchange (TapMem) Plans -> ## (non-toggleable)
            # Plan Details -> ## if 1 plan (not toggleable), ### if multiple plans (toggleable)
            # Eligibility and Plan Information -> ## (non-toggleable summary)
            # Billing Summary -> ### (toggleable)
            # Off-Exchange Premium, On-Exchange Premium -> ### (nested under Premium Details)
            eligibility_with_toggles = eligibility_result
            
            # Convert billing heading to ### (toggleable) - remove any existing dates first, then add clean date range
            billing_with_toggles = re.sub(r'## Billing Summary.*', f'### Billing Summary ({billing_dates_range})', billing_result)
            
            # Convert premium headings to ### (nested under Premium Details)
            premium_with_toggles = premium_result.replace("## Off-Exchange Premium History", "### Off-Exchange Premium History")
            premium_with_toggles = premium_with_toggles.replace("## On-Exchange Premium History", "### On-Exchange Premium History")  
            
            # Build structured output
            # ## headers = Main sections (MRN, Region Code, Eligibility Details, Billing Details, Premium Details)
            # Eligibility Details and Premium Details are ## but TOGGLEABLE (special cases)
            # ### headers = toggled subsections
            # #### headers = nested toggled (sub-subsections)
            # ##### headers = deeply nested toggles
            data_output = f"""## MRN: {rmrn}

## Region Code: {region_code}

## Eligibility Details

{eligibility_result}

## Billing Details

{billing_with_toggles}

## Premium Details

{premium_with_toggles}"""
            
            data_output = finalize_markdown(data_output)
            
            # Log the chat interaction
            membership_lob = load_from_blob(user_id, smart_note_id, blob_prefix="case360_smartnote_memory/membership_lob")
            log_session_init(
                mrn=rmrn,
                user_id=user_id,
                smart_note_id=smart_note_id,
                smart_note_create_dt=smart_note_create_dt,
                lookup_response=data_output,
                lob=membership_lob,
                region_code=region_code,
                user_name=resolved_user_name,
                subscriber_name=subscriber_name,
            )

            _emit_background_status(data_output, "COMPLETE")

            return RequirementResponse(response=data_output)


        # Determine query intent to route specific case type 
        _emit_background_status("Determining intent...", "PROCESSING")
        intent = await determine_intent_llm(normalized_query, user_id, teamName, sessionId, assistantName="Insight360")
        logging.info(f"Intent is: {intent}")
        _emit_background_status(f"Intent: {intent}. Gathering relevant data...", "PROCESSING")

        _mrn, _region = _resolve_mrn_region(user_id, smart_note_id)
        membership_lob = load_from_blob(user_id, smart_note_id, blob_prefix="case360_smartnote_memory/membership_lob")


        # Client for refund information
        if intent == "refund":
            await post_app_event(variant="Refund Query", nuid=user_id, teamName=teamName, assistantName=assistantName)
            _emit_background_status("Invoking refund tool...", "PROCESSING")
            
            async with stdio_client(refund_helpers_server_params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await load_mcp_tools(session)
                    refund_tool = next(t for t in tools if t.name == "refund_intent_tool")
                    premium_coro = asyncio.to_thread(load_from_blob, user_id, smart_note_id, "case360_smartnote_memory/premium_cache")
                    elig_coro    = asyncio.to_thread(load_from_blob, user_id, smart_note_id, "case360_smartnote_memory/eligibility_plan_cache")
                    credit_coro  = asyncio.to_thread(load_from_blob, user_id, smart_note_id, "case360_smartnote_memory/credit_balance_cache")

                    cached_premium, cached_eligibility, cached_credit = await asyncio.gather(
                        premium_coro, elig_coro, credit_coro
    )
                    _emit_background_status("Initiating refund workflow...", "PROCESSING")
                    logging.info("\nEntering refund intent tool!\n")
                    try:
                        result = await refund_tool.ainvoke({"nuid": user_id, "teamName": teamName, "sessionId": sessionId, 
                                                            "assistantName": assistantName, 
                                                            "query": user_query, "smart_note_id": smart_note_id, 
                                                            "background_id": background_id,
                                                            "premium_data": cached_premium, "credit_balance": cached_credit, 
                                                            "plan_info": cached_eligibility})
                    except Exception as e:
                        logging.exception(f"Refund tool invocation failed: {e}", exc_info=True)
                        _fail_msg = "Refund processing failed. Please try again later."
                        _emit_background_status(_fail_msg, "ERROR")
                        return RequirementResponse(response=_fail_msg)                                  

                    _emit_background_status("Compiling refund response...", "PROCESSING")                  
                    response = finalize_markdown(result)
                    log_chat_entry(
                        mrn=_mrn,
                        user_id=user_id,
                        smart_note_id=smart_note_id,
                        smart_note_create_dt=smart_note_create_dt,
                        prompt_type="refund",
                        prompt=user_query,
                        response=response,
                        lob=membership_lob,
                        region_code=_region,
                        user_name=resolved_user_name,
                        subscriber_name=subscriber_name,
                    )
                    _emit_background_status(response, "COMPLETE")
                    return RequirementResponse(response=response)
                
            
        elif intent == 'reinstatement':
            await post_app_event(variant="Reinstatement Query", nuid=user_id, teamName=teamName, assistantName=assistantName)
            _emit_background_status("Invoking reinstatement tool...", "PROCESSING")

            async with stdio_client(reinstatement_helpers_server_params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await load_mcp_tools(session)
                    reinstatement_tool = next(t for t in tools if t.name == "reinstatement_intent_tool")

                    # Load eligibility_json_cache and parse to match eligibility_plan_cache format
                    raw_eligibility = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/eligibility_json_cache")
                    if isinstance(raw_eligibility, list):
                        cached_eligibility_response = [json.loads(item) if isinstance(item, str) else item for item in raw_eligibility]
                    else:
                        try:
                            cached_eligibility_response = json.loads(raw_eligibility)
                        except Exception:
                            cached_eligibility_response = []
                    if isinstance(cached_eligibility_response, list) and all(isinstance(item, str) for item in cached_eligibility_response):
                        cached_eligibility_response = [json.loads(item) for item in cached_eligibility_response]
                    if isinstance(cached_eligibility_response, list) and len(cached_eligibility_response) > 0:
                        eligibility_data_json = json.dumps(cached_eligibility_response[0])
                    else:
                        eligibility_data_json = json.dumps({})
                    if not isinstance(eligibility_data_json, str):
                        eligibility_data_json = json.dumps(eligibility_data_json)

                    cached_billing_response = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/billing_cache")
                    cached_premium_data = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/premium_cache")
                    cached_credit_data = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/credit_balance_cache")

                    if isinstance(cached_billing_response, (dict, list)):
                        billing_data_json = json.dumps(cached_billing_response)
                    elif cached_billing_response is None:
                        billing_data_json = "{}"
                    else:
                        billing_data_json = str(cached_billing_response)

                    _emit_background_status("Initiating reinstatement workflow...", "PROCESSING")

                    try:
                        nuid_str = str(user_id) if not isinstance(user_id, str) else user_id
                        query_str = str(user_query) if not isinstance(user_query, str) else user_query
                        result = await reinstatement_tool.ainvoke({
                            "nuid": nuid_str,
                            "query": query_str,
                            "teamName": teamName,
                            "sessionId": sessionId,
                            "assistantName": assistantName,
                            "smart_note_id": smart_note_id,
                            "background_id": background_id,
                            "eligibility_data": eligibility_data_json,
                            "billing_data": billing_data_json
                        })
                    except Exception as e:
                        logging.exception(f"Reinstatement tool execution failed: {e}", exc_info=True)
                        _fail_msg = "Reinstatement processing failed. Please try again later."
                        _emit_background_status(_fail_msg, "ERROR")
                        return RequirementResponse(response=_fail_msg)
                    
                    historical_cases = f"For historical cases, please refer to the MCT/Chats system. To view the list of correspondence sent to the member, along with the dates the letters were sent, please refer to CARS."
                    _emit_background_status("Compiling reinstatement response...", "PROCESSING")

                    response = f"{result}\n\nAdditional Notes (If Applicable):\n{historical_cases}"

                    log_chat_entry(
                        mrn=_mrn,
                        user_id=user_id,
                        smart_note_id=smart_note_id,
                        smart_note_create_dt=smart_note_create_dt,
                        prompt_type="reinstatement",
                        prompt=user_query,
                        response=response,
                        lob=membership_lob,
                        region_code=_region,
                        user_name=resolved_user_name,
                        subscriber_name=subscriber_name,
                    )
                    _emit_background_status(response, "COMPLETE")
                    return RequirementResponse(response=response)
                
        
        elif intent == 'billing':
            await post_app_event(variant="Billing Query", nuid=user_id, teamName=teamName, assistantName=assistantName)
            _emit_background_status("Invoking billing tool...", "PROCESSING")
            async with stdio_client(billing_helpers_server_params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await load_mcp_tools(session)
                    billing_tool = next(t for t in tools if t.name == "billing_stm_intent_tool")

                    cached_eligibility_response = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/eligibility_plan_cache")
                    cached_credit_data = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/credit_balance_cache")
                    cached_premium_data = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/premium_cache")
                    cached_all_member_data = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/all_member_data")

                    _emit_background_status("Initiating billing statement workflow...", "PROCESSING")
                    
                    try:
                        result = await billing_tool.ainvoke({"nuid": user_id, 
                                                            "teamName": teamName, 
                                                            "sessionId": sessionId, 
                                                            "assistantName": assistantName,
                                                            "query": user_query,
                                                            "smart_note_id": smart_note_id,                                                         
                                                            "background_id": background_id,
                                                            "plan_info": cached_eligibility_response,
                                                            "credit_balance": cached_credit_data, 
                                                            "premium_data": cached_premium_data,
                                                            "all_data": cached_all_member_data})
                    except Exception as e:
                        logging.exception(f"Billing statement tool execution failed: {e}", exc_info=True)
                        _fail_msg = "Billing statement processing failed. Please try again later."
                        _emit_background_status(_fail_msg, "ERROR")
                        return RequirementResponse(response=_fail_msg)
                    
                    _emit_background_status("Compiling billing statement...", "PROCESSING")

                    historical_cases = f"For historical cases, please refer to the MCT/Chats system. To view the list of correspondence sent to the member, \
                                along with the dates the letters were sent, please refer to CARS."
                    billing_stm_prompt = f"""
                        You are generating a Markdown-formatted response for a system that expects raw Markdown in a JSON field.

                        **Instructions**:
                        - Return only raw Markdown text. Do NOT wrap it in quotes, JSON, or HTML.
                        - Do NOT escape characters or include backslashes (\\) or newline escapes.
                        - The final output MUST be valid GitHub-flavored Markdown.
                        - Ensure all markdown markers are balanced/closed: **bold**, *italic*, _italic_, inline code `code`, and fenced code blocks (``` ... ```).
                        - If you detect unclosed markdown markers, perform a MINIMAL repair pass by adding only the missing closing marker(s); do not rewrite sentence content.
                        - Do NOT include any HTML characters.
                        - For all bills, payments, adjustments, balances and credits, always include a dollar sign ($) with the amounts.
                        - Use a concise, professional advisory tone for an internal case worker. Do NOT produce member-facing language, letters, greetings, apologies, or empathetic reassurances.

                        CRITICAL — Preserve the Billing Statement Result below AS-IS:
                        - The Billing Statement Result is already formatted Markdown. Pass it through WITHOUT rewriting, summarizing, or restructuring.
                        - Do NOT convert `####` headings to bullet points.
                        - Preserve all existing markdown markers in the Billing Statement Result; only close unmatched markers when required for valid markdown.
                        - Preserve all pipe tables (| col | col |) exactly as provided.
                        - You may prepend the System Reported Credit Balance and append the Additional Notes, but do NOT alter the Billing Statement Result block.

                        ---
                        ### System Reported Credit Balance
                        
                        {cached_credit_data}

                        ### Billing Statement Result

                        {result}

                        ### Additional Notes (If Applicable)
                        {historical_cases}
                        """
                    messages = [
                            SystemMessage(content=billing_stm_prompt),
                            HumanMessage(content="Generate billing statement message.")
                        ]
                    try:
                        llm_response = await invoke_llm(
                                                messages,
                                                model="gpt-4o-aisvc",
                                                temperature=0.3,
                                                max_tokens=16000,
                                                nuid=user_id,
                                                teamName=teamName,
                                                assistantName=assistantName,
                                                event="insight360_billing",
                                                sessionId=sessionId
                                            )
                        llm_response = llm_response.strip()
                        log_chat_entry(
                            mrn=_mrn,
                            user_id=user_id,
                            smart_note_id=smart_note_id,
                            smart_note_create_dt=smart_note_create_dt,
                            prompt_type="billing",
                            prompt=user_query,
                            response=llm_response,
                            lob=membership_lob,
                            region_code=_region,
                            user_name=resolved_user_name,
                            subscriber_name=subscriber_name,
                        )
                        _emit_background_status(llm_response, "COMPLETE")
                        return RequirementResponse(response=llm_response)
                    except Exception as e:
                        logging.exception(f"LLM invocation for billing statement failed: {e}", exc_info=True)
                        response=f"Billing statement LLM processing failed. Please try again later."
                        log_chat_entry(
                            mrn=_mrn,
                            user_id=user_id,
                            smart_note_id=smart_note_id,
                            smart_note_create_dt=smart_note_create_dt,
                            prompt_type="billing",
                            prompt=user_query,
                            response=response,
                            lob=membership_lob,
                            region_code=_region,
                            user_name=resolved_user_name,
                            subscriber_name=subscriber_name,
                        )
                        _emit_background_status(response, "ERROR")
                        return RequirementResponse(response=response)
                    

        elif intent == 'termination':
            await post_app_event(variant="Termination Query", nuid=user_id, teamName=teamName, assistantName=assistantName)
            _emit_background_status("Invoking termination tool...", "PROCESSING")
            try:
                async with stdio_client(termination_server_params) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools = await load_mcp_tools(session)
                        termination_tool = next(t for t in tools if t.name == "termination_intent_tool")
                        all_plans = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/eligibility_json_cache")
                        cached_billing_response = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/billing_cache")
                        cached_credit_data = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/credit_balance_cache")
                        all_billing = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/billing_json_cache")

                        # Wrap the list inside the desired format
                        billing_data_ = {
                            "subscriber": {
                                "billingAccounts": all_billing
                            }
                        }

                        billing_data_ = json.dumps(billing_data_)

                        billing_data = {}

                        _emit_background_status("Initiating termination workflow...", "PROCESSING")

                        if billing_data_:
                            if isinstance(billing_data_, str) and billing_data_.strip():
                                try:
                                    billing_data = json.loads(billing_data_)
                                except json.JSONDecodeError:
                                    billing_data = {}
                            elif isinstance(billing_data_, dict):
                                billing_data = billing_data_

                            delinquent_date = []
                            delinquent = "Unknown"
                            delinquent_flag=False
                            for billing_account in billing_data.get("subscriber", {}).get("billingAccounts", []):
                                ft_summary = billing_account.get("accountFTSummary", {})
                                delinquent_flag = ft_summary.get("delinquent", False)
                                if delinquent_flag:
                                    delinquent = "Yes"
                                    delinquent_date.append(ft_summary.get("delinquentDate", ""))
                                else: 
                                    delinquent = "No"

                        _emit_background_status("Determining Line of Business...", "PROCESSING")

                        lob_prompt = f"""You task is to determine whether 'Membership Line of Business' is 'Individual On Exchange' or'Individual Off Exchange'.
                        
                        1. First, extract **Membership Line of Business** from Billing Details. 
                        2. If **Membership Line of Business = Individual On Exchange**, return that the string 'on_exchange'
                        3. If **Membership Line of Business = Individual Off Exchange**, return that the string 'off_exchange' 
                        
                        ONLY return a string, do not include any extra characters, words, whitespaces, or additional commentary.


                        Billing Details:
                        {cached_billing_response}"""

                        messages = [
                                SystemMessage(content=lob_prompt),
                                HumanMessage(content="Generate LOB message.")
                            ]
                        

                        lob = await invoke_llm(
                                    messages,
                                    model="gpt-4o-aisvc",
                                    temperature=0.3,
                                    max_tokens=16000,
                                    nuid=user_id,
                                    teamName=teamName,
                                    assistantName=assistantName,
                                    event="case360_termination_lob",
                                    sessionId=sessionId
                                )
                        lob = lob.strip()

                        _emit_background_status("Processing termination with LLM...", "PROCESSING")

                        result = await termination_tool.ainvoke({"nuid": user_id, 
                                                                "query": user_query, 
                                                                "teamName": teamName,
                                                                "sessionId": sessionId,
                                                                "assistantName": assistantName,
                                                                "smart_note_id": smart_note_id,
                                                                "background_id": background_id,
                                                                "plan_info": all_plans,
                                                                "lob": lob,
                                                                "delinquent": delinquent,
                                                                "delinquent_date": delinquent_date,
                                                                "billing_info": cached_billing_response,
                                                                "credit_balance": cached_credit_data
                                                                })
                        logging.info("Termination message received by router")

                        _emit_background_status("Packaging termination result...", "PROCESSING")
                        
                        term_prompt = f"""
                            You are generating a Markdown-formatted response for a system that expects raw Markdown in a JSON field.

                            If the Termination Result contains a JSON, convert it into raw Markdown format before returning.

                            **Instructions**:
                            - Return only raw Markdown text. 
                            - Do NOT wrap the Markdown in quotes, JSON, or HTML.
                            - Do NOT escape any characters.
                            - Do NOT include backslashes (\\) or newline escapes.
                            - Do NOT return JSON or any metadata.
                            - The result must be in valid Markdown format.
                            - Do NOT include any HTML characters.
                            - Make sure to close all Markdown elements properly (e.g., bold, italics).
                            - For credit balance, always include a dollar sign ($) with the amount.
                            - Always respond as if advising a case worker—never write member-facing letters or notes; provide next-step recommendations only along with supporting data points where necessary.
                            - Adjust the tone so the final output clearly and naturally addresses the user's intent, without explicitly restating their question: {user_query}

                            ### Termination Result

                            {result}
                        
                            """
                        messages = [
                                SystemMessage(content=term_prompt),
                                HumanMessage(content="Generate termination message.")
                            ]
                        
                        logging.info("LLM processing final Termination message")
                        llm_response = await invoke_llm(
                                                messages,
                                                model="gpt-4o-aisvc",
                                                temperature=0.3,
                                                max_tokens=16000,
                                                nuid=user_id,
                                                teamName=teamName,
                                                assistantName=assistantName,
                                                event="case360_termination",
                                                sessionId=sessionId
                                            )
                        llm_response = finalize_markdown(llm_response.strip())
                        log_chat_entry(
                            mrn=_mrn,
                            user_id=user_id,
                            smart_note_id=smart_note_id,
                            smart_note_create_dt=smart_note_create_dt,
                            prompt_type="termination",
                            prompt=user_query,
                            response=llm_response,
                            lob=membership_lob,
                            region_code=_region,
                            user_name=resolved_user_name,
                            subscriber_name=subscriber_name,
                        )
                        _emit_background_status(llm_response, "COMPLETE")
                        return RequirementResponse(response=llm_response)
            except Exception as e:
                logging.exception("Error while initiating LLM for 'termination' intent: %s", e)
                response = f"Termination processing failed. Please try again later."
                log_chat_entry(
                    mrn=_mrn,
                    user_id=user_id,
                    smart_note_id=smart_note_id, 
                    smart_note_create_dt=smart_note_create_dt,
                    prompt_type="termination",
                    prompt=user_query,
                    response=response,
                    lob=membership_lob,
                    region_code=_region,
                    user_name=resolved_user_name,
                    subscriber_name=subscriber_name,
                )
                _emit_background_status(response, "ERROR")
                return RequirementResponse(response=response)
        
        elif intent == "other":
            await post_app_event(variant="General Query", nuid=user_id, teamName=teamName, assistantName=assistantName)
            _emit_background_status("Processing general query...", "PROCESSING")
            try:
                cached_response = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/all_member_data")

                _emit_background_status("Processing query with LLM...", "PROCESSING")
                # For all other queries
                generic_prompt = f"""You are a helpful, professional assistant for internal case workers.

                Use the Member Data below when the question is about:
                - eligibility/coverage
                - billing
                - premium
                - adjustments/refunds
                - credit balance
                - line of business (on-exchange vs off-exchange)
                - delinquency status/dates

                If the question is outside those areas, say you don't have enough information and ask the user to submit a query about plan, billing, refunds, reinstatements, or termination and explain that you are designed for this purpose. Do not answer out-of-scope questions.

                Write a concise, professional response (no greetings, no apologies).

                ---
                Member Data:
                {cached_response}
                """
                messages = [
                                SystemMessage(content=generic_prompt),
                                HumanMessage(content=user_query)
                            ]

                llm_response = await invoke_llm(
                                        messages,
                                        model="gpt-4o-aisvc",
                                        temperature=0.5,
                                        max_tokens=16000,
                                        nuid=user_id,
                                        teamName=teamName,
                                        assistantName=assistantName,
                                        event="case360_general",
                                        sessionId=sessionId
                                    )
                llm_response = finalize_markdown(llm_response.strip())
                log_chat_entry(
                    mrn=_mrn,
                    user_id=user_id,
                    smart_note_id=smart_note_id,
                    smart_note_create_dt=smart_note_create_dt,
                    prompt_type="general",
                    prompt=user_query,
                    response=llm_response,
                    lob=membership_lob,
                    region_code=_region,
                    user_name=resolved_user_name,
                    subscriber_name=subscriber_name,
                )
                _emit_background_status(llm_response, "COMPLETE")
                return RequirementResponse(response=llm_response) 
            
            except Exception as e:
                logging.exception("Error while initiating LLM for 'other' intent: %s", e)
                response = f"Processing failed. Please try sending your query again."
                log_chat_entry(
                    mrn=_mrn,
                    user_id=user_id,
                    smart_note_id=smart_note_id, 
                    smart_note_create_dt=smart_note_create_dt,   
                    prompt_type="general",
                    prompt=user_query,
                    response=response,
                    lob=membership_lob,
                    region_code=_region,
                    user_name=resolved_user_name,
                    subscriber_name=subscriber_name,
                )
                _emit_background_status(response, "ERROR")
                return RequirementResponse(response=response)
        else:  
            response = f"Sorry, I could not understand your question, or a system error occurred. Please contact application admin for assistance."
            log_chat_entry(
                mrn=_mrn,
                user_id=user_id,
                smart_note_id=smart_note_id,   
                smart_note_create_dt=smart_note_create_dt,   
                prompt_type="general",
                prompt=user_query,
                response=response,
                lob=membership_lob,
                region_code=_region,
                user_name=resolved_user_name,
                subscriber_name=subscriber_name,
            )
            _emit_background_status(response, "ERROR")
            return RequirementResponse(response=response)
    except Exception as e:
        membership_lob = load_from_blob(user_id, smart_note_id, blob_prefix="case360_smartnote_memory/membership_lob")
        await post_app_event(variant="Error", nuid=user_id, teamName=teamName, assistantName=assistantName)
        logging.exception("Unhandled error in /route handler: %s", e)
        response = f"System failure! Please contact application admin for assistance. Please indicate the following error to your support team: {str(e)}"
        log_chat_entry(
            mrn='error',
            user_id=user_id,
            smart_note_id=smart_note_id,
            smart_note_create_dt=smart_note_create_dt,
            prompt_type="error",
            prompt=user_query,
            response=response,
            lob='error',
            region_code='error',
            user_name=resolved_user_name,
            subscriber_name=subscriber_name,
        )
        _emit_background_status(response, "ERROR")
        return RequirementResponse(response=response)
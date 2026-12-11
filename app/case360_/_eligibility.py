import json
import os
import sys
import traceback
from datetime import datetime

from mcp import ClientSession, StdioServerParameters
from mcp.server.fastmcp import FastMCP
from mcp.client.stdio import stdio_client

from datetime import date as date_type

# Ensure project root is on sys.path so both app.* and direct imports work
# whether this file is run as a subprocess or imported as a module.
_base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _base_dir not in sys.path:
    sys.path.insert(0, _base_dir)

from app.case360_._mcp_tools import load_mcp_tools
from app.config import Config

sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr
)

global_config = Config()


mcp = FastMCP("eligibility")


# Update server parameters with environment variables
def create_server_params(script_path):
    # Set up environment for child processes
    env = os.environ.copy()
    # Add project root to PYTHONPATH to ensure imports work in subprocess
    env["PYTHONPATH"] = base_dir
    python_cmd = env.get("PYTHON_EXECUTABLE") or sys.executable or "python3"
    
    # Pass all environment variables to subprocess
    return StdioServerParameters(
        command=python_cmd,
        args=[script_path],
        env=env 
    )

# Verify script paths exist before creating server parameters
base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
server_path = os.path.join(base_dir,"app/case360_/workflow_server.py")
server_params = create_server_params(server_path)

@mcp.tool()
async def eligibility_workflow_tool(nuid: str, query: str, mrn: str, region_code: str) -> str:
    """
    MCP tool wrapping Eligibility workflow.

    Args:
        nuid (str): user id
        query (str): user question text
        mrn (str): regional mrn
        region_code (str): region code

    Returns:
        str: final eligibility info message (as JSON string)
    """
    
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await load_mcp_tools(session)
            eligibility_tool = next((t for t in tools if t.name == "eligibility_data"), None)
            if eligibility_tool is None:                
                raise RuntimeError("Eligibility tool not found")

            try:
                result = await eligibility_tool.ainvoke({"rmrn": mrn})                
            except Exception as e:
                logging.error(f"EXCEPTION during eligibility_tool.ainvoke: {e}")
                logging.error(traceback.format_exc())
                raise

    if not result:
        logging.info("result is empty/falsy — returning []")
        return json.dumps([])

    if isinstance(result, dict):
        result = [json.dumps(result)]
    elif isinstance(result, list) and all(isinstance(i, str) for i in result):
        pass  # already list of JSON strings
    elif isinstance(result, list):
        result = [json.dumps(i) for i in result]
    elif isinstance(result, str):
        try:
            parsed = json.loads(result)
            if isinstance(parsed, list):
                result = [json.dumps(item) for item in parsed]
            else:
                result = [json.dumps(parsed)]
        except json.JSONDecodeError:
            objects = []
            decoder = json.JSONDecoder()
            idx = 0
            s = result.strip()
            while idx < len(s):
                while idx < len(s) and s[idx] in ' \t\n\r':
                    idx += 1
                if idx >= len(s):
                    break
                try:
                    obj, end_idx = decoder.raw_decode(s, idx)
                    objects.append(json.dumps(obj))
                    idx += (end_idx - idx)
                except json.JSONDecodeError as e:
                    logging.error(f"Error splitting concatenated JSON at idx={idx}: {e}")
                    break
            if objects:
                logging.info(f"Split concatenated JSON into {len(objects)} objects")
                result = objects
            else:
                logging.error(f"result string is not valid JSON — value={result[:300]}")
                raise ValueError("String result is not valid JSON")
    else:
        result = [json.dumps(result)]

    
    return json.dumps(result)


# The code below is to retrieve off-exchange eligibility data via the Member Inquiry SOAP API, which is a separate tool from the main eligibility workflow. 
# This is needed to support off-exchange cases where the main workflow may not return results.
@mcp.tool()
async def offexchange_eligibility_tool(region_code: str, person_id: str, id_partition: str, date_of_service: str) -> str:
    """
    MCP tool to retrieve off-exchange eligibility data via Member Inquiry SOAP API.

    Args:
        region_code (str): Region code (e.g., "NCR", "SCR")
        person_id (str): Member person ID (MRN with leading zeros stripped)
        id_partition (str): ID partition ('11' for NCR, '00' for SCR)
        date_of_service (str): Date of service in YYYY-MM-DD format

    Returns:
        str: JSON string with extracted off-exchange eligibility fields
    """
    # Map region code for off-exchange: NCR → NCA, SCR → SCA
    region_map = {"NCR": "NCA", "SCR": "SCA"}
    mapped_region = region_map.get(region_code, region_code)

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await load_mcp_tools(session)
            inquiry_tool = next((t for t in tools if t.name == "member_inquiry_data"), None)
            if inquiry_tool is None:
                raise RuntimeError("member_inquiry_data tool not found")

            result = await inquiry_tool.ainvoke({
                "region_code": mapped_region,
                "person_id": person_id,
                "id_partition": id_partition,
                "date_of_service": date_of_service,
            })

    if not result:
        return json.dumps([])

    try:
        inquiry_data = json.loads(result) if isinstance(result, str) else result
    except json.JSONDecodeError:
        logging.error(f"\n[OFFEX] Failed to parse member_inquiry_data response")
        return json.dumps([])

    if not isinstance(inquiry_data, dict):
        logging.warning(f"\n[OFFEX] Unexpected response type: {type(inquiry_data)}")
        return json.dumps([])

    plans = _parse_member_inquiry_response(inquiry_data)
    logging.info(f"\n[OFFEX] Extracted {len(plans)} plans from Member Inquiry response")
    return json.dumps(plans)


@mcp.tool()
async def offexchange_eligibility_sql_tool(fs_mrn: str, partition_id: str) -> str:
    """
    MCP tool to retrieve off-exchange eligibility data via SQL query (membership_plan_data).
    Used as a fallback or primary source for CA off-exchange (NCR/SCR) members.

    Args:
        fs_mrn (str): Member MRN excluding leading region prefix digits (e.g., '1234567')
        partition_id (str): Partition ID for the member ('00' for SCA/SCR, '11' for NCA/NCR)

    Returns:
        str: JSON string with membership plan rows from DataHub
    """
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await load_mcp_tools(session)
            plan_tool = next((t for t in tools if t.name == "membership_plan_data"), None)
            if plan_tool is None:
                raise RuntimeError("membership_plan_data tool not found")

            result = await plan_tool.ainvoke({"fs_mrn": fs_mrn, "partition_id": partition_id})

    if not result:
        logging.info("[OFFEX_SQL] membership_plan_data returned empty result")
        return json.dumps([])

    # Normalize result to a list of dicts
    if isinstance(result, list):
        rows = result
    elif isinstance(result, str):
        try:
            parsed = json.loads(result)
            rows = parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            logging.error(f"[OFFEX_SQL] Failed to parse membership_plan_data response as JSON")
            return json.dumps([])
    elif isinstance(result, dict):
        rows = [result]
    else:
        logging.warning(f"[OFFEX_SQL] Unexpected result type: {type(result)}")
        return json.dumps([])

    logging.info(f"[OFFEX_SQL] membership_plan_data returned {len(rows)} rows")
    return json.dumps(rows)


def _parse_member_inquiry_response(inquiry_data: dict) -> list:
    """Parse the full SOAP response dict and extract plan records."""
    plans = []
    try:
        envelope = _deep_find(inquiry_data, "Envelope") or inquiry_data
        body = _deep_find(envelope, "Body") or envelope

        # Find memberInfoResponse
        member_response = _deep_find(body, "memberInfoResponse")
        if not member_response:
            logging.warning("[OFFEX] No memberInfoResponse found in body")
            return plans

        # Extract member identifying info
        member_info = _deep_find(member_response, "memberInfo") or {}
        person_info = _deep_find(member_info, "personInfo") or {}
        identifying_info = _deep_find(person_info, "identifyingInfo") or {}
        subscriber_first = _text(identifying_info, "firstName")
        subscriber_last = _text(identifying_info, "lastName")
        subscriber_middle = _text(identifying_info, "middleName")
        subscriber_name = f"{subscriber_last}, {subscriber_first}"
        if subscriber_middle:
            subscriber_name += f" {subscriber_middle}"

        # Extract membershipCoverageList — can be a single dict or a list
        coverage_list = _deep_find(member_response, "membershipCoverageList")
        if not coverage_list:
            logging.warning("[OFFEX] No membershipCoverageList found")
            return plans

        if isinstance(coverage_list, dict):
            coverage_list = [coverage_list]

        logging.info(f"[OFFEX] Found {len(coverage_list)} coverage blocks")

        for coverage_block in coverage_list:
            # === Membership (sibling of coverageOptions) ===
            membership = _deep_find(coverage_block, "membership") or {}
            membership_id = _deep_find(membership, "membershipId") or {}

            # Group
            group_id_block = _deep_find(membership_id, "groupId") or {}
            group_name = _text(group_id_block, "name")
            group_id = _text(group_id_block, "id")

            # Subgroup
            subgroup_id_block = _deep_find(membership_id, "subGroupId") or {}
            subgroup_id = _text(subgroup_id_block, "id")
            subgroup_name = _text(subgroup_id_block, "name")

            # Membership status/dates
            membership_begin = _text(membership, "beginDate")
            membership_end = _text(membership, "endDate")
            membership_status = _text(membership, "statusCode")
            membership_status_reason = _text(membership, "statusReason")
            relationship = _text(membership, "relationship")

            # Subscriber name from membership primaryAttributeInfo
            primary_attr = _deep_find(membership, "primaryAttributeInfo") or {}
            combined_name = _text(primary_attr, "combinedName")
            if combined_name:
                subscriber_name = combined_name

            # === Extract Members (Subscriber + Dependents) from membershipId ===
            members_list = []
            # Subscriber info from familyId > subscriberId
            family_id = _deep_find(membership_id, "familyId") or {}
            subscriber_id_block = _deep_find(family_id, "subscriberId") or {}
            sub_id_inner = _deep_find(subscriber_id_block, "id")
            if isinstance(sub_id_inner, dict):
                sub_mrn = _text(sub_id_inner, "id")
                sub_partition = _text(sub_id_inner, "idPartition")
                sub_org = _text(_deep_find(sub_id_inner, "assigningOrganization") or {}, "code")
                sub_full_mrn = f"{sub_org}{sub_partition}{sub_mrn}" if sub_mrn else ""
            else:
                sub_mrn = str(sub_id_inner) if sub_id_inner else ""
                sub_full_mrn = sub_mrn

            members_list.append(f"Self:{sub_full_mrn}:{subscriber_name}")

            # Person ID (the person being looked up — could be subscriber or dependent)
            person_id_block = _deep_find(membership_id, "personId") or {}
            person_mrn = _text(person_id_block, "id")
            person_partition = _text(person_id_block, "idPartition")
            person_org = _text(_deep_find(person_id_block, "assigningOrganization") or {}, "code")

            # If person is different from subscriber, add as dependent
            if person_mrn and person_mrn != sub_mrn:
                person_full_mrn = f"{person_mrn}" if person_mrn else ""
                members_list.append(f"{relationship}:{person_full_mrn}:")

            members_str = " | ".join(members_list)

            # === Coverage Options (sibling of membership) ===
            # coverageOptions can be at same level as membership inside membershipCoverageList
            coverage_options = _deep_find(coverage_block, "coverageOptions")
            if not coverage_options:
                coverage_options = [{}]
            elif isinstance(coverage_options, dict):
                coverage_options = [coverage_options]

            logging.info(f"[OFFEX] Processing {len(coverage_options)} coverage options")

            for cov_opt in coverage_options:
                primary_attrs = _deep_find(cov_opt, "primaryAttributes") or {}

                cov_id_block = _deep_find(primary_attrs, "id") or {}
                cov_name = _text(cov_id_block, "name")
                plan_group_id = _text(cov_id_block, "id")
                cov_begin = _text(primary_attrs, "beginDate") or membership_begin
                cov_end = _text(primary_attrs, "endDate") or membership_end
                cov_status = _text(primary_attrs, "statusCode") or membership_status

                # Term reason: only if not active
                term_reason = ""
                if cov_status and cov_status.lower() not in ("active", "pending active"):
                    term_reason = membership_status_reason or ""

                # Determine PLAN_STATUS
                today = date_type.today()
                cov_start_date = None
                cov_end_date = None
                try:
                    if cov_begin:
                        cov_start_date = datetime.strptime(cov_begin[:10], "%Y-%m-%d").date()
                    if cov_end:
                        cov_end_date = datetime.strptime(cov_end[:10], "%Y-%m-%d").date()
                except (ValueError, TypeError):
                    pass

                if cov_start_date and cov_start_date > today:
                    plan_status = "Pending Active"
                elif cov_start_date and cov_start_date <= today:
                    if cov_end_date and cov_end_date < today and str(cov_end_date) != "4000-12-31":
                        plan_status = "Inactive"
                    else:
                        plan_status = "Active"
                else:
                    plan_status = "Unknown"

                # Determine APPLICABLE_ACTION
                applicable_action = None
                if cov_start_date and cov_end_date and cov_start_date == cov_end_date:
                    applicable_action = "Reinstatement"
                elif plan_status == "Pending Active":
                    applicable_action = "Termination"
                elif plan_status == "Inactive":
                    applicable_action = "Reinstatement"
                elif plan_status == "Active":
                    applicable_action = "Termination"

                plan = {
                    "PERSON_REL_TO_SUBSCRIBER_CODE": relationship or "",
                    "COVERAGE_ID": "",
                    "PLAN_GROUP_ID": plan_group_id or "",
                    "EXCHANGE_POLICY_ID": "",
                    "PLAN_GROUP_NAME": f"{group_name}-{subgroup_id}-{subgroup_name}" if group_name and subgroup_id and subgroup_name else (cov_name or group_name or ""),
                    "COVERAGE_START_DATE": cov_begin or "",
                    "COVERAGE_END_DATE": cov_end or "",
                    "COVERAGE_ENROLL_REASON_CODE": "",
                    "COVERAGE_EFFECTIVE_DATE_CHANGE_REASON_CODE": "",
                    "TPC_EFFECTIVE_DATE_CHANGE_REASON_CODE": "",
                    "COVERAGE_TERM_REASON_CODE": term_reason,
                    "DIVISION_ID": "",
                    "ELIGIBILITY_SUBGROUP_ID": subgroup_id or "",
                    "FINAL_COVERAGE_END_DATE": cov_end or "",
                    "MEMBERS": members_str,
                    "PLAN_STATUS": plan_status,
                    "APPLICABLE_ACTION": applicable_action or ""
                }

                # Remove empty values
                plan = {k: v for k, v in plan.items() if v}
                plans.append(plan)


    except Exception as e:
        logging.error(f"[OFFEX] Error parsing member inquiry response: {e}", exc_info=True)

    return plans


def _deep_find(data, target_key: str):
    """Recursively search nested dict/list for a key (ignoring XML namespace prefixes)."""
    if isinstance(data, list):
        for item in data:
            result = _deep_find(item, target_key)
            if result is not None:
                return result
        return None
    if not isinstance(data, dict):
        return None

    target_lower = target_key.lower()
    for key, value in data.items():
        suffix = key.split(":")[-1].lower() if ":" in key else key.lower()
        if suffix == target_lower:
            return value

    for key, value in data.items():
        if isinstance(value, (dict, list)):
            result = _deep_find(value, target_key)
            if result is not None:
                return result
    return None


def _text(d: dict, key: str) -> str:
    """Safely extract text from a dict, handling nested dicts and namespaced keys."""
    if not isinstance(d, dict):
        return ""
    # Try plain key and namespaced variants
    for k, v in d.items():
        suffix = k.split(":")[-1] if ":" in k else k
        if suffix.lower() == key.lower():
            if isinstance(v, dict):
                return v.get("#text", v.get("value", v.get("id", v.get("code", str(v)))))
            return str(v).strip() if v else ""
    return ""


if __name__ == "__main__":
    logging.info("Starting MCP Server for Eligibility...")
    mcp.run(transport="stdio")

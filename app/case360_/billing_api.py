import json, os
import re
from mcp import StdioServerParameters
from datetime import date
from app.case360_._blob_helpers import load_from_blob
from app.case360_.refund_api import get_refund_result, determine_overpaid_plan
from app.case360_.running_balance import (
    check_credit_balance_accuracy_by_coverage_sql,
    parse_credit_balance_output,
    analyze_credit_balance_accuracy,
)
from app.case360_._llm import invoke_llm, HumanMessage, SystemMessage, AIMessage
from app.case360_.chatlogger import log_background_job_status

from mcp.server.fastmcp import FastMCP


import sys
import os
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging

# Configure file-based logging for billing logs
log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "app", "log")
os.makedirs(log_dir, exist_ok=True)
log_file = os.path.join(log_dir, "mcp_billing_server.log")

formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def _configure_billing_logger_once() -> None:
    """Avoid duplicate handlers when module imports occur multiple times."""
    file_handler_exists = any(
        isinstance(h, logging.FileHandler)
        and getattr(h, "baseFilename", None) == os.path.abspath(log_file)
        for h in logger.handlers
    )
    if not file_handler_exists:
        file_handler = logging.FileHandler(log_file, mode='a', encoding='utf-8')
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    stream_handler_exists = any(
        isinstance(h, logging.StreamHandler)
        and not isinstance(h, logging.FileHandler)
        and getattr(h, "stream", None) is sys.stderr
        for h in logger.handlers
    )
    if not stream_handler_exists:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setLevel(logging.INFO)
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)


_configure_billing_logger_once()

mcp = FastMCP("billingSTM_helpers")

from app.config import Config
global_config = Config()



# Update server parameters with environment variables
def create_server_params(script_path):
    env = os.environ.copy()
    env["PYTHONPATH"] = base_dir
    python_cmd = env.get("PYTHON_EXECUTABLE") or sys.executable or "python3"
    
    return StdioServerParameters(
        command=python_cmd,
        args=[script_path],
        env=env 
    )

# Verify script paths exist before creating server parameters
base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
server_path = os.path.join(base_dir,"app/case360_/workflow_server.py")
server_params = create_server_params(server_path)



async def check_refund_date(refund_data, nuid, teamName, sessionId, assistantName):

    refund_date_prompt = f"""
    Extract and return the **Refund Request Date** and **Refund Approval/Processed Date** from the data below.

    Respond in the following exact format:
    "Refund Request Date": "{{dateRequested}}"
    "Refund Approval Date": "{{dateApproved}}"

    Do not include any extra text, comments, or unnecessary whitespace.

    ---

    Refund Data:
    {refund_data}
    """
    messages = [
                SystemMessage(content=refund_date_prompt),
                HumanMessage(content='Get refund dates.')
            ]
    response = await invoke_llm(
        messages,
        model="gpt-4o-aisvc",
        temperature=0.3,
        max_tokens=16000,
        nuid=nuid,
        teamName=teamName,
        assistantName=assistantName,
        event="case360_billingstm_refund_date",
        sessionId=sessionId
    )

    sys.stdout.flush()
    sys.stderr.flush()
    return response.strip()

async def number_policies(plan_info, nuid, teamName, sessionId, assistantName):

    number_policies_prompt = f"""
    You are a data extractor.

    From the plan information below, extract and return only the total number of unique policies or plan coverages the member has.

    Only respond with a single integer (e.g., 2). Do not include any extra text, explanation, formatting, or characters.

    ---

    {plan_info}
    """

    messages = [
                SystemMessage(content=number_policies_prompt),
                HumanMessage(content='Get policies information.')
            ]
    response = await invoke_llm(
        messages,
        model="gpt-4o-aisvc",
        temperature=0.3,
        max_tokens=16000,
        nuid=nuid,
        teamName=teamName,
        assistantName=assistantName,
        event="case360_billingstm_policies",
        sessionId=sessionId
    )
    sys.stdout.flush()
    sys.stderr.flush()
    return response.strip()



@mcp.tool()
async def billing_stm_intent_tool(nuid: str, 
                                teamName: str, 
                                sessionId: str, 
                                assistantName: str, 
                                query: str, 
                                smart_note_id: str, 
                                plan_info, 
                                credit_balance, 
                                premium_data, 
                                all_data,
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
            logging.info("[BILLING][BACKGROUND_STATUS][EMIT_SUCCESS] background_id=%s status=%s", background_id, status)
        else:
            logging.warning("[BILLING][BACKGROUND_STATUS][EMIT_FAILED] background_id=%s status=%s", background_id, status)

    def _complete_and_return(raw_response: str, completion_message: str) -> str:
        _emit_workflow_status(completion_message, "PROCESSING")
        sys.stdout.flush()
        sys.stderr.flush()
        return (raw_response or "").strip()

    _emit_workflow_status("Calculating running balance and validating credit...", "PROCESSING")

    # === DETECT QUERY INTENT ===
    query_lower = query.lower()
    is_credit_query = any(keyword in query_lower for keyword in [
        "credit", "refund", "overpaid", "owed back", "getting back", 
        "reimburs", "money back", "credit balance"
    ])
    is_billing_query = any(keyword in query_lower for keyword in [
        "bill", "owe", "balance due", "invoice", "charge", "amount due", 
        "billed", "billing", "payment", "outstanding"
    ])
                
    cached_mrn_region = load_from_blob(user_id=nuid,smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/member_mrn_region")
    region_code = cached_mrn_region['region_code']
    rmrn = cached_mrn_region['rmrn']

    billing_data_ = load_from_blob(user_id=nuid,smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/billing_json_cache")
    billing_data_summary = load_from_blob(user_id=nuid,smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/billing_cache")

    # Wrap the list inside the desired format
    # Normalize billing cache into dict: {"subscriber":{"billingAccounts": [...]}}
    raw_billing_cache = billing_data_
    
    try:
        if isinstance(raw_billing_cache, str):
            parsed_accounts = json.loads(raw_billing_cache) if raw_billing_cache.strip() else []
        else:
            parsed_accounts = raw_billing_cache or []
    except Exception:
        logging.exception("Failed to parse billing_json_cache")
        parsed_accounts = []

    billing_data = {"subscriber": {"billingAccounts": parsed_accounts}}
    
    credit = f"""From the given information, extract and sum the credit balances for all accounts. Return total credit balance amount as float. 

    Do not output any extra characters, words or comments.
    
    {all_data}"""
    # Standard instructions appended to all prompts within billing_stm_intent_tool
    STANDARD_INSTRUCTIONS = "\n\nDo NOT generate a letter. Do NOT write in the first or second person (avoid 'I', 'we', 'Your'). Do NOT include phrases like 'As an AI model'."

    messages = [
                SystemMessage(content=credit),
                HumanMessage(content='Get credit information.')
            ]
    resp_text = await invoke_llm(
        messages,
        model="gpt-4o-aisvc",
        temperature=0.3,
        max_tokens=16000,
        nuid=nuid,
        teamName=teamName,
        assistantName=assistantName,
        event="case360_billingstm_credit_extraction",
        sessionId=sessionId
    )
    resp_text = resp_text.strip()

    # Robustly parse a numeric value from LLM response (allow commas, negatives, decimals)
    credit_amount = 0.0
    try:
        m = re.search(r'-?\d+[\d,]*\.?\d*', resp_text)
        if m:
            num = m.group(0).replace(',', '')
            credit_amount = float(num)
        else:
            try:
                credit_amount = float(json.loads(resp_text))
            except Exception:
                logging.warning("Could not parse credit amount from LLM response")
                credit_amount = 0.0
    except Exception:
        logging.exception("Error parsing credit amount")
        credit_amount = 0.0
    
    parsed_credit_balances = parse_credit_balance_output(credit_balance)  # dict[str, float]

    # Load subgroup → coverage date map for premium allocation fallback
    subgroup_coverage_map = load_from_blob(user_id=nuid, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/subgroup_coverage_map") or {}

    accuracy_text = await check_credit_balance_accuracy_by_coverage_sql(
        user_id=nuid,
        smart_note_id=smart_note_id,
        billing_data=billing_data,
        reported_credit_balances=parsed_credit_balances,
        premium_data=premium_data,
        subgroup_coverage_map=subgroup_coverage_map
    )
    _emit_workflow_status("Running balance computed. Building recommendation...", "PROCESSING")
    accuracy = analyze_credit_balance_accuracy(accuracy_text, context="billing")
    
    # === GET FINAL RUNNING BALANCE FOR CONTEXT ===
    final_running_balance = accuracy.get("final_running_balance", 0.0)

    # === BUILD PER-ACCOUNT ACCURACY SUMMARY FOR PROMPTS ===
    per_account = accuracy.get("per_account", {})
    per_account_lines = []
    for acct_id, acct_data in per_account.items():
        acct_rb = acct_data.get("running_balance", 0.0)
        acct_sys = acct_data.get("system_reported_balance", 0.0)
        acct_diff = acct_data.get("difference", 0.0)
        acct_status = "Accurate" if acct_data.get("accurate") else "Inaccurate"
        acct_credit = "Yes" if acct_data.get("credit_exists") else "No"
        acct_summary = acct_data.get("summary", "")
        per_account_lines.append(
            f"  • Account {acct_id}: Running Balance=${acct_rb:.2f}, "
            f"System Balance=${acct_sys:.2f}, Diff=${acct_diff:.2f}, "
            f"Status={acct_status}, Credit Exists={acct_credit} | {acct_summary}"
        )
    per_account_summary = "\n".join(per_account_lines) if per_account_lines else "  (No per-account data available)"

    FORMATTING_INSTRUCTIONS = """
    - Produce clean GitHub-flavored Markdown. Do NOT include internal instructions or prompt text in the output.
    - Use **bold** markers correctly: every opening ** must have a matching closing **.
    - Use `####` headings for section titles — do NOT convert headings into bullet points.
    - Preserve any provided markdown tables exactly as-is (pipe tables with header rows).
    - Keep the tone professional, concise, and focused on actionable insights for the case manager.
    - DO NOT repeat information. DO NOT write in first/second person.
    - In narrative text, use plain, human-readable labels instead of raw data field names (e.g., 'Billed Amount' instead of `invoiceCurrDue`, 'Account ID' instead of `ormbAccountId`). HOWEVER, these field names carry specific business and regulatory meaning — preserve the exact semantic meaning when translating. **CRITICAL**: DO NOT label balance fields with the word "adjusted" or similar terms that could cause confusion with actual Adjustment transactions or columns.
    - Do NOT display empty headers or filler information if certain data points are missing. Only include sections for which there is meaningful information to convey.
    """

    RUNNING_BALANCE_INSTRUCTIONS = """
    RUNNING BALANCE SECTION — CRITICAL:
    The Running Balance Summary below is pre-formatted Markdown. Include it VERBATIM at the end of the response.
    - Copy-paste the entire block starting from "## Running Balance Summary" through the "#### Final Balance Check" section.
    - Do NOT rewrite, summarize, compress, restructure, rename headings, or convert any part of it.
    - Do NOT convert #### headings to bullet points.
    - Do NOT strip or re-arrange bold markers (**).
    - Preserve all pipe tables (| Month | Premium | ...) exactly as provided.
    - The only thing you may add is a brief one-line note that premium amounts per account may be split when multiple accounts share the same coverage month.
    """

    if not accuracy["verified"]:
        unverified_credit_prompt = f"""
    The credit balance could not be verified. Generate a concise message advising the user to proceed with a manual review to resolve the case.
    Do not generate a letter - just output recommendation for next steps in a concise manner. 
    Briefly mention why the credit balance could not be verified based on the following 'Credit Balance Analysis'.
    {FORMATTING_INSTRUCTIONS}
    Make sure to tailor the tone to directly answer the user query: {query}

    ---

    #### Credit Balance Analysis:
    {accuracy_text}

    #### Per-Account Accuracy Breakdown:
    {per_account_summary}
    """
        unverified_credit_prompt = unverified_credit_prompt + STANDARD_INSTRUCTIONS
        messages = [
                SystemMessage(content=unverified_credit_prompt),
                HumanMessage(content='Get credit information.')
            ]
        response = await invoke_llm(
            messages,
            model="gpt-4o-aisvc",
            temperature=0.3,
            max_tokens=16000,
            nuid=nuid,
            teamName=teamName,
            assistantName=assistantName,
            event="case360_billingstm_unverifiedcredit",
            sessionId=sessionId
        )
        return _complete_and_return(response, "Credit verification unavailable. Manual review required.")

    if accuracy["credit_exists"] and (credit_amount < 0.0 or credit_amount > 0.0):
        logging.info("Entering accurate/unknown credit sec")
        if accuracy["accurate"]:
            # Credit balance exists and is accurate
            refund_data = await get_refund_result(user_id=nuid, smart_note_id=smart_note_id, mrn=rmrn, region_code=region_code)

            if "No refund" in refund_data:
                norefund_prompt = f"""You are a healthcare billing assistant providing guidance on credit balances and refund actions.
            {FORMATTING_INSTRUCTIONS}

            Write a concise recommendation for the case handler as follows:
            - A verified credit balance exists, but no refund has been initiated.
            - Advise the member that the credit will be applied to the next billing cycle.

            Running Balance Summary:
            {accuracy_text}

            #### Per-Account Accuracy Breakdown:
            {per_account_summary}

            {RUNNING_BALANCE_INSTRUCTIONS}

            Respond with the above message **exactly as written below** — do not modify, summarize, or add extra context.

            **Instructions for Running Balance Table Presentation:**
            1. Convert this data into a **piped Markdown table** with the following headers:
            | Month | Premium | Payment | Adjustment | Running Balance |
            2. Present a **separate table per billing account**, each prefixed with the Account ID.
            3. Then include a consolidated table across all accounts.
            4. Make sure the numbers are aligned as text, with two decimal points where appropriate.
            5. Include these tables in your response as the "Running Balance Summary" section.
            """
                norefund_prompt = norefund_prompt + STANDARD_INSTRUCTIONS

                messages = [
                    SystemMessage(content=norefund_prompt),
                    HumanMessage(content='Get refund information.')
                ]
                response = await invoke_llm(
                    messages,
                    model="gpt-4o-aisvc",
                    temperature=0.3,
                    max_tokens=16000,
                    nuid=nuid,
                    teamName=teamName,
                    assistantName=assistantName,
                    event="case360_billingstm_creditexists_norefund",
                    sessionId=sessionId
                )
                return _complete_and_return(response, "Verified credit — no refund record found.")

            refund_dates = await check_refund_date(refund_data, nuid, teamName, sessionId, assistantName)
            refund_info = refund_dates

            approval_date_match = re.search(r'"Refund Approval Date":\s*"(\d{4}-\d{2}-\d{2})"', refund_info)

            if approval_date_match:
                approval_date = date.fromisoformat(approval_date_match.group(1))
                days_since = (date.today() - approval_date).days

                if days_since > 15:
                    refund_processed_prompt = f"""You are a healthcare billing assistant providing guidance on credit balances and refund actions.
                {FORMATTING_INSTRUCTIONS}

                Compose a concise recommendation for the case handler:
                - The credit balance has been verified and is accurate.
                - A refund was approved on {approval_date}, which was {days_since} days ago.
                - Recommend contacting Accounts Payable to confirm if the check has been cashed.
                - If the check has not been cashed, advise voiding and reissuing the check.
                - Include Refund Amount, Refund Source, and Refund Status from the Refund Data.

                #### Refund Data
                {refund_data}

                Accuracy breakdown:
                {per_account_summary}

                {RUNNING_BALANCE_INSTRUCTIONS}

                Running Balance Summary:
                {accuracy_text}
                """
                    refund_processed_prompt = refund_processed_prompt + STANDARD_INSTRUCTIONS
                    messages = [
                        SystemMessage(content=refund_processed_prompt),
                        HumanMessage(content='Get refund information.')
                    ]
                    response = await invoke_llm(
                        messages,
                        model="gpt-4o-aisvc",
                        temperature=0.3,
                        max_tokens=16000,
                        nuid=nuid,
                        teamName=teamName,
                        assistantName=assistantName,
                        event="case360_billingstm_creditexists_oldrefund",
                        sessionId=sessionId
                    )
                    return _complete_and_return(response, "Older approved refund — recommendation ready.")
                else:
                    refund_processed_prompt = f"""You are a healthcare billing assistant providing guidance on credit balances and refund actions.
                {FORMATTING_INSTRUCTIONS}

                - The credit balance has been verified and is accurate.
                - A refund was approved on {approval_date}, which was {days_since} days ago.
                - Advise informing the member that the refund has been processed.
                - Include Refund Amount, Refund Source, and Refund Status from the Refund Data.

                #### Refund Data
                {refund_data}

                Accuracy breakdown:
                {per_account_summary}

                {RUNNING_BALANCE_INSTRUCTIONS}

                Running Balance Summary:
                {accuracy_text}
                """
                    refund_processed_prompt = refund_processed_prompt + STANDARD_INSTRUCTIONS
                    messages = [
                        SystemMessage(content=refund_processed_prompt),
                        HumanMessage(content='Get refund information.')
                    ]
                    response = await invoke_llm(
                        messages,
                        model="gpt-4o-aisvc",
                        temperature=0.3,
                        max_tokens=16000,
                        nuid=nuid,
                        teamName=teamName,
                        assistantName=assistantName,
                        event="case360_billingstm_refund_recent",
                        sessionId=sessionId
                    )
                    return _complete_and_return(response, "Recent approved refund — recommendation ready.")
            else:
                unverified_refund_prompt = f"""You are a healthcare billing assistant providing guidance on credit balances and refund actions.
            {FORMATTING_INSTRUCTIONS}

            A refund appears to have been initiated, but the approval date could not be determined.
            Recommend a manual follow-up to confirm refund status.

            Accuracy breakdown:
            {per_account_summary}

            {RUNNING_BALANCE_INSTRUCTIONS}

            Running Balance Summary:
            {accuracy_text}
            """
                unverified_refund_prompt = unverified_refund_prompt + STANDARD_INSTRUCTIONS
                messages = [
                        SystemMessage(content=unverified_refund_prompt),
                        HumanMessage(content='Get refund information.')
                    ]
                response = await invoke_llm(
                    messages,
                    model="gpt-4o-aisvc",
                    temperature=0.3,
                    max_tokens=16000,
                    nuid=nuid,
                    teamName=teamName,
                    assistantName=assistantName,
                    event="case360_billingstm_refund_unverified",
                    sessionId=sessionId
                )
                return _complete_and_return(response, "Refund status requires manual follow-up.")
                
        else:
            logging.info("Entering inaccurate credit sec")
            # Inaccurate credit balance → suggest CC ticket
            inaccurate_credit_prompt = f"""You are a healthcare billing assistant.
            {FORMATTING_INSTRUCTIONS}

            The credit balance could not be validated. Recommend creating a Command Center ticket in ORMB for further investigation.

            Running Balance Summary:
            {accuracy_text}

            #### Per-Account Accuracy Breakdown:
            {per_account_summary}

            {RUNNING_BALANCE_INSTRUCTIONS}

            Respond with the above message **exactly as written below** — do not modify, summarize, or add extra context.

            **Instructions for Running Balance Table Presentation:**
            1. Convert this data into a **piped Markdown table** with the following headers:
            | Month | Premium | Payment | Adjustment | Running Balance |
            2. Present a **separate table per billing account**, each prefixed with the Account ID.
            3. Then include a consolidated table across all accounts.
            4. Make sure the numbers are aligned as text, with two decimal points where appropriate.
            5. Include these tables in your response as the "Running Balance Summary" section.
            """
            inaccurate_credit_prompt = inaccurate_credit_prompt + STANDARD_INSTRUCTIONS
            messages = [
                        SystemMessage(content=inaccurate_credit_prompt),
                        HumanMessage(content='Get credit information.')
                    ]
            response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.3,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_billingstm_inaccurate",
                sessionId=sessionId
            )
            return _complete_and_return(response, "Inaccurate credit balance — recommendation ready.")

    elif accuracy["credit_exists"] and credit_amount==0.0:
            logging.info("Entering policies sec")
            number_policies_prompt = f"""
                You are a data extractor.

                From the plan information below, extract and return only the total number of unique policies or plan coverages the member has.

                Only respond with a single integer string (e.g., 2). Do not include any extra text, explanation, formatting, or characters.

                ---

                {plan_info}
                """
            number_policies_prompt = number_policies_prompt + STANDARD_INSTRUCTIONS

            messages = [
                        SystemMessage(content=number_policies_prompt),
                        HumanMessage(content='Get policies information.')
                    ]
            response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.3,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName,
                event="case360_billingstm_policies",
                sessionId=sessionId
            )
            policies = int(response.strip())
            overpaid_plan = determine_overpaid_plan(plan_info, accuracy_text)
            if policies > 1:
                prompt = f"""
                You are a data processor.

                Based on the coverage start dates, determine whether the following plan (Plan causing the credit balance) is the most recent (latest) plan in the list.

                Respond with either:
                - "Yes" — if it is the latest plan
                - "No" — if it is not

                Do not include any additional text, explanation, or formatting.

                ---

                Plan causing the credit balance:
                {overpaid_plan}

                All Plans Information:
                {plan_info}
                """
                prompt = prompt + STANDARD_INSTRUCTIONS
                messages = [
                        SystemMessage(content=prompt),
                        HumanMessage(content='Get billing information.')
                    ]
                response = await invoke_llm(
                    messages,
                    model="gpt-4o-aisvc",
                    temperature=0.3,
                    max_tokens=16000,
                    nuid=nuid,
                    teamName=teamName,
                    assistantName=assistantName,
                    event="case360_billingstm_latest_plan",
                    sessionId=sessionId
                )
                if response.strip() == "Yes":
                    prompt = f"""You are a healthcare billing assistant.
                {FORMATTING_INSTRUCTIONS}

                - There is dual coverage on the account.
                - The credit balance was applied to the most recent plan: {overpaid_plan}
                - Extract dual coverage details from the plan information for user context.
                - Include system reported balance and calculated running balance.

                Latest Plan Information (extract only the latest plan):
                If user query specifically asks about total balance on the account or running balance, also include the following information in the response:
                - System reported balance
                - Calculated running balance based on premiums, payments and adjustments
                - Present a **separate running balance table per billing account**, each prefixed with the Account ID, formatted as a piped Markdown table with headers:
                    | Month | Premium | Payment | Adjustment | Running Balance |
                - Then include a consolidated table across all accounts.

                #### Per-Account Accuracy Breakdown:
                {per_account_summary}
                    
                -------

                Plans Information:
                {plan_info}

                {RUNNING_BALANCE_INSTRUCTIONS}

                Running Balance Summary:
                {accuracy_text}
                """
                    prompt = prompt + STANDARD_INSTRUCTIONS

                    messages = [
                        SystemMessage(content=prompt),
                        HumanMessage(content='Get billing information.')
                    ]
                    response = await invoke_llm(
                        messages,
                        model="gpt-4o-aisvc",
                        temperature=0.3,
                        max_tokens=16000,
                        nuid=nuid,
                        teamName=teamName,
                        assistantName=assistantName,
                        event="case360_billingstm_credit_applied",
                        sessionId=sessionId
                    )
                    return _complete_and_return(response, "Credit applied to latest plan — recommendation ready.")
                else:
                    prompt = f"""You are a healthcare billing assistant.
                {FORMATTING_INSTRUCTIONS}

                - The credit balance was applied to: {overpaid_plan}
                - However, this is NOT the most recent plan. Ensure the credit is applied to the latest plan instead.
                - Extract dual coverage details from the plan information for user context.

                Latest Plan Information (extract only the latest plan):
                If user query specifically asks about total balance on the account or running balance, also include the following information in the response:
                - System reported balance
                - Calculated running balance based on premiums, payments and adjustments
                - Present a **separate running balance table per billing account**, each prefixed with the Account ID, formatted as a piped Markdown table with headers:
                    | Month | Premium | Payment | Adjustment | Running Balance |
                - Then include a consolidated table across all accounts.

                #### Per-Account Accuracy Breakdown:
                {per_account_summary}
                    
                -------

                Plans Information:
                {plan_info}

                {RUNNING_BALANCE_INSTRUCTIONS}

                Running Balance Summary:
                {accuracy_text}
                """
                    prompt = prompt + STANDARD_INSTRUCTIONS

                    messages = [
                        SystemMessage(content=prompt),
                        HumanMessage(content='Get billing information.')
                    ]
                    response = await invoke_llm(
                        messages,
                        model="gpt-4o-aisvc",
                        temperature=0.3,
                        max_tokens=16000,
                        nuid=nuid,
                        teamName=teamName,
                        assistantName=assistantName,
                        event="case360_billingstm_credit_wrong_plan",
                        sessionId=sessionId
                    )
                    return _complete_and_return(response, "Credit on non-latest plan — recommendation ready.")
                
            else:

                prompt = f"""You are a healthcare billing assistant.
                {FORMATTING_INSTRUCTIONS}

            Advise the case worker on next steps:
            - Manually review the member's plan history to check for any changes.
            - If no plan changes and a credit exists but is not reflected in ORMB, recommend creating a Command Center ticket to correct the credit balance.

            Latest Plan Information (extract only the latest plan):
            {plan_info}
            If user query specifically asks about total balance on the account or running balance, also include the following information in the response:
                - System reported balance
                - Calculated running balance based on premiums, payments and adjustments
                - Present a **separate running balance table per billing account**, each prefixed with the Account ID, formatted as a piped Markdown table with headers:
                    | Month | Premium | Payment | Adjustment | Running Balance |
                - Then include a consolidated table across all accounts.

            #### Per-Account Accuracy Breakdown:
            {per_account_summary}
                    
                -------

            {RUNNING_BALANCE_INSTRUCTIONS}

            Running Balance Summary:
            {accuracy_text}
            """
                prompt = prompt + STANDARD_INSTRUCTIONS

                messages = [
                        SystemMessage(content=prompt),
                        HumanMessage(content='Get billing information.')
                    ]
                response = await invoke_llm(
                    messages,
                    model="gpt-4o-aisvc",
                    temperature=0.3,
                    max_tokens=16000,
                    nuid=nuid,
                    teamName=teamName,
                    assistantName=assistantName,
                    event="case360_billingstm_manual_review",
                    sessionId=sessionId
                )
                return _complete_and_return(response, "Manual review required.")

            
    else:
        # === NO CREDIT EXISTS - POSITIVE BALANCE ===
        # Determine response tone based on query intent
        accounts = billing_data.get("subscriber", {}).get("billingAccounts", [])
        first_invoices = []

        for account in accounts:
            invoicePeriods = account.get("accountFTSummary", {}).get("invoicePeriods", [])
            if invoicePeriods:
                first_invoices.append(invoicePeriods[0])

        # Map old keys to new names
        key_mapping = {
            "cmInvoiceId": "cmInvoiceId",
            "invoiceBalDue": "unpaidAmount",
            "invoiceCurrDue": "billedAmount",
            "invoiceCurrCharge": "invoiceCurrCharge",
            "invActivityEndDt": "invActivityEndDt"
        }

        filtered_invoices = [
            {new_key: invoice.get(old_key) for old_key, new_key in key_mapping.items()}
            for invoice in first_invoices
        ]

        # === CONTEXT-AWARE PROMPT ===
        if is_credit_query:
            # User asked about CREDIT - mention that no credit exists
            context_note = """
**Credit Balance Status**: No credit balance exists on this account. The running balance shows a positive amount, indicating the member owes this balance. There is no refund due.
"""
        elif is_billing_query:
            # User asked about BILLING - focus on amount due, not credit
            context_note = f"""
**Billing Status**: The member has an outstanding balance of ${final_running_balance:.2f} due on their account. This represents the amount owed based on premiums billed, payments received, and adjustments applied.
"""
        else:
            # Generic query - mention balance status neutrally
            context_note = f"""
**Account Balance Status**: The member's account shows a positive balance of ${final_running_balance:.2f}. This represents the amount owed on the account based on the running balance calculation.
"""

        prompt = f"""
You are a healthcare billing assistant helping a case manager understand a member's invoice and payment concerns.
{FORMATTING_INSTRUCTIONS}

**Query Context**: {query}

{context_note}

**Task**:
1. If the final running balance is $0.00 and the latest invoice unpaid balance is also $0.00, respond:
   "The running balance on the member's account is $0.00. The account is fully balanced."

2. If the final running balance is greater than $0:
   - Extract the most recent invoice (latest `invActivityEndDt`).
   - Compare the `invoiceBalDue` (system-reported balance) to the calculated running balance.
   - **If consistent** (the two amounts match or are close): summarize the member's plan, monthly premium, latest payment, and latest adjustment. Advise sharing this information with the Case Manager via METRS. If `invoiceCurrDue` (billed amount) differs from the running balance, recommend correcting the billed amount or issuing a new invoice and include the billed amount.
   - **If inconsistent** (the system-reported `invoiceBalDue` does NOT match the calculated running balance): **YOU MUST explicitly recommend that the case manager create a Command Center (CC) ticket in ORMB** to investigate and correct the balance discrepancy. State the two amounts that do not match. This recommendation is REQUIRED whenever there is a mismatch — do NOT skip it.

3. Include these sections once each, in this order:
   - Latest Invoice (most recent only)
   - Billing Summary (current balance, current month charges, latest payment, paid through date, latest adjustment — no full history)
   - Premium Data
   - Latest Plan Information (latest plan only — no older plan history)
   - Running Balance Summary

4. If information is missing or balance could not be calculated, advise the case manager to perform a manual review rather than speculating.

5. Always include a detailed **Running Balance Summary** at the end:
        **CRITICAL INSTRUCTIONS FOR RUNNING BALANCE SUMMARY:**
        - Present a **separate running balance table per billing account**, each prefixed with the Account ID.
        - Convert **ALL rows** from the raw running balance data into **piped Markdown tables** with headers:  
            | Month | Premium | Payment | Adjustment | Running Balance |  
        - After the per-account tables, include a **Consolidated** table across all accounts.
        - Include **EVERY SINGLE MONTH** from the data, not just a sample.
        - Format all numbers with two decimal points (e.g., $XXX.XX).
        - Do NOT omit or skip any months - show the complete calculation from start to finish.

6. Include the per-account accuracy breakdown in your summary.
---
**Latest Invoice**:
{filtered_invoices}

**Billing Summary**:
{billing_data_summary}

**Premium Data**:
{premium_data}

**Latest Plan Information** (extract only the latest plan):
{plan_info}

{RUNNING_BALANCE_INSTRUCTIONS}

**Running Balance Summary**:
{accuracy_text}

**Per-Account Accuracy Breakdown**:
{per_account_summary}
"""
        prompt = prompt + STANDARD_INSTRUCTIONS

        messages = [
                        SystemMessage(content=prompt),
                        HumanMessage(content='Get billing information.')
                    ]
        response = await invoke_llm(
            messages,
            model="gpt-4o-aisvc",
            temperature=0.3,
            max_tokens=16000,
            nuid=nuid,
            teamName=teamName,
            assistantName=assistantName,
            event="case360_billingstm_summary",
            sessionId=sessionId
        )
        return _complete_and_return(response, "Billing summary complete.")
    

if __name__ == "__main__":
    logging.info("Starting MCP Server for Billing Statement Helpers...")
    mcp.run(transport="stdio")
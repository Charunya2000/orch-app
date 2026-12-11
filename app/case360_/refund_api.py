import os
import re
import sys
import json
from datetime import date

sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr  
)

# Ensure project root is on sys.path when running as a subprocess
_base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _base_dir not in sys.path:
    sys.path.insert(0, _base_dir)

from mcp.server.fastmcp import FastMCP
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from _blob_helpers import save_to_blob, load_from_blob
from app.case360_._mcp_tools import load_mcp_tools


from running_balance import (
        check_credit_balance_accuracy_by_coverage_sql,
        parse_credit_balance_output, 
        analyze_credit_balance_accuracy
    )
from app.case360_._llm import invoke_llm, HumanMessage, SystemMessage
from app.case360_.chatlogger import log_background_job_status


def safe_extract_content(llm_response):
    """
    Safely extract content from LLM response.
    Handles both AIMessage objects, dictionary responses, and plain strings.
    """
    if llm_response is None:
        return ""
    
    # If it's already a plain string (from invoke_llm), return it
    if isinstance(llm_response, str):
        return llm_response.strip()
    
    # If it has a content attribute (AIMessage, etc.), use it
    if hasattr(llm_response, 'content'):
        content = llm_response.content
        if isinstance(content, str):
            return content.strip()
        return str(content).strip()
    
    # If it's a dictionary with 'content' key
    if isinstance(llm_response, dict):
        content = llm_response.get('content', '')
        if isinstance(content, str):
            return content.strip()
        return str(content).strip()
    
    # Fallback: convert to string and strip
    return str(llm_response).strip()



mcp = FastMCP("refund_helpers")

from app.config import Config
global_config = Config()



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



async def get_refund_result(user_id: str, smart_note_id: str, mrn: str, region_code: str) -> str:
    async with stdio_client(server_params) as (read_r, write_r):
        async with ClientSession(read_r, write_r) as refund_session:
            await refund_session.initialize()
            refund_tools = await load_mcp_tools(refund_session)
            logging.info(f"[GET_REFUND_RESULT] Loaded refund tools")
            refund_tool = next((t for t in refund_tools if t.name == "refund_data"), None)
            if not refund_tool:
                raise Exception("Refund data tool not found.")
            
            refund_result = await refund_tool.ainvoke({
                    "mrn": mrn,
                    "region": region_code
                })
            if isinstance(refund_result, (list, tuple)) and refund_result:
                refund_details = str(refund_result[0]).strip()
            else:
                refund_details = str(refund_result).strip() or "No refund info found."
    save_to_blob(user_id, smart_note_id, refund_details, blob_prefix="case360_smartnote_memory/refund_cache")
    logging.info(f"[GET_REFUND_RESULT] Refund details saved to blob")

    return refund_details




async def get_member_info(user_id: str, smart_note_id: str):
    cached_mrn_region = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/member_mrn_region")    
    member_info = {
        "mrn": cached_mrn_region['member_mrn'],
        "region_code": cached_mrn_region['region_code'],
        "from_date": cached_mrn_region['from_date'],
        "to_date": cached_mrn_region['to_date'],
        "rmrn": cached_mrn_region['rmrn']
    }
    return member_info




def clean_json_response(response: str):
    try:
        # Try direct parsing first
        return json.loads(response)
    except json.JSONDecodeError:
        # Try to extract the JSON list using regex
        match = re.search(r'\[\s*{.*?}\s*\]', response, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError as e:
                raise ValueError(f"JSON parse failed after extraction: {e}")
        raise ValueError("Valid JSON list not found in response.")



def is_acct_effectuated(billing_data: str):
    return f"""
    You are a healthcare billing assistant.

    Your task is to analyze the Billing Information and determine if any payment has been made for each account.

    ### Criteria:
    - For each Account ID, if there is any "Paid Amount" greater than 0 or a valid "Payment Date", mark "Payment Exists?" as "Yes".
    - Otherwise, mark it as "No".

    Return only a **valid JSON array** of objects in this exact format:

    [
        {{"Account ID": "123456789", "Payment Exists?": "Yes"}},
        {{"Account ID": "987654321", "Payment Exists?": "No"}}
    ]

    ⚠️ Your response must be:
    - A valid **JSON array** (no Python syntax, no trailing commas)
    - No explanations, no headings, no formatting — only the raw JSON list

    ### Billing Information:
    {billing_data}
    """


def adjustment_review(billing_data: str, running_balance: str, acct_id: str):
    return f"""
    Your task is to evaluate if an adjustment is offsetting the overpayment for account ID: {acct_id}.

    ---

    ## Evaluation Criteria

    1. Extract **Adjustment Details** from the Billing Information for the given account.
    2. Check if **Final Running Balance < 0**.
    3. Identify if a **recent adjustment** exists on account={acct_id} that:
        - Offsets or decreases the Final Running Balance amount i.e.:
            - Final running balance amount - adjustment amount = 0 OR
            - Final running balance amount - adjustment amount < Final running balance amount 
        - Is of one of the following types: `DISP`, `ESCH`, `WO`, or `DCOL`

    ---

    ## Output Instructions

    - If such an adjustment exists:
        - Return the following:
            - `"Adjustment offsetting overpayment found."`
            - Adjustment Type, Amount, Date
            - Updated balance logic if the adjustment is reversed (e.g., new running balance becomes $0)
    - Else:
        - Return: `"No adjustment exists that requires reversal."`

    Return only the final result. Do not include extra commentary, labels, or markdown formatting.

    ---

    ### Billing Information:
    {billing_data}

    ---

    ### Running Balance Summary:
    {running_balance}
    """

def determine_overpaid_plan(plan_info, running_balance):
    return f"""
    You are a healthcare billing analyst. Your task is to evaluate whether an overpayment exists, and if so, determine **which plan** it is associated with.

    ### Instructions:
    1. **Check Final Running Balance** from the provided summary.
    - If **Final Running Balance >= 0**, reply: `"No overpayment exists. Final Calculated Running Balance is not negative."`
    - If **Final Running Balance < 0**, proceed to step 2.

    2. Determine which **coverage period and plan** is responsible for the overpayment.

    ### Output (only if overpayment exists):
    Return the following **only for the plan** that caused the negative balance:
    - **Plan Name**
    - **Coverage Start Date - End Date**
    - **Plan Group ID**

    Do **not** list multiple plans. Do **not** include any explanation or summary. Only return the data for the plan tied to the overpayment.

    ---

    ### Plan Information:
    {plan_info}

    ---

    ### Running Balance Summary:
    {running_balance}
    """

def build_full_audit_prompt(
    user_query: str,
    member_info: dict,
    plan_info: str,
    premium_info: str,
    effectuation_notes: str,  
    billing_info: str,
    credit_balance: str,
    refund_result: str,
    credit_balance_accuracy: dict,  
    running_balance: str,  
    overpaid_coverage_plan: str,
    adjustment_reversal: str,
) -> str:
    
    # === FORMAT ACCURACY ANALYSIS FOR LLM ===
    # Handle cases where values might be strings (e.g., "Unknown")
    final_balance = credit_balance_accuracy.get('final_running_balance', 0.0)
    system_balance = credit_balance_accuracy.get('system_reported_balance', 0.0)
    difference = credit_balance_accuracy.get('difference', 0.0)
    
    # Convert to float if string, otherwise use as-is
    if isinstance(final_balance, str):
        final_balance_str = final_balance
    else:
        final_balance_str = f"${final_balance:.2f}"
    
    if isinstance(system_balance, str):
        system_balance_str = system_balance
    else:
        system_balance_str = f"${system_balance:.2f}"
    
    if isinstance(difference, str):
        difference_str = difference
    else:
        difference_str = f"${difference:.2f}"
    
    accuracy_formatted = f"""
**Credit Balance Accuracy Analysis:**
- Verified: {credit_balance_accuracy.get('verified', 'Unknown')}
- Accurate: {credit_balance_accuracy.get('accurate', 'Unknown')}
- Balance Type: {credit_balance_accuracy.get('balance_type', 'Unknown')}
- Credit Exists: {credit_balance_accuracy.get('credit_exists', 'Unknown')}
- Running Balance Type: {credit_balance_accuracy.get('running_balance_type', 'Unknown')}
- Final Calculated Running Balance: {final_balance_str}
- System-Reported Balance: {system_balance_str}
- Difference: {difference_str}
- Summary: {credit_balance_accuracy.get('summary', 'Unknown')}
"""
    
    return f"""
You are a **Healthcare Billing and Membership Audit Assistant**.

Your job is to review the provided data and create a **clear, audit-ready summary** of the member's refund or credit situation.

---

### Core Instructions

- Use **only** the data given below.  
- **Do not guess or make up information.**  
- If any data is **missing, incomplete, or inconsistent**:
  1. Clearly state what is missing or unclear.
  2. Briefly explain why (e.g., not provided, incomplete, or inconsistent).
  3. Direct where to verify it:
     - **Plan/eligibility details → TapMem**
     - **Billing, payments, credits, adjustments → ORMB**

Do **not** mention internal tables, database names, or data models.  
Keep your tone professional and factual for audit or case documentation.

---

### Response Logic

#### 1. Intent (Decide Silently)
Figure out what the user wants and focus your answer accordingly:

| Intent | What to Focus On |
|--------|------------------|
| **Refund Status** | Has a refund been issued? What amount, date, and method? |
| **Refund Eligibility** | Does the member qualify for a refund? What are the next steps? |
| **Credit Balance Accuracy** | Does the system's credit balance match the calculated balance? |
| **General** | Summarize findings, balances, and recommended actions. |

#### 2. Payment Check
- If **no payment exists** and **all plans are terminated**:  
  - State: "No refund is due as no payment(s) exist on the account(s)."  
  - Do not continue further.

#### 3. Plan Status
- Identify if plans are **Active**, **Termed**, **Mixed**, or **Missing** (explain why if missing).

#### 4. Refund Eligibility
- Refunds are only possible if:
  - Member status is NEITHER Active NOR Pending Active 
  - At least one payment exists
  - All plans are termed
  - Final Calculated Running Balance < 0
  - No reversal adjustment offsets this balance

#### 5. Credit Balance Evaluation
- If **Credit = 0**: No refund due unless credit accuracy is marked inaccurate and Final Calculated Running Balance < 0.
- If **Credit < 0**: Evaluate for accuracy and refund.
- If **Credit > 0**: Member owes a balance; refund not applicable.
- Always include:
  - Credit balance accuracy
  - Final Calculated Running Balance (or note if missing)
  - Guidance if verification is needed

#### 6. Adjustment Review
- If an adjustment reversal is needed, include type, date, amount, and what happens after reversal.
- Otherwise, skip.

#### 7. Refund Handling
- If a refund was already issued, provide amount, date, and method.
- If not, determine eligibility based on plan and balance.
- If any required data is missing, advise where to verify (TapMem for plan, ORMB for billing).

#### 8. Missing Data
- Always specify what to verify and where:
  | Data Type | Where to Verify |
  |-----------|----------------|
  | Plan Info | TapMem |
  | Payment Info | ORMB |
  | Adjustment Info | ORMB |
  | Credit Balance | ORMB |
  | Final Calculated Running Balance | RITA |

---

### Output Format

- Respond in **clean, professional Markdown**.
- Only include sections that apply.
- Write as if advising a case worker (not a member).
- Do not suggest contacting customer service.
- Keep the response concise and focused on the data and next steps.
- Do NOT include any internal notes, database references or data fields used for the purpose of the evaluation. Only provide the final audit summary and recommendations based on the provided data.

---

### **Refund Evaluation**

1. **Plan Status**: [Active / Pending Active / Termed / Mixed / Missing (with reason)]  
    - If member status is **Pending Active**:
        - State: "Refund is not applicable. The member's coverage has not yet become effective."
        - Do not evaluate payments, running balance, or refund eligibility further.
    - If member is active:
        - State: "Refund is not applicable. The member's is currently active."
        - If credit exists on any account:
            - Confirm if overpayment was applied to the new plan. If not, recommend transferring the credit balance to the new plan.
            - If there is a gap in coverage and the credit is on an old account, recommend refunding the credit instead of applying it to new coverage.
    - If member has only termed plans, proceed to the next steps for refund eligibility evaluation.
2. **Credit Balance (System)**: [Amount and Accuracy]  
3. **Final Calculated Running Balance**: [Value or note if missing + where to verify]  
4. **Refund Eligibility**: [Eligible / Not Eligible / Cannot Be Determined (with reason)]  
5. **Next Steps**:  
   - [Clear, actionable instructions for refund, write-on, or verification]  
   - If verification needed, state whether to check in TapMem or ORMB.

#### **Credit Balance Accuracy Summary (If Available)**
- Include the accuracy analysis summary.
- If missing, explain why.

⚠️ **Verification Reminder:**  
If any critical data (plan end date, payment record, or credit balance) is missing or inconsistent, confirm details in **TapMem (for eligibility)** or **ORMB (for billing)** before proceeding.

---

### **Provided Data**

**User Query:**  
{user_query}

**Member Plan Information:**  
{plan_info}

**Billing Information:**  
{billing_info}

**Premium Information:**  
{premium_info}

**Credit Balance (System):**  
{credit_balance}

**Credit Balance Accuracy Analysis:**  
{accuracy_formatted}

**Refund History:**  
{refund_result}

**Adjustment Review:**  
{adjustment_reversal}

**Payment Existence Notes:**  
{effectuation_notes}

**Overpaid Coverage Plan Info:**  
{overpaid_coverage_plan}
"""




def clean_and_parse_effectuation_output(raw_output):
    # If already a list (not string), return as is
    if isinstance(raw_output, list):
        return raw_output

    # Remove any Markdown code block markers (```json, ```python, ```)
    raw_output = re.sub(r"```(?:json|python)?", "", raw_output).strip("` \n")

    # Attempt to isolate JSON array from raw LLM output
    lines = raw_output.splitlines()
    json_start = next((i for i, line in enumerate(lines) if line.strip().startswith("[")), 0)
    clean_lines = lines[json_start:]

    # Join lines into a single string
    json_string = "\n".join(clean_lines).strip()

    try:
        return json.loads(json_string)
    except json.JSONDecodeError as e:
        # Optional: fallback to literal_eval if json.loads fails
        import ast
        try:
            return ast.literal_eval(json_string)
        except Exception as fallback_e:
            raise ValueError(f"Failed to parse effectuation output.\nJSON Error: {e}\nLiteral Eval Error: {fallback_e}")


@mcp.tool()
async def refund_intent_tool(nuid: str, teamName: str, sessionId: str, assistantName: str, 
                             query: str, smart_note_id: str, premium_data, credit_balance, plan_info,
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
            logging.info("[REFUND][BACKGROUND_STATUS][EMIT_SUCCESS] background_id=%s status=%s", background_id, status)
        else:
            logging.warning("[REFUND][BACKGROUND_STATUS][EMIT_FAILED] background_id=%s status=%s", background_id, status)

    _emit_workflow_status("Fetching member and refund details...", "PROCESSING")

    try:
    
        logging.info(f"[REFUND_INTENT_TOOL] Fetching member info...")
        member_info = await get_member_info(nuid, smart_note_id)
        refund_data_raw = await get_refund_result(nuid, smart_note_id, member_info["rmrn"], member_info["region_code"])
        # refund_data = await get_refund_result(nuid, smart_note_id, member_info["rmrn"], member_info["region_code"])
        logging.info(f"[REFUND_INTENT_TOOL] Refund data retrieved successfully")
        _emit_workflow_status("Evaluating refund scenario...", "PROCESSING")
        # refund_exists = {}
        refund_data = {}
        refund_exists = {}

        # if isinstance(refund_data, str):
        if isinstance(refund_data_raw, str):
            try:
                # refund_data = json.loads(refund_data)  # Parse the string into a dict
                # refund_exists = refund_data.get("CmGetAcctRefundDetailService", {}).get("subscriber", {}).get("refundList", {})
                payload = refund_data_raw.strip()
                if payload:
                    try:
                        refund_data = json.loads(payload)
                        refund_exists = refund_data.get("CmGetAcctRefundDetailService", {}).get("subscriber", {}).get("refundList", {})
                    except json.JSONDecodeError:
                        logging.info("[REFUND_INTENT_TOOL] Refund payload is not valid JSON; continuing with no-refund fallback path")
                        refund_data = {}
                        refund_exists = {}
            except json.JSONDecodeError:
                _emit_workflow_status("Refund workflow failed: refund response parsing failed.", "Failed")
                sys.stdout.flush()
                sys.stderr.flush()
                return "Your query regarding refund cannot be processed at this time due to an error. No refund data could be retrieved. Please try again later. If the issue persists, please contact support."
            
        if refund_exists != {}:
            # Old prompt recommendation block (kept for reference per request):
            # ### Recommendation
            # - If approved > 21 days:
            # - Follow up with Remittance/AP to confirm if check was cashed.
            # - If check not cashed, request void + reissue.
            # - Send follow-up to `kpvoid`.
            # - If approved <= 21 days:
            # - Inform that refund is initiated and in progress.
            # --sri made changes -1189
            prompt = f"""
            You are a healthcare billing assistant preparing a case-worker-ready update.

            ## Output contract (must follow exactly)
            - Return only final GitHub-flavored Markdown intended for direct display.
            - Do NOT return JSON, XML, or code blocks.
            - Do NOT wrap the response in triple backticks.
            - Do NOT include escape sequences (\\n, \\t) or backslashes.
            - Ensure all markdown markers are balanced and closed (**bold**, *italic*, inline `code`).
            - Keep language concise, professional, and action-oriented.
            - Always include dollar signs for currency values.
            - If a required field is missing, write: `Not available in provided data`.

            ## Required sections (in this order)
            ### Refund Summary
            - **Refund Amount:** $...
            - **Approved Date:** YYYY-MM-DD
            - **Status:** ...
            - **Approved More Than 21 Days Ago:** Yes/No

            ### Recommendation
            - Determine recommendation using refund **Status** first, then age.
            - Status interpretation rules:
            - 'Frozen' means the refund has already been succesfylly processed/completed in ORMB. Do NOT describe 'Frozen' it as pending, in progress, or not yet processed.
            - 'Cancelled' means the refund has been cancelled. 
            - 'Error' means the system cannot distribute the payment. 
            - Only use pending/in-progress wording when the status explicitly indicates pending workflow (for example: `Requested`, `Initiated`, `In Progress`, `Pending`).
            - If status indicates completed/processed (including `Frozen`):
            - Communicate that refund processing is complete in the source system.
            - If approved > 21 days and refund method is check, follow up with Remittance/AP to confirm if check was cashed; if not cashed, request void + reissue and send follow-up to `kpvoid`.
            - If status indicates pending workflow:
            - State that processing is still in progress.
            - Do not state refund is going back to a credit card unless refund source/method explicitly says credit card.

            ### Notes
            - Include only relevant operational notes.

            Today's date: {date.today()}

            Refund Data:
            {refund_data}
            """
            messages = [
                SystemMessage(content=prompt),
                HumanMessage(content=query)
            ]
            llm_response = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.3,
                max_tokens=16000,
                nuid=nuid,
                teamName=teamName,
                assistantName=assistantName or "Insight360",
                event="case360_refund",
                sessionId=sessionId
            )
            _emit_workflow_status("Refund recommendation generated.", "PROCESSING")
            return safe_extract_content(llm_response) or "No response generated."

            
        else:
            try:
                billing_data_ = load_from_blob(user_id=nuid, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/billing_json_cache")

                # Wrap the list inside the desired format
                billing_data_ = {
                    "subscriber": {
                        "billingAccounts": billing_data_
                    }
                }

                billing_data_ = json.dumps(billing_data_)

                billing_data = {}
                if billing_data_:
                    if isinstance(billing_data_, str) and billing_data_.strip():
                        try:
                            billing_data = json.loads(billing_data_)
                        except json.JSONDecodeError:
                            billing_data = {}
                    elif isinstance(billing_data_, dict):
                        billing_data = billing_data_


                credit_balance = parse_credit_balance_output(credit_balance)  # dict[str, float]

                # Load subgroup coverage map for premium allocation fallback
                subgroup_coverage_map = load_from_blob(user_id=nuid, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/subgroup_coverage_map") or {}

                credit_balance_accuracy = await check_credit_balance_accuracy_by_coverage_sql(
                    user_id=nuid,
                    smart_note_id=smart_note_id,
                    billing_data=billing_data,
                    reported_credit_balances=credit_balance,
                    premium_data=premium_data,
                    subgroup_coverage_map=subgroup_coverage_map
                )

                accuracy_analysis = analyze_credit_balance_accuracy(credit_balance_accuracy, context="refund")
                premium_info = json.dumps(premium_data, indent=2)
                credit_balance_str = json.dumps(credit_balance, indent=2)
                check_payment_exist_prompt = is_acct_effectuated(billing_data=billing_data)

                messages = [
                    SystemMessage(content=check_payment_exist_prompt),
                    HumanMessage(content="Get payment existence details.")
                ]
        
                check_payment_exist = await invoke_llm(
                    messages,
                    model="gpt-4o-aisvc",
                    temperature=0.3,
                    max_tokens=16000,
                    nuid=nuid,
                    teamName=teamName,
                    assistantName=assistantName or "Insight360",
                    event="case360_payment_existence_check",
                    sessionId=sessionId
                )
                check_payment_exist = safe_extract_content(check_payment_exist)
                
                parsed_accounts = clean_json_response(check_payment_exist)
                adjustment_results = []
                account_effectuation_notes = []
                adjustment_reversal_ = ""
                adjustment_reversal = ""
                for acct in parsed_accounts:
                    if isinstance(acct, str):
                        try:
                            acct = json.loads(acct)
                        except Exception:
                            continue
                    if not isinstance(acct, dict):
                        continue
                    acct_id = acct.get("Account ID")
                    status = acct.get("Payment Exists?")
                    if acct_id is None or status is None:
                        continue

                    if status == "Yes":
                        adjustment_reversal_ = adjustment_review(billing_data=billing_data, acct_id=acct_id, running_balance=credit_balance_accuracy)
                        messages = [
                            SystemMessage(content=adjustment_reversal_),
                            HumanMessage(content="Get adjustment reversal details.")
                        ]
                        llm_response = await invoke_llm(
                            messages,
                            model="gpt-4o-aisvc",
                            temperature=0.3,
                            max_tokens=16000,
                            nuid=nuid,
                            teamName=teamName,
                            assistantName=assistantName or "Insight360",
                            event="case360_refund_adjustment",
                            sessionId=sessionId
                        )
                        adjustment_reversal = safe_extract_content(llm_response)
                        
                        # Append adj result
                        adjustment_results.append({
                            "Account ID": acct_id,
                            "Adjustment Review": adjustment_reversal
                        })
                        account_effectuation_notes.append(f"Payments exist on account {acct_id}.")
                    elif status == "No":
                        account_effectuation_notes.append(f"No payments exist on account {acct_id}.")
                        adjustment_reversal = "No adjustment to be reversed"
                    else:
                        account_effectuation_notes.append(f"Account {acct_id}: Unable to process the request.")
                        adjustment_reversal = "No adjustment to be reversed"

                overpaid_coverage_plan = determine_overpaid_plan(plan_info=plan_info, running_balance=credit_balance_accuracy)
                audit_prompt = build_full_audit_prompt(
                    user_query=query,
                    member_info=member_info,
                    plan_info=plan_info,
                    premium_info=premium_info,
                    billing_info=billing_data,
                    effectuation_notes = account_effectuation_notes,
                    credit_balance=credit_balance_str,
                    refund_result="No refund data found",
                    credit_balance_accuracy=accuracy_analysis,
                    running_balance = credit_balance_accuracy,
                    overpaid_coverage_plan = overpaid_coverage_plan,
                    adjustment_reversal = adjustment_reversal

                )
                # Call LLM with audit prompt
                messages = [
                    SystemMessage(content=audit_prompt),
                    HumanMessage(content=query)
                ]
                llm_response = await invoke_llm(
                    messages,
                    model="gpt-4o-aisvc",
                    temperature=0.3,
                    max_tokens=16000,
                    nuid=nuid,
                    teamName=teamName,
                    assistantName=assistantName or "Insight360",
                    event="case360_refund_audit",
                    sessionId=sessionId
                )
                assistant_response = safe_extract_content(llm_response)
                
                # Save audit to blob for record
                save_to_blob(nuid, smart_note_id, assistant_response, blob_prefix="case360_smartnote_memory/refund_audit")
                _emit_workflow_status("Refund complete.", "PROCESSING")
                logging.info("Refund workflow server returning AI response to router.")
                sys.stdout.flush()
                sys.stderr.flush()

                return assistant_response
            except Exception as e:
                logging.error(f"Error in handle_refund_intent: {e}", exc_info=True)
                _emit_workflow_status("Refund workflow failed during LLM processing.", "PROCESSING")
                sys.stdout.flush()
                sys.stderr.flush()
                return f"Sorry, an error occurred while processing your refund request.\nError in handle_refund_intent: {e}"        
    except Exception as e:
        logging.error(f"Error in refund_intent_tool: {e}", exc_info=True)
        _emit_workflow_status("Refund workflow failed.", "PROCESSING")
        sys.stdout.flush()
        sys.stderr.flush()
        return f"Error during refund intent handling: {str(e)}"


if __name__ == "__main__":
    logging.info("Starting MCP Server for Refund Helpers...")
    mcp.run(transport="stdio")

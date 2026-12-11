import json
import os
import sys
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
from mcp.client.stdio import stdio_client
from mcp import ClientSession, StdioServerParameters
from app.case360_._llm import invoke_llm, HumanMessage, SystemMessage, AIMessage
from app.case360_._mcp_tools import load_mcp_tools
from app.case360_._blob_helpers import load_from_blob
from app.case360_.chatlogger import log_background_job_status

mcp = FastMCP("term_helpers")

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


async def get_member_info(user_id: str, smart_note_id: str):
    cached_mrn_region = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/member_mrn_region")
    return {
        "mrn": cached_mrn_region['member_mrn'],
        "region_code": cached_mrn_region['region_code'],
        "from_date": cached_mrn_region['from_date'],
        "to_date": cached_mrn_region['to_date'],
        "rmrn": cached_mrn_region['rmrn']
    }


def clean_json_response(raw_text: str) -> str:
    """
    Cleans raw LLM JSON responses by removing markdown code fences and stray formatting.
    Handles cases like:
    ```json
    {...}
    ```
    or
    ``` {...} ```
    """
    if not raw_text:
        return ""
    
    text = raw_text.strip()

    # Remove Markdown-style code fences
    if text.startswith("```"):
        text = text.strip("`")  # remove all backticks
        text = text.replace("json", "", 1).strip()  # remove leading "json" label if present
    
    # If the response contains multiple code blocks, take the first JSON-like segment
    if "{" in text and "}" in text:
        start = text.find("{")
        end = text.rfind("}") + 1
        text = text[start:end]
    
    return text.strip()


async def determine_intent_llm(query: str, nuid: str, teamName: str, sessionId: str, assistantName: str) -> str:

    intent_prompt = """
    You are an intent classification assistant.

    Classify the user's query into one of the following intent labels:

    - **retroterm**: Questions about retroactive termination or retro-term requests.
    - **term**: Questions about standard, current, or future terminations.
    - **other**: Anything unrelated to termination or retro-termination.

    Respond with only one label in lowercase: retroterm, term, or other.

    Do not include explanations, punctuation, or extra text.
    """

   
    messages = [
        SystemMessage(content=intent_prompt),
        HumanMessage(content=query)
    ]
    
    try:
        response = await invoke_llm( 
            messages=messages,
            model="gpt-4o-aisvc",
            temperature=0.3,
            max_tokens=16000,
            nuid=nuid,
            teamName=teamName,
            assistantName=assistantName,
            event="case360_termination_determine_intent",
            sessionId=sessionId
        )
        intent = response.strip().lower()

        if intent not in {"retroterm", "term", "other"}:
            return "unknown"
        
        return intent
    
    except Exception as e:
        logging.error(f"Error determining intent for query: {e}", exc_info=True)
        return "unknown"


async def extract_recent_plan(plan_info, nuid: str, teamName: str, sessionId: str, assistantName: str) -> str:

    determine_term_category = f"""
You are a structured data extraction assistant.

Your task is to identify the plan applicable for cancellation (if it exists) from the section labeled **Member Plan Information** below,
and extract its key details: coverage start date, coverage end date and active status.

---

### Output Format
Return the result **only** as a valid JSON object (no extra text, markdown, or commentary) in **exactly** this format:

{{
    "Plan ID": "<plan ID>",
    "Coverage Start Date": "<YYYY-MM-DD or original format>",
    "Coverage End Date": "<YYYY-MM-DD or original format>",
    "Active": "Yes" | "No"
}}

---

### Rules

1. **Plan Selection:**  
   - Select the **most recent active (not pending active) plan** (the one with the latest *Coverage Start Date* or *Coverage End Date*).  
   - If no active plans are found, select the most recent pending active plan.
   - If no active or pending active plans are found, select the most recent inactive plan.
   - If none of the above is found, return the following JSON object 
        {{
            "Plan ID": None,
            "Coverage Start Date": None,
            "Coverage End Date": None,
            "Active": "No"
        }}`.
   - If all plans are cancelled, treat them as inactive and apply the same logic to find the most recent cancelled plan.
   - If multiple active plans share the same recent date, choose the one listed first.

   Note: 
   - Determine plan recency based on the latest coverage start date or end date, using today's date as the reference point. Reference Today's Date = {date.today()}
   - Determine plan status based on the 'PLAN_STATUS' field in the data.

2. **Active Flag:**  
    - Set `"Active": "Yes"` if any of the member's plans is active.
    - Set `"Active": "No"` if member has no active plans.
    - Set `"Active": "Pending"` all plans are inactive but at least one is pending active.

3. **Missing or Unclear Data:**  
   - If a field is not present or cannot be confidently determined, return it as an empty string `""`.

4. **Output Constraint:**  
   - Output **only** the JSON object — no explanations, comments, or extra text.

---

### Member Plan Information:
{plan_info}


---

Today: {date.today()}
"""
    
    messages = [
                SystemMessage(content=determine_term_category),
                HumanMessage(content='Get termination category.')
            ]
    response = await invoke_llm(
        messages,
        model="gpt-4o-aisvc",
        temperature=0.3,
        max_tokens=16000,
        nuid=nuid,
        teamName=teamName,
        assistantName=assistantName,
        event="case360_termination_recent_plan",
        sessionId=sessionId
    )
    return response.strip()


async def intake_module(lob, requestor, term_cat, plan_type, dual_coverage_flag, 
                        dual_coverage_data, services_used, person_rel_to_sub, credit_balance,
                        delinquent, delinquent_date): 

    intake_json = {}
    if dual_coverage_flag == 'true':
        intake_json = {
            "exchange_type": lob,
            "request_source": requestor,
            "term_type": term_cat,
            "plan_type": plan_type,
            "dual_proof_attached": dual_coverage_data,
            "service_used": services_used,
            "person_relation_to_subscriber": person_rel_to_sub,
            "credit_balance": credit_balance,
            "delinquent": delinquent,
            "delinquency_dates": delinquent_date
        }
    else:
        intake_json = {
            "exchange_type": lob,
            "request_source": requestor,
            "term_type": term_cat,
            "plan_type": plan_type,
            "dual_proof_attached": "No dual coverage",
            "service_used": services_used,
            "person_relation_to_subscriber": person_rel_to_sub,
            "credit_balance": credit_balance,
            "delinquent": delinquent,
            "delinquency_dates": delinquent_date
        }

    return intake_json


async def determine_requestor(query, nuid: str, teamName: str, sessionId: str, assistantName: str):
   
    prompt = f"""
    You are a classifier that determines the type of requestor mentioned in the query.

    Categories:
    1. "subscriber" - The query states that the request is from a subscriber or member.
    2. "non_covered_subscriber" - The user is a subscriber but not covered.
    3. "other" - The user does not fit either category or information is insufficient.

    Instructions:
    - Read the user query carefully.
    - Return exactly one of these strings: "subscriber", "non_covered_subscriber", or "other".
    - Do not include explanations or extra text.

    User Query:
    {query}
    """
    messages = [
                SystemMessage(content=prompt),
                HumanMessage(content='Get requestor information.')
            ]
    response = await invoke_llm(
        messages,
        model="gpt-4o-aisvc",
        temperature=0.3,
        max_tokens=16000,
        nuid=nuid,
        teamName=teamName,
        assistantName=assistantName,
        event="case360_termination_requestor",
        sessionId=sessionId
    )
    return response.strip()


async def determine_dual_coverage(plan_info, nuid: str, teamName: str, sessionId: str, assistantName: str):
    determine_dual_cov = f"""
    You are a structured data extraction assistant.

    Your task is to identify **all active** plans from the section labeled **Member Plan Information** below,
    and extract their key details: coverage start date, coverage end date. 
    Also, determine whether the member has **dual (more than 1) OR single active coverage(s)**.

    ---

    ### Output Format
    Return the result **only** as a valid JSON Dict object (no extra text, markdown, or commentary) in **exactly** this format:
    {{
        "coverages": [
            {{
                "Plan ID": "<plan ID>",
                "Coverage Start Date": "<YYYY-MM-DD or original format>",
                "Coverage End Date": "<YYYY-MM-DD or original format>"
            }}
        ],
        "dual_coverage_flag": "True"/"False"
    }}

    ---

    ### Rules

    1. **Plan Selection:**  
    - Select only **active plan(s)**.  

    2. **Dual Coverage Flag:**  
    - If more than 1 active plans are found, set 'dual_coverage_flag': "True".  
    - If only 1 active plan is found, set 'dual_coverage_flag': "False".
    - Do not return duplicates of the same plan.

    3. **Missing or Unclear Data:**  
    - If a field is not present or cannot be confidently determined, return it as an empty string `""`.

    4. **Output Constraint:**  
    - Output **only** the JSON Dict object — no explanations, comments, or extra text.
    - Always respond as if advising a case worker -- never write member-facing letters or notes; provide internal analysis and next-step recommendations only.
    - Keep the response concise and professional, however prioritize brevity over conciseness. Make sure to include all necessary details in the response. 


    ---

    ### Member Plan Information:
    {plan_info}
    """
    
    messages = [
                SystemMessage(content=determine_dual_cov),
                HumanMessage(content='Get dual coverage information.')
            ]
    response = await invoke_llm(
        messages,
        model="gpt-4o-aisvc",
        temperature=0.3,
        max_tokens=16000,
        nuid=nuid,
        teamName=teamName,
        assistantName=assistantName,
        event="case360_termination_dualcovCheck",
        sessionId=sessionId
    )
    return response.strip()




async def get_term_data(member_info_):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await load_mcp_tools(session)
            eligibility_tool = next((t for t in tools if t.name == "term_data"), None)
            if eligibility_tool is None:
                raise RuntimeError("Eligibility tool not found")

            result = await eligibility_tool.ainvoke({"rmrn": member_info_['rmrn']})

    if not result:
        return json.dumps([])  # empty list of JSON strings

    if isinstance(result, dict):
        result = [json.dumps(result)]
    elif isinstance(result, list) and all(isinstance(i, str) for i in result):
        pass  # already list of JSON strings
    elif isinstance(result, list):
        # list of dicts or mixed types: serialize each element individually
        result = [json.dumps(i) for i in result]
    elif isinstance(result, str):
        try:
            json.loads(result)  # validate
            result = [result]  # wrap string JSON in list
        except json.JSONDecodeError:
            raise ValueError("String result is not valid JSON")
    else:
        result = [json.dumps(result)]
    return json.dumps(result)



async def decision_module(intake, term_rules, query, nuid: str, teamName: str, sessionId: str, assistantName: str): 
    prompt = f"""
You are a **Termination Case Guidance Assistant** for **Kaiser Permanente (KP)**.

Your purpose is to **assist a KP case worker** in understanding what information and business rules apply to a termination request — **not** to make a final approval or denial decision.

---

### OBJECTIVE
Using the provided **case context** and **business rules**, do the following:

1. Extract and summarize relevant plan and eligibility details from the case context.  
2. Identify **only the applicable business rules** for request approval and denial both based on the member's plan, coverage, exchange type, term type, delinquency, dual coverage, and other eligibility details.
   - For example:
       - If the coverage is dual, present only dual coverage rules for the relevant exchange type.
       - If term type = 'Retro-Termination', present retro-term rules only.
       - If the member is delinquent, include rules that handle nonpayment.
    Always provide the rules for both denial and approval based on the given information.
3. Clearly flag **any missing or incomplete data** as `"requires verification"`, and explain **what the case worker must check** (e.g., “Confirm delinquency status in FS” or “Verify dual coverage in CHATS”).
4. Provide **guidelines and procedural steps** for the case worker: what to review, confirm, or check in systems to correctly apply each relevant rule.

> **Important:** Do **not** make a final determination (approve/deny). Only provide supporting information, guidance, and action steps.

---

### CASE CONTEXT
Extract and summarize the following data from the Intake Information:

{{
  "exchange_type": "...", 
  "requestor": "...",  
  "term_type": "...",
  "plan_type": "Requires verification: Determine whether the plan type is Regular or Grandfathered",
  "credit_balance": "...", 
  "dual_coverage": "...", 
  "delinquent": "...", 
  "delinquency_dates": "...",
  "dual_coverage_data": "..."
}}

If any fields are missing, mark them as `"requires verification"` and explain **what must be checked**.

---

### ADDITIONAL INSTRUCTIONS
- Only extract and summarize **rules that are directly relevant** to the member's case context.
- Each rule should include:
   - **Conditions** (when the rule applies)
   - **Recommended action / guidance** (what the case worker should do)
   - **System actions or procedural steps** (e.g., FS, TapMem, METRS)
   - **Notes** about what needs verification before applying the rule
- Present the response as a **concise, actionable bulleted list** for the case worker.
- Ensure the response is **clear, structured, and directly addresses the member's case context**.
- Always instruct the case worker to review MCT/CHATS to:
    - Review member call transcript and dates, historical cases,
    - Verify that the request was received from the subscriber/non covered subscriber.

---

### INTAKE INFORMATION
{intake}

### BUSINESS RULES
Here are the KP termination business rules:

```json
{term_rules}
"""

    messages = [
                SystemMessage(content=prompt),
                HumanMessage(content='Get decision module.')
            ]
    response = await invoke_llm(
        messages,
        model="gpt-4o-aisvc",
        temperature=0.3,
        max_tokens=16000,
        nuid=nuid,
        teamName=teamName,
        assistantName=assistantName,
        event="case360_termination_recommendation",
        sessionId=sessionId
    )
    return response.strip()


@mcp.tool()
async def termination_intent_tool(nuid: str, teamName: str, 
                                  sessionId: str, assistantName: str,
                                  query: str, plan_info, 
                                  lob, delinquent, delinquent_date, 
                                  billing_info, credit_balance,
                                  smart_note_id: str = "",
                                  background_id: str = ""):
    """Determine member active status and most recent plan data and route accordingly."""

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
            logging.info("[TERMINATION][BACKGROUND_STATUS][EMIT_SUCCESS] background_id=%s status=%s", background_id, status)
        else:
            logging.warning("[TERMINATION][BACKGROUND_STATUS][EMIT_FAILED] background_id=%s status=%s", background_id, status)

    _emit_workflow_status("Extracting plan and request context...", "PROCESSING")
    
    try:
        try:
            # Call the LLM to get the recent plan
            recent_plan_raw = await extract_recent_plan(plan_info, nuid, teamName, sessionId, assistantName)
            # Clean any code fences or markdown
            cleaned = clean_json_response(recent_plan_raw)
            # Parse to dictionary
            term_plan = json.loads(cleaned)

        except json.JSONDecodeError as e:
            _emit_workflow_status("Failed to parse recent plan response.", "PROCESSING")
            sys.stdout.flush()
            sys.stderr.flush()
            return "Error: Unable to parse plan category from LLM response."
            # return TermIntentOutput(response="Error: Unable to parse plan category from LLM response.")

        active_status = term_plan.get("Active", "").lower()
        # If member is inactive, respond that the termination does not apply. 
        if active_status == "no":
            _emit_workflow_status("No active plan found for member.", "PROCESSING")
            sys.stdout.flush()
            sys.stderr.flush()
            return "Member does not have any active plan. Plan termination does not apply."
        
        # try:
        """Determine member term category."""
        try:
            # Call the LLM to get the term intent
            term_intent = await determine_intent_llm(query, nuid, teamName, sessionId, assistantName)

        except json.JSONDecodeError as e:
            logging.error(f"[TERM INTENT] Could not parse LLM JSON: Error: {e}")
            _emit_workflow_status("Failed to parse termination intent.", "PROCESSING")
            sys.stdout.flush()
            sys.stderr.flush()
            return "Error: Unable to parse term category from LLM response."
            # return TermIntentOutput(response="Error: Unable to parse term category from LLM response.")
        term_flag = term_intent.lower()
        if term_flag == 'retroterm':
            term_category = "Retro-termination"
        elif term_flag == 'term':
            term_category = "Future Termination"
        else:
            term_category = "Unknown"

        _emit_workflow_status("Intent and coverage context identified. Building recommendation...", "PROCESSING")

        """Determine requestor category."""
        try:
            # Call the LLM to get the term intent
            requestor = await determine_requestor(query, nuid, teamName, sessionId, assistantName)

        except json.JSONDecodeError as e:
            logging.error(f"[REQUESTOR] Could not parse LLM JSON: Error: {e}")
            _emit_workflow_status("Failed to parse requestor details.", "PROCESSING")
            sys.stdout.flush()
            sys.stderr.flush()
            return "Error: Unable to parse requestor from LLM response."
            # return TermIntentOutput(response="Error: Unable to parse requestor from LLM response.")
        
        """Determine member dual coverage status and all plan data and route accordingly."""
        try:
            # Call the LLM to get the active coverages 
            cov_raw = await determine_dual_coverage(plan_info, nuid, teamName, sessionId, assistantName)
            # Clean any code fences or markdown
            cleaned = clean_json_response(cov_raw)
            # Parse to dictionary
            data = json.loads(cleaned)
            all_covs = data.get("coverages", [])
            dual_coverage_flag = data.get("dual_coverage_flag", "").lower()

        except json.JSONDecodeError as e:
            logging.error(f"[COVERAGES] Could not parse LLM JSON: Error: {e}")
            _emit_workflow_status("Failed to parse coverage details.", "PROCESSING")
            sys.stdout.flush()
            sys.stderr.flush()
            return "Error: Unable to parse coverages from LLM response."

        extracted_data = []
        for plan_str in plan_info:
            plan_json = json.loads(plan_str)
            
            extracted_data.append({
                "Person Relation to Subscriber": plan_json.get("PERSON_REL_TO_SUBSCRIBER_CODE", "")
            })

        intake = await intake_module(lob=lob, 
                                    requestor=requestor, 
                                    term_cat=term_category, 
                                    plan_type="Recommend case worker to determine plan type (Regular / Grandfathered)", 
                                    dual_coverage_flag=dual_coverage_flag, 
                                    dual_coverage_data=all_covs, 
                                    services_used="Recommend case worker to determine if the member has used any active plan services",
                                    person_rel_to_sub=extracted_data,
                                    credit_balance=credit_balance,
                                    delinquent=delinquent,
                                    delinquent_date=delinquent_date)
        
        
        term_rules = {
                        "member_case_and_call_review": {
                            "system": ["MCT", "CHATS"],
                            "actions": [
                                "Display member call transcript and call dates",
                                "Display member historical cases"
                            ]
                        },

                        "future_term_request": {
                            "off_exchange": {
                                "approved": {
                                    "conditions": [
                                        "Request comes from Subscriber or Non-Covered Subscriber"
                                    ],
                                    "scenarios": {
                                            "subscriber_only": {
                                                "action": "Process termination in FS/TapMem for Subscriber only",
                                                "follow_up": "Enroll remaining members on new account/plan"
                                            },
                                            "subscriber_and_all_members": {
                                                "action": "Process termination in FS/TapMem for entire covered group"
                                            },
                                            "subscriber_only_grandfathered": {
                                                "action": "Terminate all individuals on plan (per ACF)",
                                                "follow_up": "Family must submit new application and select new plan"
                                            }
                                        }
                                    },
                                "denied": {
                                    "conditions": [
                                        "Request received from someone other than Subscriber or Non-Covered Subscriber"
                                    ],
                                    "recommended_action": "Deny request and advise that it must come from Subscriber or Non-Covered Subscriber",
                                    "system_actions": [
                                        "Send Unable to Process - Need More Info letter (MACL5022)"
                                    ]
                                }
                            },

                        "on_exchange": {
                            "approved": {
                                "conditions": [
                                    "Member is delinquent"
                                ],
                                "action": "Honor termination request to paid-through date",
                                "note": "Paid-through date is +1 month for subsidized coverages",
                                "system_actions": [
                                    "Process termination in TapMem and FS",
                                    "Set termination reason as Nonpayment of Premiums"
                                ]
                                }
                            }
                        },

                        "retro_term_request_denied": {
                            "off_exchange": {
                                    "conditions": [
                                    "Retro-term requested with no prior history of same request"
                                    ],
                                    "systems": ["MCT", "CHATS", "EMWS"],
                                    "recommended_action": "Deny retro-term request; set term effective the date request was received",
                                    "communications": [
                                    "Send Denial Letter via RDC",
                                    "Advise member of term date in case response in METRS"
                                    ]
                                },
                            "on_exchange": {
                                "non_discrepant_records": {
                                        "conditions": [
                                            "Member not delinquent",
                                            "Services used",
                                            "No proof of dual coverage",
                                            "No existing file to match request"
                                        ],
                                    "recommended_action": "Deny retro-term request; direct member to contact Exchange",
                                    "communications": [
                                        "Send Denial Letter via RDC",
                                        "Advise Case Manager via METRS to direct member to contact Exchange"
                                    ]
                                }
                            }
                        },

                        "retro_term_request_approved": {
                        "general": {
                            "systems": ["TapMem", "FS"],
                            "recommended_action": "Terminate member with requested effective date; apologize for KP error"
                        },
                        "off_exchange": {
                            "conditions": ["KP error", "System error", "Processing error"],
                            "systems": ["ORMB"],
                            "recommended_action": "Terminate member with requested effective date; apologize for KP error",
                            "follow_up": "If valid credit exists, initiate refund"
                        },
                        "on_exchange": {
                            "discrepant_records": {
                            "verification": "Open Exchange CalHEERS and verify termination date",
                            "approved_condition": "If retro-term date exists in CalHEERS, proceed with retro termination",
                            "systems": ["TapMem", "FS"],
                            "action": "Terminate member using verified retro term date"
                            }
                        }
                        },

                        "dual_coverage_off_exchange": {
                        "system": ["TapMem", "FS"],
                        "actions": [
                            "Verify dual coverage and display coverage dates",
                            "Perform member review steps 1-4"
                        ],
                        "scenarios": {
                            "dual_off_exchange_kp_coverage": {
                            "action": "Terminate member with dates matching new plan effective date"
                            },
                            "off_and_on_dual_kp_coverage": {
                            "prompt": "Member has dual KP coverage (Off-Exchange and On-Exchange). Confirm which plan member wishes to terminate.",
                            "off_exchange_action": "If Off-Exchange is to be terminated, terminate with dates matching new plan effective date",
                            "on_exchange_action": "If On-Exchange is to be terminated, advise member to contact Exchange for cancellation"
                            },
                            "off_exchange_and_non_kp_plan": {
                            "check": "Confirm if proof of dual coverage with non-KP plan is attached",
                            "rules": {
                                "proof_attached_valid": {
                                "action": "Honor or adjust requested term date based on proof validity"
                                },
                                "proof_missing_or_invalid": {
                                "action": "Deny retro-term request",
                                "advice": "Advise member to contact Exchange for plan cancellation"
                                }
                            }
                            }
                        }
                        },

                        "dual_coverage_on_exchange": {
                        "system": ["TapMem", "FS"],
                        "scenarios": {
                            "dual_subsidy_plan_kp": {
                            "action": "Terminate member with dates matching new plan effective date"
                            },
                            "on_exchange_and_non_kp_plan": {
                            "check": "Confirm if proof of dual coverage with non-KP plan is attached",
                            "rules": {
                                "proof_attached_valid": {
                                "action": "Honor or adjust requested term date based on proof validity"
                                },
                                "proof_missing_or_invalid": {
                                "action": "Deny retro-term request",
                                "advice": "Advise member to contact Exchange for plan cancellation"
                                }
                            }
                            }
                        }
                        }
                    }

        
        decision_json = await decision_module(intake=intake, term_rules=term_rules, query=query, 
                                                nuid=nuid, teamName=teamName, 
                                                sessionId=sessionId, assistantName=assistantName)

        _emit_workflow_status("Termination recommendation ready.", "PROCESSING")

        sys.stdout.flush()
        sys.stderr.flush()
        return decision_json

    except:
        _emit_workflow_status("Termination workflow failed.", "PROCESSING")
        sys.stdout.flush()
        sys.stderr.flush()
        return "An error occured when executing termination processing tool."

if __name__ == "__main__":
    logging.info("Starting MCP Server for Termination Helpers...")
    mcp.run(transport="stdio")
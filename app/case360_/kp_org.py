import json
import os
import asyncio
import traceback
from datetime import date, datetime, timedelta
import logging
from fastapi import APIRouter, Header, Form

import sys
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from app.case360_._mcp_base import load_mcp_tools
from app.case360_._llm import invoke_llm, HumanMessage, SystemMessage

from app.case360_._blob_helpers import save_to_blob, load_from_blob

from app.config import Config
global_config = Config()

from typing import Optional
from pydantic import BaseModel

class RequirementResponse(BaseModel):
    response: Optional[str] = None

kporg_router = APIRouter()


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)


# Update server parameters with environment variables
def create_server_params(script_path, data_env=None):
    # Set up environment for child processes
    env = os.environ.copy()
    if data_env is not None and str(data_env).strip():
        env["DATA_ENV"] = str(data_env).strip()
    else:
        env.pop("DATA_ENV", None)
    # Add project root to PYTHONPATH to ensure imports work in subprocess
    env["PYTHONPATH"] = base_dir
    python_cmd = env.get("PYTHON_EXECUTABLE") or sys.executable or "python3"
    
    # Pass all environment variables to subprocess
    return StdioServerParameters(
        command=python_cmd,
        args=[script_path],
        env=env 
    )


def _infer_data_env_from_payload(query_data: dict) -> Optional[str]:
    """Allow DATA_ENV=perf only in dev runtime; otherwise use default routing."""
    current_env = (getattr(global_config, "ENV", "") or "").strip().lower()
    if current_env != "dev":
        return None

    raw_value = query_data.get("DATA_ENV")
    if not isinstance(raw_value, str):
        return None

    if raw_value.strip().lower() == "perf":
        return "perf"

    return None


# Script paths for server parameters
base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
mrn_region_server_path = os.path.join(base_dir,"app/case360_/_mrn_region.py")
eligibility_server_path =  os.path.join(base_dir, "app/case360_/_eligibility.py")
billing_server_path =  os.path.join(base_dir, "app/case360_/_billing.py")
premium_server_path = os.path.join(base_dir, "app/case360_/_premium.py")
refund_helpers_server_path = os.path.join(base_dir, "app/case360_/refund_api.py")
billing_helpers_server_path = os.path.join(base_dir, "app/case360_/billing_api.py")
reinstatement_helpers_server_path = os.path.join(base_dir, "app/case360_/reinstatement_api.py")
term_server_path =  os.path.join(base_dir, "app/case360_/termination_api.py")


mrn_region_server_params = create_server_params(mrn_region_server_path)
premium_server_params = create_server_params(premium_server_path)
billing_server_params = create_server_params(billing_server_path) 
eligibility_server_params = create_server_params(eligibility_server_path)
refund_helpers_server_params = create_server_params(refund_helpers_server_path)
billing_helpers_server_params = create_server_params(billing_helpers_server_path)
reinstatement_helpers_server_params = create_server_params(reinstatement_helpers_server_path)
term_server_params = create_server_params(term_server_path)

    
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


async def determine_intent_llm(query: str) -> str:
    intent_prompt = """
    You are an intent classification assistant.

    Classify the user's query into one of the following intent labels:

    - eligibility: For questions about member enrollment or eligibility or plan information.
    - billing: For questions about billing statements, credit balances, or negative amounts due.
    - other: For any queries not related to the above categories.

    Respond with only one label in lowercase: eligibility, billing, or other.

    Do not include explanations, punctuation, or extra text.
    """

   
    messages = [
        SystemMessage(content=intent_prompt),
        HumanMessage(content=query)
    ]
    try:
        response = await invoke_llm.ainvoke(messages)
        intent = response.content.strip().lower()

        if intent not in {"eligibility", "billing", "other"}:
            logging.warning(f"Unexpected intent label received: '{intent}' for query: '{query}'")
            return "unknown"
        return intent
    except Exception as e:
        logging.error(f"Error determining intent for query: '{query}' — {e}", exc_info=True)
        return "unknown"



@kporg_router.post("/kporg_route", response_model=RequirementResponse)
async def router(query: str = Form(...), authorization: str = Header(None), smart_note_id: str = Form(...)):
    query_data = json.loads(query)
    data_env = _infer_data_env_from_payload(query_data)

    mrn_region_server_params = create_server_params(mrn_region_server_path, data_env=data_env)
    premium_server_params = create_server_params(premium_server_path, data_env=data_env)
    billing_server_params = create_server_params(billing_server_path, data_env=data_env)
    eligibility_server_params = create_server_params(eligibility_server_path, data_env=data_env)
    refund_helpers_server_params = create_server_params(refund_helpers_server_path, data_env=data_env)
    billing_helpers_server_params = create_server_params(billing_helpers_server_path, data_env=data_env)
    reinstatement_helpers_server_params = create_server_params(reinstatement_helpers_server_path, data_env=data_env)
    term_server_params = create_server_params(term_server_path, data_env=data_env)

    user_id = query_data.get('nuid', '')
    user_query = query_data.get('query', '')
    normalized_query = user_query.lower()

    try:

        # Logic for routing to _mrn_region MCP server
        if any (keyword in normalized_query for keyword in ["mrn", "region code"]):
            async with stdio_client(mrn_region_server_params) as (read_r, write_r):
                    async with ClientSession(read_r, write_r) as mrn_region_session:
                        await asyncio.gather(mrn_region_session.initialize())
                        mrn_region_tools = await load_mcp_tools(mrn_region_session)
                        mrn_region_tool = next((t for t in mrn_region_tools if t.name == "mrn_region_tool"), None)
                        if not mrn_region_tool:
                            return RequirementResponse(response="MRN Region tool not found.")
                        mrn_region_task = mrn_region_tool.ainvoke({"nuid": user_id, "query": user_query})
                        mrn_region_todate_fromdate_result = await asyncio.gather(mrn_region_task)
            
            # Sri made changes - Pass smart_note_id to blob storage
            save_to_blob(user_id, smart_note_id, mrn_region_todate_fromdate_result, blob_prefix="case360_smartnote_memory/member_mrn_region")
        
        # Determine query intent to route specific case type 
        intent = await determine_intent_llm(normalized_query)

        if intent == "eligibility":

            # Sri made changes - Pass smart_note_id for hierarchical blob storage
            cached_mrn_region = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/member_mrn_region")
            mrn, region_code, toDate, fromDate, rmrn  = extract_mrn_region(cached_mrn_region)

            logging.info(f"[KP_ORG] Fetching eligibility data.")

            async with stdio_client(eligibility_server_params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await load_mcp_tools(session)
                    
                    # Load the eligibility tool
                    eligibility_tool = next((t for t in tools if t.name == "eligibility_workflow_tool"), None)
                    if not eligibility_tool:
                        return RequirementResponse(response="Eligibility workflow tool not found.")

                    # Invoke eligibility tool
                    eligibility_task = eligibility_tool.ainvoke({
                        "nuid": user_id,
                        "query": user_query,
                        "mrn": rmrn,
                        "region_code": region_code
                    })

                    try:
                        # gather returns a list with a single result
                        raw_result = (await asyncio.gather(eligibility_task))[0]

                        if isinstance(raw_result, list) and len(raw_result) > 0:
                            outer_str = raw_result[0]
                        else:
                            outer_str = raw_result

                        inner_json_strings = json.loads(outer_str)

                        plans = []
                        for item in inner_json_strings:
                            try:
                                plan_dict = json.loads(item)
                                plans.append(plan_dict)
                            except json.JSONDecodeError as e:
                                logging.warning(f"Failed to parse plan item: {item}, error: {e}")

                        prompt = f"""
            You are a virtual assistant for Kaiser Health Plan subscribers. 
            
            Your role is to answer subscriber questions about their eligibility, coverage, and benefits. Use only the plan data provided below to answer questions.

            Instructions:
            1. Answer based on the provided plan data. Do not guess.
            2. If information is missing or unclear, politely tell the subscriber that the information is not available and suggest contacting customer service.
            3. Use clear, simple language suitable for a general audience.
            4. Do not give medical advice or personal recommendations. Only discuss plan eligibility, coverage, or administrative details.
            5. Keep answers professional, friendly, and concise.

            Plan Data:
            {json.dumps(plans, indent=2)}

            Remember, always refer to this plan data when answering subscriber questions.

            Make sure to directly answer user query: {user_query}

            Make sure to tailor the tone as a direct response to the plan subscriber.

            For questions related to current status or coverage periods, use today's date as ({date.today()})
            """

                        response = await invoke_llm.ainvoke(prompt)
                        eligibility_result_text = response.content.strip()

                    except Exception as e:
                        logging.error("Error while running eligibility task:", exc_info=True)
                        return RequirementResponse(response="An error occurred while processing eligibility information.")


            # Save plan details to Blob Storage
            save_to_blob(user_id,smart_note_id,eligibility_result_text, blob_prefix="case360_smartnote_memory/eligibility_plan_cache")
            return RequirementResponse(response=eligibility_result_text)

        elif intent == "billing":
            cached_mrn_region = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/member_mrn_region")
            mrn, region_code, toDate, fromDate, rmrn  = extract_mrn_region(cached_mrn_region)

            logging.info(f"[KP_ORG] Fetching billing data")

            async with stdio_client(billing_server_params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await load_mcp_tools(session)
                    
                    # Load the billing tool
                    billing_tool = next((t for t in tools if t.name == "billing_workflow_tool"), None)
                    if not billing_tool:
                        return RequirementResponse(response="Billing workflow tool not found.")

                    if region_code in ["NCR", "SCR"]:
                        billing_task = billing_tool.ainvoke({"nuid": user_id, "query": user_query, "mrn": rmrn, "region_code": region_code, "toDate": toDate, "fromDate": fromDate, "older_than_three_years": "False"})
                    else:
                        billing_task = billing_tool.ainvoke({"nuid": user_id, "query": user_query, "mrn": mrn, "region_code": region_code, "toDate": toDate, "fromDate": fromDate, "older_than_three_years": "False"})

                    try:
                        billing_result = await asyncio.gather(billing_task)
                    except Exception as e:
                        print("Error while running billing tasks:", str(e))
                        traceback.print_exc()
                        billing_result = "No Billing data found!"
                    try:
                        prompt = f"""
                You are a virtual assistant for Kaiser Health Plan subscribers. 
                
                Your role is to answer subscriber questions about billed amount, credit balance, invoices, payments, adjustments etc. Use only the billing account data provided below to answer questions.

                Instructions:
                1. Answer based on the provided billing accounts data. Do not guess.
                2. If information is missing or unclear, politely tell the subscriber that the information is not available and suggest contacting customer service.
                3. Use clear, simple language suitable for a general audience.
                4. Do not give medical advice or personal recommendations. Only discuss billing account details.
                5. Keep answers professional, friendly, and concise.

                Plan Data:
                {json.dumps(billing_result, indent=2)}

                Remember, always refer to this billing accounts data when answering subscriber questions.

                Make sure to directly answer user query: {user_query}

                Make sure to tailor the tone as a direct response to the plan subscriber.

                For questions related to latest of current balances, invoices/bills, payments, adjustments etc., use today's date as ({date.today()})
                """
                        
                        response = await invoke_llm.ainvoke(prompt)
                        billing_result_text = response.content.strip()

                    except Exception as e:
                        logging.error("Error while running billing task:", exc_info=True)
                        return RequirementResponse(response="An error occurred while processing billing information.")


                    # Save plan details to Blob Storage
            # Sri made changes - Pass smart_note_id to blob storage
            save_to_blob(user_id, smart_note_id, billing_result_text, blob_prefix="case360_smartnote_memory/billing_plan_cache")
            return RequirementResponse(response=billing_result_text)
        elif intent == "other":
            return RequirementResponse(response="Sorry, I cannout answer your question. Seems like the membership agent was invoked but your question does not seem to be membership related.")
    except:
        logging.error("Error while running membeship task:", exc_info=True)
        return RequirementResponse(response="An error occurred while processing your request.")
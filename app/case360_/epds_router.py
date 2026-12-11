import asyncio
import json
import os
import re
import uuid
from typing import Optional, Any

from fastapi import APIRouter, Header, Form
from mcp import StdioServerParameters
from app.case360_._blob_helpers import load_from_blob, save_to_blob
from app.case360_.schemas import RequirementResponse
from app.case360_.router_common import infer_data_env_from_payload, emit_background_status, _fast_path_intent, _invoke_mcp_tool
from app.case360_._llm import invoke_llm, SystemMessage, HumanMessage
from app.case360_.stats import post_app_event
from app.case360_.chatlogger import log_epds_chat_entry

import sys
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr
)

epds_router = APIRouter()


def _mask_numeric_segment(match: re.Match[str]) -> str:
    digits = match.group(0)
    if len(digits) <= 2:
        return digits
    if len(digits) <= 4:
        return f"{digits[0]}{'*' * (len(digits) - 2)}{digits[-1]}"
    return f"{digits[:2]}{'*' * (len(digits) - 4)}{digits[-2:]}"


def _obfuscate_for_log(value: Any) -> Any:
    if isinstance(value, str):
        return re.sub(r"\d+", _mask_numeric_segment, value)
    if isinstance(value, list):
        return [_obfuscate_for_log(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_obfuscate_for_log(item) for item in value)
    return value


def _normalize_subscriber_mrn_for_premium(region_code: Any, subscriber_mrn: Any) -> Any:
    if not isinstance(subscriber_mrn, str):
        return subscriber_mrn
    if region_code == "NCR" and subscriber_mrn.startswith("11"):
        return subscriber_mrn[2:]
    if region_code == "SCR" and subscriber_mrn.startswith("00"):
        return subscriber_mrn[2:]
    return subscriber_mrn

def _to_retrievable_result_string(request_payload: dict[str, Any], result: Any) -> str:
    """Return a JSON string that keeps request fields and result together."""
    out = {
        "exchange_subscriber_id": request_payload.get("exchange_subscriber_id", ""),
        "policy_id": request_payload.get("policy_id", ""),
        "exchange": request_payload.get("exchange", ""),
        "coverage_year": request_payload.get("coverage_year", []),
        "start_file_receive_date": request_payload.get("start_file_receive_date", ""),
        "end_file_receive_date": request_payload.get("end_file_receive_date", ""),
        "file_types": request_payload.get("file_types", []),
        "result": result,
    }
    try:
        return json.dumps(out)
    except TypeError:
        out["result"] = str(result)
        return json.dumps(out)

def _build_epds_request_payload(
    background_id: Any,
    exchange_subscriber_id: Any,
    policy_id: Any,
    exchange: Any,
    coverage_year: Any,
    start_file_receive_date: Any,
    end_file_receive_date: Any,
    file_types: Any,
) -> dict[str, Any]:
    """Build a normalized EPDS request payload used for tool calls and cache matching."""
    return {
        "background_id": background_id,
        "exchange_subscriber_id": exchange_subscriber_id,
        "policy_id": policy_id,
        "exchange": exchange,
        "coverage_year": coverage_year,
        "start_file_receive_date": start_file_receive_date,
        "end_file_receive_date": end_file_receive_date,
        "file_types": file_types,
    }


async def _fetch_epds_financial_data(
    background_id: str,
    epds_server_params: StdioServerParameters,
    exchange_subscriber_id: Any,
    policy_id: Any,
    exchange: Any,
    coverage_year: Any,
    start_file_receive_date: Any,
    end_file_receive_date: Any,
    file_types: Any,
) -> tuple[Any, str]:
    """Fetch EPDS financial data and return raw + retrievable cache string."""
    finance_request_payload = _build_epds_request_payload(
        background_id,
        exchange_subscriber_id,
        policy_id,
        exchange,
        coverage_year,
        start_file_receive_date,
        end_file_receive_date,
        file_types,
    )

    finance_raw_result = await _invoke_mcp_tool(
        epds_server_params,
        "epds_financials_sql_tool",
        finance_request_payload,
    )

    cache_value = _to_retrievable_result_string(finance_request_payload, finance_raw_result)
    return finance_raw_result, cache_value

def _emit_background_status(background_id: str, smart_note_id: str, user_id: str, 
                            assistantName: str, teamName: str, sessionId: str,
                            message: str, status: str = "PROCESSING"):
    """Emit background status updates for async tracking."""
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


def _build_epds_response_payload(
    *,
    data_env: str,
    smart_note_id: str,
    sessionId: str,
    background_id: str,
    user_id: str,
    filter_value: str,
    exchange_subscriber_id: Any,
    policy_id: Any,
    exchange: Any,
    coverage_year: Any,
    start_file_receive_date: Any,
    end_file_receive_date: Any,
    file_types: Any,
    query_text: str,
    epds_result: Any,
    financial_result: Any = None,
) -> dict[str, Any]:
    payload = {
        "status": "ok",
        "router": "epds",
        "method": "POST",
        "data_env": data_env,
        "smart_note_id": smart_note_id,
        "sessionId": sessionId,
        "background_id": background_id,
        "nuid": user_id,
        "filter": filter_value,
        "exchangeSubscriberId": exchange_subscriber_id,
        "policyId": policy_id,
        "exchange": exchange,
        "coverageYear": coverage_year,
        "startFileReceiveDate": start_file_receive_date,
        "endFileReceiveDate": end_file_receive_date,
        "fileTypes": file_types,
        "queryText": query_text,
        "epds_result": epds_result,
    }
    if financial_result is not None:
        payload["financial_result"] = financial_result
    return payload

def create_server_params(script_path, data_env=None):
    env = os.environ.copy()

    # keep existing PYTHONPATH, prepend project base_dir
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{base_dir}{os.pathsep}{existing_pp}" if existing_pp else base_dir

    if data_env is not None and str(data_env).strip():
        env["DATA_ENV"] = str(data_env).strip()
    else:
        env.pop("DATA_ENV", None)

    python_cmd = env.get("PYTHON_EXECUTABLE") or sys.executable or "python3"
    return StdioServerParameters(command=python_cmd, args=[script_path], env=env)

# Script paths for server parameters
base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
epds_server_path =  os.path.join(base_dir, "app/case360_/epds_api.py")
premium_server_path = os.path.join(base_dir, "app/case360_/_premium.py")
premium_server_params = create_server_params(premium_server_path)

def extract_epds_inputs(data: dict[str, Any]) -> dict[str, Any]:
    criteria = data.get("criteria", {}) or {}
    return {
        "nuid": data.get("nuid", ""),
        "filter": data.get("filter", "latest"),
        "exchangeSubscriberId": criteria.get("exchangeSubscriberId", ""),
        "policyId": criteria.get("policyId", ""),
        "exchange": criteria.get("exchange", ""),
        "coverageYear": criteria.get("coverageYear", []),
        "startFileReceiveDate": criteria.get("startFileReceiveDate", ""),
        "endFileReceiveDate": criteria.get("endFileReceiveDate", ""),
        "fileTypes": criteria.get("fileTypes", []),
        "queryText": data.get("queryText", ""),
    }


async def determine_intent_llm(query: str, user_id: str, teamName: str, sessionId: str, assistantName: str) -> str:

    fast_path_intent = _fast_path_intent(query)
    if fast_path_intent:
        logging.info(f"Intent (fast-path): {fast_path_intent}")
        return fast_path_intent

    intent_prompt = """
    You are an intent classification assistant for EPDS.
     
    Task:
    Classify the user's query into exactly one of these labels:
    - epds_file
    - demographics
    - finance
    - compare

    Label definitions:
    - epds_file: file lookup, file details, file status, file retrieval requests.
    - demographics: member/person demographic details.questions about demograph, demographics, or epds demographs
    - finance: financial details - requests or questions about finance, financial or epds financial.
    - compare: requests to compare EPDS finance data with another source (for example tapmem).
       
    Output rules:
    - Return only one exact label token from the list above.
    - Lowercase only.
    - No quotes, punctuation, JSON, or explanation.
    - If ambiguous, choose the most relevant single label.

    Examples:
    - "Retrieve EPDS file details for policy 9999" -> epds file
    - "Show demographics for this subscriber" -> demographics
    - "Get financial data for this member" -> finance
    - "Compare EPDS finance with tapmem" -> compare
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
            max_tokens=16,
            nuid=user_id,
            teamName=teamName,
            assistantName=assistantName,
            event="intent_classification",
            sessionId=sessionId
        )
        intent = response.strip().lower()


        if intent not in {"epds_file", "demographics", "finance", "compare"}:
            logging.warning(f"Unexpected intent label received: '{intent}''")
            return "unknown"
        
        logging.info(f"\nIntent: {intent}")
        return intent
    
    except Exception as e:
        logging.error(f"Error determining intent for query: {e}", exc_info=True)
        return "unknown"

@epds_router.get("/epds/route", response_model=RequirementResponse)
async def epds_health():    
    return RequirementResponse(response='{"status": "ok", "router": "epds"}')

@epds_router.post("/epds/route", response_model=RequirementResponse)
async def epds_route_post(query: str = Form(...), 
                 authorization: str = Header(None), 
                 smart_note_id: str = Form(...), 
                 teamName: str = Form(...), 
                 sessionId: str = Form(...),
                 assistantName: str = Form(...),
                 smart_note_create_dt: str = Form(...),
                 background_id: Optional[str] = Form(None),
                 user_name: Optional[str] = Form(None)):
    audit_context = {}
    status = "ERROR"
    try:
        result = await _process_epds_route_post(
            audit_context=audit_context, query=query, authorization=authorization,
            smart_note_id=smart_note_id, teamName=teamName, sessionId=sessionId,
            assistantName=assistantName, smart_note_create_dt=smart_note_create_dt,
            background_id=background_id, user_name=user_name,
        )
        if json.loads(result.response).get("status") == "ok":
            status = "COMPLETE"
        return result
    finally:
        if audit_context:
            try:
                await asyncio.to_thread(
                    log_epds_chat_entry,
                    user_id=audit_context.get("nuid", ""),
                    user_name=user_name or "",
                    smart_note_id=smart_note_id,
                    smart_note_create_dt=smart_note_create_dt,
                    session_id=sessionId,
                    background_id=audit_context.get("background_id", ""),
                    exchange_subscriber_id=audit_context.get("exchangeSubscriberId", ""),
                    policy_id=audit_context.get("policyId", ""),
                    exchange=audit_context.get("exchange", ""),
                    coverage_year=audit_context.get("coverageYear", []),
                    query_text=audit_context.get("queryText", ""),
                    intent=audit_context.get("intent", "unknown"),
                    status=status,
                )
            except Exception:
                logging.error("[EPDS LOGGER] Unable to record request", exc_info=True)


async def _process_epds_route_post(
    *, audit_context: dict, query: str, authorization: Optional[str],
    smart_note_id: str, teamName: str, sessionId: str, assistantName: str,
    smart_note_create_dt: str, background_id: Optional[str], user_name: Optional[str],
):
    user_id = ""

    if not os.path.exists(epds_server_path):
        return RequirementResponse(response=json.dumps({
            "status": "error",
            "message": f"EPDS server script not found: {epds_server_path}"
        }))
    
    # background_id is provided by the frontend (BackgroundJob document 'id' field).
    # Fall back to a generated value only if the frontend did not send one.
    if not background_id:
        logging.info("No background_id provided in request. Generating a new one.")
        background_id = f"{smart_note_id}-{uuid.uuid4().hex[:8]}"

    try:
        query_data = json.loads(query)
        epds_inputs = extract_epds_inputs(query_data)  # <-- call shared extractor
        audit_context.update(epds_inputs)
        audit_context["background_id"] = background_id

        data_env = infer_data_env_from_payload(query_data)
        epds_server_params = create_server_params(epds_server_path, data_env=data_env)
        
        user_id = epds_inputs.get("nuid", "")
        filter_value = epds_inputs.get("filter", "latest")
        exchange_subscriber_id = epds_inputs.get("exchangeSubscriberId", "")
        policy_id = epds_inputs.get("policyId", "")
        exchange = epds_inputs.get("exchange", "")
        coverage_year = epds_inputs.get("coverageYear", [])
        start_file_receive_date = epds_inputs.get("startFileReceiveDate", "")
        end_file_receive_date = epds_inputs.get("endFileReceiveDate", "")
        file_types = epds_inputs.get("fileTypes", [])
        query_text = epds_inputs.get("queryText", "")

        intent = await determine_intent_llm(
                query_text, user_id, teamName, sessionId, assistantName
    )
    except json.JSONDecodeError:
        return RequirementResponse(response=json.dumps({
            "status": "error",
            "message": "Invalid JSON in form-data field 'query'"
        }))
    except Exception as e:
        logging.error("[EPDS][ROUTER] Preprocessing failed", exc_info=True)
        return RequirementResponse(response=json.dumps({
            "status": "error",
            "message": f"{type(e).__name__}: {str(e)}"
        }))

    logging.info(
        "[EPDS] background_id=%s nuid=%s filter=%s exchangeSubscriberId=%s policyId=%s exchange=%s coverageYear=%s start=%s end=%s fileTypes=%s",
        background_id,
        _obfuscate_for_log(user_id),
        _obfuscate_for_log(filter_value),
        _obfuscate_for_log(exchange_subscriber_id),
        _obfuscate_for_log(policy_id),
        exchange,
        coverage_year,
        start_file_receive_date,
        end_file_receive_date,
        file_types,
    )

    if intent == "unknown":
        logging.warning("Intent classification returned 'unknown'. Defaulting to 'epds file'.")
        intent = "epds_file"  

    audit_context["intent"] = intent

    if intent == "epds_file":
        try: 
            await post_app_event(variant="epds_file", nuid=user_id, teamName=teamName, assistantName=assistantName)
            _emit_background_status(
                background_id, smart_note_id, user_id, assistantName, teamName, sessionId,
                "Looking up EPDS information...",
                "PROCESSING",
            )

            logging.info("[EPDS_FILE] background_id=%s for epds file invocation", background_id)
            result = await _invoke_mcp_tool(
                epds_server_params,
                "epds_base_sql_tool",
                {
                    "background_id": background_id,
                    "exchange_subscriber_id": exchange_subscriber_id,
                    "policy_id": policy_id,
                    "exchange": exchange,
                    "coverage_year": coverage_year,
                    "start_file_receive_date": start_file_receive_date,
                    "end_file_receive_date": end_file_receive_date,
                    "file_types": file_types,
                },
            )
            logging.info("[EPDS_FILE] background_id=%s for epds file lookup returned %s chars", background_id, len(result))
        except Exception as e:
            logging.error("[EPDS][ROUTER] MCP call failed", exc_info=True)
            if "epds_base_sql_tool not found" in str(e):
                _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS epds_base_sql_tool not found.", "ERROR")
            _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS lookup failed.", "ERROR")
            return RequirementResponse(response=json.dumps({
                "status": "error",
                "message": f"{type(e).__name__}: {str(e)}"
            }))
        
        _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS lookup complete.", "COMPLETE")

        response_payload = _build_epds_response_payload(
            data_env=data_env,
            smart_note_id=smart_note_id,
            sessionId=sessionId,
            background_id=background_id,
            user_id=user_id,
            filter_value=filter_value,
            exchange_subscriber_id=exchange_subscriber_id,
            policy_id=policy_id,
            exchange=exchange,
            coverage_year=coverage_year,
            start_file_receive_date=start_file_receive_date,
            end_file_receive_date=end_file_receive_date,
            file_types=file_types,
            query_text=query_text,
            epds_result=result,
        )
        return RequirementResponse(response=json.dumps(response_payload))   
        
    elif intent == "demographics":
        try: 
            await post_app_event(variant="epds demographics", nuid=user_id, teamName=teamName, assistantName=assistantName) 

            _emit_background_status(
                    background_id, smart_note_id, user_id, assistantName, teamName, sessionId,
                    "Looking up demographics information...",
                    "PROCESSING",
                )      

            logging.info("[EPDS_DEMOGRAPHICS] background_id=%s for epds demographics invocation", background_id)
            result = await _invoke_mcp_tool(
                epds_server_params,
                "epds_demographics_sql_tool",
                {
                    "background_id": background_id,
                    "exchange_subscriber_id": exchange_subscriber_id,
                    "policy_id": policy_id,
                    "exchange": exchange,
                    "coverage_year": coverage_year,
                    "start_file_receive_date": start_file_receive_date,
                    "end_file_receive_date": end_file_receive_date,
                    "file_types": file_types,
                },
            )
            logging.info("[EPDS_DEMOGRAPHICS] background_id=%s for epds demographics lookup returned %s chars", background_id, len(result))
        except Exception as e:
                logging.error("[EPDS][ROUTER] MCP call failed", exc_info=True)
                if "epds_demographics_sql_tool not found" in str(e):
                    _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS epds_demographics_sql_tool not found.", "ERROR")
                _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS demographics failed.", "ERROR")
                return RequirementResponse(response=json.dumps({
                    "status": "error",
                    "message": f"{type(e).__name__}: {str(e)}"
                }))
            
        _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS demographics complete.", "COMPLETE")

        response_payload = _build_epds_response_payload(
            data_env=data_env,
            smart_note_id=smart_note_id,
            sessionId=sessionId,
            background_id=background_id,
            user_id=user_id,
            filter_value=filter_value,
            exchange_subscriber_id=exchange_subscriber_id,
            policy_id=policy_id,
            exchange=exchange,
            coverage_year=coverage_year,
            start_file_receive_date=start_file_receive_date,
            end_file_receive_date=end_file_receive_date,
            file_types=file_types,
            query_text=query_text,
            epds_result=result,
        )
        return RequirementResponse(response=json.dumps(response_payload))   
                
            
    elif intent == 'finance':
        try: 
            await post_app_event(variant="epds financial", nuid=user_id, teamName=teamName, assistantName=assistantName)       
            _emit_background_status(
                    background_id, smart_note_id, user_id, assistantName, teamName, sessionId,
                    "Looking up financials ...",
                    "PROCESSING",
                )        

            logging.info("[EPDS_FINANCE] background_id=%s for epds financial lookup", background_id)            
            finance_raw_result, result = await _fetch_epds_financial_data(
                background_id,
                epds_server_params,
                exchange_subscriber_id,
                policy_id,
                exchange,
                coverage_year,
                start_file_receive_date,
                end_file_receive_date,
                file_types,
            )
            logging.info("[EPDS_FINANCE] background_id=%s for epds financial lookup result returned %s chars", background_id, len(result))
            logging.info("[EPDS_FINANCE] background_id=%s for epds financial lookup financial raw result returned %s chars", background_id, len(finance_raw_result))
        except Exception as e:
                logging.error("[EPDS][ROUTER] MCP call failed", exc_info=True)
                if "epds_financials_sql_tool not found" in str(e):
                    _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS epds_financials_sql_tool not found.", "ERROR")
                _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS financials failed.", "ERROR")
                return RequirementResponse(response=json.dumps({
                    "status": "error",
                    "message": f"{type(e).__name__}: {str(e)}"
                }))

        _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "Save EPDS financials.", "SAVE")
        await asyncio.to_thread(
            save_to_blob,
            user_id,
            smart_note_id,
            result,
            blob_prefix="case360_smartnote_memory/epds_financial_cache",
        )
            
        _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS financials complete.", "COMPLETE")

        response_payload = _build_epds_response_payload(
            data_env=data_env,
            smart_note_id=smart_note_id,
            sessionId=sessionId,
            background_id=background_id,
            user_id=user_id,
            filter_value=filter_value,
            exchange_subscriber_id=exchange_subscriber_id,
            policy_id=policy_id,
            exchange=exchange,
            coverage_year=coverage_year,
            start_file_receive_date=start_file_receive_date,
            end_file_receive_date=end_file_receive_date,
            file_types=file_types,
            query_text=query_text,
            epds_result=finance_raw_result,
        )
        return RequirementResponse(response=json.dumps(response_payload))   
                
            
    elif intent == 'compare':

        try: 

            _emit_background_status(
                background_id, smart_note_id, user_id, assistantName, teamName, sessionId,
                "Comparing financials ...",
                "PROCESSING",
            )   

            epds_financial_result, cached_mrn_region = await asyncio.gather(
                asyncio.to_thread(
                    load_from_blob, user_id, smart_note_id,
                    "case360_smartnote_memory/epds_financial_cache"
                ),
                asyncio.to_thread(
                    load_from_blob,
                    user_id=user_id,
                    smart_note_id=smart_note_id,
                    blob_prefix="case360_smartnote_memory/member_mrn_region",
                ),
            )

            compare_request_payload = _build_epds_request_payload(
                background_id,
                exchange_subscriber_id,
                policy_id,
                exchange,
                coverage_year,
                start_file_receive_date,
                end_file_receive_date,
                file_types,
            )

            epds_financial_data = "### EPDS financials\n\nNo data available"
            should_fetch_financial_data = True
            if epds_financial_result:
                try:
                    financial_cache_obj = (
                        json.loads(epds_financial_result)
                        if isinstance(epds_financial_result, str)
                        else epds_financial_result
                    )
                    if isinstance(financial_cache_obj, dict):
                        cached_payload = _build_epds_request_payload(
                            background_id,
                            financial_cache_obj.get("exchange_subscriber_id", ""),
                            financial_cache_obj.get("policy_id", ""),
                            financial_cache_obj.get("exchange", ""),
                            financial_cache_obj.get("coverage_year", []),
                            financial_cache_obj.get("start_file_receive_date", ""),
                            financial_cache_obj.get("end_file_receive_date", ""),
                            financial_cache_obj.get("file_types", []),
                        )
                        if cached_payload == compare_request_payload:
                            epds_financial_data = financial_cache_obj.get("result")
                            should_fetch_financial_data = False
                            logging.info("[EPDS_COMPARE] background_id=%s Financial cache payload matched current request payload.", background_id)
                        else:
                            logging.info("[EPDS_COMPARE] background_id=%s Financial cache payload mismatch with current request payload. Fetching fresh EPDS financial data.", background_id)
                    else:
                        logging.info("[EPDS_COMPARE] background_id=%s Financial cache payload is not a dict. Fetching fresh EPDS financial data.", background_id)
                except Exception as e:
                    logging.warning("[EPDS_COMPARE] background_id=%s Unable to parse epds financial cache for payload matching: %s", background_id, e)
            else:
                logging.info("[EPDS_COMPARE] background_id=%s No EPDS financial cache found for this request.", background_id)

            if should_fetch_financial_data:
                try: 
                    await post_app_event(variant="epds compare financial", nuid=user_id, teamName=teamName, assistantName=assistantName)       
                    _emit_background_status(
                            background_id, smart_note_id, user_id, assistantName, teamName, sessionId,
                            "Looking up EPDS Compare financials ...",
                            "PROCESSING",
                        )        
                    
                    finance_raw_result, result = await _fetch_epds_financial_data(
                        background_id,
                        epds_server_params,
                        exchange_subscriber_id,
                        policy_id,
                        exchange,
                        coverage_year,
                        start_file_receive_date,
                        end_file_receive_date,
                        file_types,
                    )
                    epds_financial_data = finance_raw_result
                except Exception as e:
                        logging.error("[EPDS][ROUTER] MCP call failed", exc_info=True)
                        if "epds_financials_sql_tool not found" in str(e):
                            _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS Compare financials epds_financials_sql_tool not found.", "ERROR")
                        _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS Compare financials failed.", "ERROR")
                        return RequirementResponse(response=json.dumps({
                            "status": "error",
                            "message": f"{type(e).__name__}: {str(e)}"
                        }))                
            
            await post_app_event(variant="epds compare workflow", nuid=user_id, teamName=teamName, assistantName=assistantName)       
            _emit_background_status(
                    background_id, smart_note_id, user_id, assistantName, teamName, sessionId,
                    "Looking up EPDS compare financials with Tapmem ...",
                    "PROCESSING",
                ) 
            
            # Sample values for testing:
            # user_id = 'H094087',
            # smart_note_id = 'd753fd11-ba1f-4a6f-b9cf-0fd45791922f',
            # result = {'member_mrn': '1511175', 'region_code': 'GEO', 'to_date': '2026-08-02', 'from_date': '2025-08-02', 'rmrn': 'GEO1511175'}

            if cached_mrn_region:
                logging.info("EPDS-COMPARE background_id=%s MRN, Region loaded from blob\n", background_id)
                cached_mrn = cached_mrn_region['member_mrn']
                cached_region_code = cached_mrn_region['region_code']
            else:
                logging.info("EPDS-COMPARE background_id=%s MRN, Region NOT found in blob, proceeding to lookup\n", background_id)
                cached_mrn = None
                cached_region_code = None

            # Find MRN using subscriber exchange ID or policy exchange ID with region code
            epds_region_code = None
            epds_subscriber_mrn = None
            epds_rmrn = None
            mrn_result = await _invoke_mcp_tool(
                epds_server_params,
                "epds_find_mrn_sql_tool",
                {
                    "background_id": background_id,
                    "exchange_subscriber_id": exchange_subscriber_id,
                    "policy_id": policy_id,
                },
            )

            try:
                mrn_rows = json.loads(mrn_result) if isinstance(mrn_result, str) else (mrn_result or [])
            except json.JSONDecodeError:
                logging.error("[EPDS_COMPARE] background_id=%s epds_find_mrn_sql_tool returned non-JSON", background_id)
                return RequirementResponse(response=json.dumps({
                    "status": "error",
                    "message": "Invalid MRN lookup response",
                    "rows": []
                }))

            # Evaluate MRN lookup result
            if not isinstance(mrn_rows, list) or len(mrn_rows) == 0:
                logging.warning("[EPDS_COMPARE] background_id=%s No MRN rows found", background_id)
                first_mrn_row = {}
            else:
                # If data is found, extract the first row's MRN and region code for further processing
                # Subscriber MRN is 500008529 for exchange subscriber Id 3871232080 and region code  COL
                first_mrn_row = mrn_rows[0] if isinstance(mrn_rows[0], dict) else {}
            if first_mrn_row:
                exchange_subscriber_id = first_mrn_row.get("GROUP_SUBSCRIBER_ID") or exchange_subscriber_id
                epds_region_code = first_mrn_row.get("REGION_CODE")
                epds_subscriber_mrn = first_mrn_row.get("MRN")
                epds_rmrn = first_mrn_row.get("RMRN")
                logging.info(
                    "[EPDS_COMPARE] MRN row extracted: exchange_subscriber_id=%s, epds_region_code=%s, epds_subscriber_mrn=%s, epds_rmrn=%s",
                    _obfuscate_for_log(exchange_subscriber_id), epds_region_code, _obfuscate_for_log(epds_subscriber_mrn), _obfuscate_for_log(epds_rmrn)
                )

            result = None
            title_prefix = f"### Premium History\n\nSubscriber {exchange_subscriber_id} or policy ID {policy_id}\n\n" 
            if epds_rmrn:
                title_prefix = f"### Premium History\n\nMRN {epds_rmrn} Subscriber {exchange_subscriber_id} or policy ID {policy_id}\n\n"
            if epds_subscriber_mrn and epds_region_code: 
                # cache hit only when both MRN + region match
                cache_match = (
                    bool(cached_mrn and cached_region_code) and
                    cached_mrn == epds_subscriber_mrn and
                    cached_region_code == epds_region_code
                )

                if cache_match:
                    logging.info("[EPDS_COMPARE] background_id=%s MRN/region match. Loading premium from cache.", background_id)
                    cached_premium_data = await asyncio.to_thread(
                        load_from_blob, user_id, smart_note_id, "case360_smartnote_memory/premium_cache"
                    )

                    if not cached_premium_data:
                        logging.warning("[EPDS_COMPARE] background_id=%s No cached premium data found for this request.", background_id)
                        cached_premium_data = "No premium data available."

                    cached_premium_data = title_prefix + cached_premium_data

                    response_payload = _build_epds_response_payload(
                        data_env=data_env,
                        smart_note_id=smart_note_id,
                        sessionId=sessionId,
                        background_id=background_id,
                        user_id=user_id,
                        filter_value=filter_value,
                        exchange_subscriber_id=exchange_subscriber_id,
                        policy_id=policy_id,
                        exchange=exchange,
                        coverage_year=coverage_year,
                        start_file_receive_date=start_file_receive_date,
                        end_file_receive_date=end_file_receive_date,
                        file_types=file_types,
                        query_text=query_text,
                        epds_result=epds_financial_data,
                        financial_result=cached_premium_data,
                    )

                    return RequirementResponse(response=json.dumps(response_payload))

                logging.info("[EPDS_COMPARE] background_id=%s Cache miss or empty cache. Fetching current premium data.", background_id)
                # Use EPDS values (fallback to cached only if EPDS value missing)
                subscriber_mrn_to_use = epds_subscriber_mrn
                rmrn_to_use = epds_rmrn
                region_to_use = epds_region_code

                subscriber_mrn_to_use = _normalize_subscriber_mrn_for_premium(
                    region_to_use,
                    subscriber_mrn_to_use,
                )

                result = await epds_find_premium_for_mrn({
                    "user_id": user_id,
                    "smart_note_id": smart_note_id,
                    "sessionId": sessionId,
                    "background_id": background_id,
                    "teamName": teamName,
                    "assistantName": assistantName,
                    "queryText": query_text,
                    "epds_subscriber_mrn": subscriber_mrn_to_use,
                    "epds_subscriber_rmrn": rmrn_to_use,
                    "epds_subscriber_region": region_to_use,
                    "exchange_subscriber_id": exchange_subscriber_id,
                    "policy_id": policy_id,
                    "exchange": exchange,
                    "coverage_year": coverage_year,
                    "start_file_receive_date": start_file_receive_date,
                    "end_file_receive_date": end_file_receive_date,
                    "file_types": file_types,
                })

                logging.info("[EPDS_COMPARE] background_id=%s epds find premium for mrn response returned %s chars", background_id, len(result))
                result = title_prefix + result
                logging.info("[EPDS_COMPARE] background_id=%s update premium with title prefix returned %s chars", background_id, len(result))

                response_payload = _build_epds_response_payload(
                    data_env=data_env,
                    smart_note_id=smart_note_id,
                    sessionId=sessionId,
                    background_id=background_id,
                    user_id=user_id,
                    filter_value=filter_value,
                    exchange_subscriber_id=exchange_subscriber_id,
                    policy_id=policy_id,
                    exchange=exchange,
                    coverage_year=coverage_year,
                    start_file_receive_date=start_file_receive_date,
                    end_file_receive_date=end_file_receive_date,
                    file_types=file_types,
                    query_text=query_text,
                    epds_result=epds_financial_data,
                    financial_result=result,
                )
                logging.info("[EPDS_COMPARE] background_id=%s return response payload", background_id)
                return RequirementResponse(response=json.dumps(response_payload))
            
            logging.warning("[EPDS_COMPARE] No MRN found for provided EPDS keys for subscriber %s.", _obfuscate_for_log(exchange_subscriber_id))

            if not result:
                logging.warning("[EPDS_COMPARE] No cached premium data found for this request.")               
                result = title_prefix + f"No subscriber MRN found.\n\n Unable to retrieve premium data."

            response_payload = _build_epds_response_payload(
                data_env=data_env,
                smart_note_id=smart_note_id,
                sessionId=sessionId,
                background_id=background_id,
                user_id=user_id,
                filter_value=filter_value,
                exchange_subscriber_id=exchange_subscriber_id,
                policy_id=policy_id,
                exchange=exchange,
                coverage_year=coverage_year,
                start_file_receive_date=start_file_receive_date,
                end_file_receive_date=end_file_receive_date,
                file_types=file_types,
                query_text=query_text,
                epds_result=epds_financial_data,
                financial_result=result,
            )
            logging.info("[EPDS_COMPARE] background_id=%s return response no MRN found for subscriber %s.", background_id, _obfuscate_for_log(exchange_subscriber_id))
            return RequirementResponse(response=json.dumps(response_payload))                                   
            
        except Exception as e:
            logging.error("[EPDS][ROUTER] MCP call failed", exc_info=True)
            _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "EPDS compare workflow failed.", "ERROR")
            return RequirementResponse(response=json.dumps({
                "status": "error",
                "message": f"{type(e).__name__}: {str(e)}"
            }))
    
    else:
        logging.warning("[EPDS][ROUTER] Unsupported intent received: %s", intent)
        _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "Unsupported EPDS request intent.", "ERROR")
        return RequirementResponse(response=json.dumps({
            "status": "error",
            "router": "epds",
            "method": "POST",
            "message": f"Unsupported intent: {intent}",
            "allowed_intents": ["epds file", "demographics", "finance", "compare"]
        }))

async def epds_find_premium_for_mrn(payload: dict) -> dict:
    """
    Find premium for EPDS subscriber MRN.
    
    Args:
        payload (dict): Dictionary containing:
            - user_id (str): User identifier
            - smart_note_id (str): Smart note document ID
            - sessionId (str): Session identifier
            - background_id (str): Background job ID for async tracking
            - epds_subscriber_mrn (str): EPDS subscriber MRN            
            - epds_subscriber_rmrn (str): EPDS subscriber RMRN
            - epds_subscriber_region (str): EPDS subscriber region
            - exchange_subscriber_id (str): Exchange subscriber ID
            - policy_id (str): Policy ID
            - exchange (str): Exchange name/code
            - coverage_year (list): Coverage year(s)
            - start_file_receive_date (str): Start date for file receive range
            - end_file_receive_date (str): End date for file receive range
            - file_types (list): File type filters
    
    Returns:
        dict: Comparison result containing status and comparison details
    """
    
    try:
        # Extract payload parameters
        user_id = payload.get("user_id", "")
        smart_note_id = payload.get("smart_note_id", "")
        sessionId = payload.get("sessionId", "")
        background_id = payload.get("background_id", "")
        teamName = payload.get("teamName", "")
        assistantName = payload.get("assistantName", "")
        user_query = payload.get("queryText", "")
        epds_subscriber_mrn = payload.get("epds_subscriber_mrn", "")       
        epds_subscriber_rmrn = payload.get("epds_subscriber_rmrn", "")
        epds_subscriber_region = payload.get("epds_subscriber_region", "")
        exchange_subscriber_id = payload.get("exchange_subscriber_id", "")
        policy_id = payload.get("policy_id", "")
        exchange = payload.get("exchange", "")
        coverage_year = payload.get("coverage_year", [])
        start_file_receive_date = payload.get("start_file_receive_date", "")
        end_file_receive_date = payload.get("end_file_receive_date", "")
        file_types = payload.get("file_types", [])
        
        # Validate required fields
        required_fields = ["user_id", "smart_note_id", "epds_subscriber_mrn", "epds_subscriber_rmrn"]
        missing_fields = [f for f in required_fields if not payload.get(f)]
        
        if missing_fields:
            logging.error(f"[EPDS_COMPARE] Missing required fields: {missing_fields}")
            return {
                "status": "error",
                "message": f"Missing required fields: {', '.join(missing_fields)}",
                "comparison_result": None
            }
        
        logging.info(
            "[EPDS_COMPARE] Starting comparison for subscriber_mrn=%s, exchange_subscriber_id=%s, policy_id=%s, exchange=%s",
            _obfuscate_for_log(epds_subscriber_mrn), _obfuscate_for_log(exchange_subscriber_id), _obfuscate_for_log(policy_id), exchange
        )

        # Derive fs_mrn for FS off-exchange query
        region_code = epds_subscriber_region  # to keep the code consistent
        rmrn = epds_subscriber_rmrn
        mrn = epds_subscriber_mrn

        # --------------------------------------------------------------
        # EPDS Premiums are only from On Exchange, not from Off Exchange
        # ---------------------------------------------------------------
        onex_premium_result = "No Premium data found"

        logging.info("[EPDS PREMIUM] background_id=%s fetching INDON premium (TapMem)", background_id)
        _emit_background_status(background_id, smart_note_id, user_id, assistantName, teamName, sessionId, "Epds Retrieving On-Exchange premium data from TapMem...", "PROCESSING")
        try:
            onex_premium_result = await _invoke_mcp_tool(
                premium_server_params,
                "premium_workflow_tool",
                {
                    "nuid": user_id,
                    "teamName": teamName,
                    "sessionId": sessionId,
                    "assistantName": assistantName,
                    "query": user_query,
                    "mrn": mrn,
                    "rmrn": rmrn,
                    "region_code": region_code,
                    "premium_json": False,
                    "exchange_type": "on_exchange",
                },
            )
        except Exception as e:
            logging.warning(f"[EPDS PREMIUM] On-exchange premium fetch failed: {e}")

        logging.info("[EPDS PREMIUM] background_id=%s on-exchange premium onex_premium_result returned %s chars", background_id, len(onex_premium_result))

        return onex_premium_result
                    
    except Exception as e:
        logging.error(f"[EPDS_COMPARE] background_id=%s Error in epds_find_premium_for_mrn: {e}", background_id, exc_info=True)
        return {
            "status": "error",
            "message": f"EPDS comparison failed: {str(e)}",
            "comparison_result": None
        }

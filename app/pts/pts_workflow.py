# pts_workflow.py

from typing import Optional, Dict, Any, List, TypedDict
from app.pts.pts_schema import PTSWorkflowState
from app.pts.pts_data_manager import list_session_files
from app.pts.pts_analyze_lr import analyze_loadrunner_csv_summary_session
from app.pts.pts_analyze_dyntrace import summarize_dynatrace_files_async, build_mappings_async, analyze_sla_rca_from_blob_async
from app.pts.pts_analyze_azure import analyze_azure_files_async, generate_azure_summary_with_llm
from app.pts.pts_utils import summarize_analysis
##from app.pts.pts_recommend import generate_recommendation_llm
from app.pts.pts_report import generate_html_report
from app.pts.pts_memory import  MongoCheckpointSaver #store_session_state,
from app.pts.pts_chat import chat_with_context, chat_with_analysis_context


from app.config import Config

# LangGraph imports
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.base import BaseCheckpointSaver
from app.pts.pts_progress_manager import initialize_progress, complete_progress, fail_progress, update_progress


import asyncio
import logging
import os

logger = logging.getLogger(__name__)


def _format_file_parse_error(filename: str, error: Exception) -> str:
    """Create a concise, actionable parse error for the UI."""
    error_text = str(error)
    normalized_error = error_text.lower()

    for known_filename in (
        "SteadyStateSummary.xlsx",
        "FullDurationSummary.xlsx",
        "AverageTransactionResponseTime.csv",
        "ConnectionsPerSecond.csv",
        "ControllerandLoadGeneratorsResources.csv",
        "HTTPResponsesperSecond.csv",
        "ErrorsPerSecond.csv",
        "RunningVusers.csv",
        "TotalTransactionsperSecond.csv",
    ):
        if known_filename.lower() in normalized_error:
            filename = known_filename
            break

    is_csv = filename.lower().endswith(".csv")
    is_excel = filename.lower().endswith((".xlsx", ".xls"))

    if "unsupported legacy excel file format" in normalized_error:
        return (
            f"{filename} is not supported because legacy .xls files cannot be processed. "
            "Please save it as an .xlsx file using the expected template and upload it again."
        )
    if "no loadrunner summary file" in normalized_error:
        cause = error_text.rstrip(".")
        remedy = (
            "Please upload at least one of SteadyStateSummary.xlsx, "
            "FullDurationSummary.xlsx, or AverageTransactionResponseTime.csv."
        )
        return f"LoadRunner summary files could not be analyzed: {cause}. {remedy}"
    if "nul" in normalized_error or "buffer overflow" in normalized_error:
        cause = "it contains NUL characters or malformed binary content"
    elif "utf-8" in normalized_error or "decode" in normalized_error:
        cause = "it is not encoded as valid UTF-8"
    elif "tokeniz" in normalized_error or "csv" in normalized_error:
        cause = "it contains malformed CSV rows or columns"
    elif is_excel:
        cause = "it is not a readable Excel workbook or does not match the expected template"
    elif is_csv:
        cause = "it contains malformed CSV data or does not match the expected columns"
    else:
        cause = "its format could not be recognized"

    if is_excel:
        remedy = "Please re-export it as a valid Excel .xlsx file using the expected template and upload it again."
    else:
        remedy = "Please re-export it as a valid UTF-8 CSV file using the expected columns and upload it again."

    return (
        f"{filename} could not be parsed because {cause}. "
        f"{remedy}"
    )


global_config = Config()

AZURE_CONN_STR = global_config.AZURE_BLOB_STRING
AZURE_CONTAINER = "hptsapis"
LOADRUNNER_FILES = [
    "AverageTransactionResponseTime.csv",
    "ConnectionsPerSecond.csv",
    "ControllerandLoadGeneratorsResources.csv",
    "HTTPResponsesperSecond.csv",
    "RunningVusers.csv",
    "TotalTransactionsperSecond.csv",
    "FullDurationSummary.xlsx",
    "SteadyStateSummary.xlsx"
]
DYNATRACE_FILES = [
    "combined_spans.csv",
    "trace_calls.csv",
    "trace_exceptions.csv",
    "trace_http_errors.csv",
    "trace_summary.csv",
    "RunInfo.txt",
    "ResourceUtilization.json",
    "service_problems.json",
    "HostName_to_ServerName_Mapping.txt",
    "Host_CPUUsed_In_Percentage.txt",
    "Host_MemoryTotal_In_Bytes.txt",
    "Host_MemoryUsed_In_Bytes.txt",
    "Services_Response_Times_In_Microseconds.txt",
    "Service_Errors.txt",
    "Service_ID_to_Service_Name_Mapping.txt"
]
AZURE_FILES = ["AzureRUConsumption*.csv"]

# ============================================================================
# Helper Functions
# ============================================================================

def _format_summary_table_for_export(summary_table: List[Dict[str, Any]], sla_data: Dict[str, Any] = None) -> List[Dict[str, Any]]:
    """
    Format summary table to match HTML LoadRunner report structure with calculated columns.
    Uses exact same logic as _build_loadrunner_table() in pts_report.py for consistency.
    
    Args:
        summary_table: List of transaction dictionaries from analyze_loadrunner_csv_summary_session
        sla_data: SLA configuration data with response-time, success-rate, TPS, and URL mappings
        
    Returns:
        List of formatted dictionaries with columns matching HTML table display
    """
    formatted_rows = []
    
    # Get SLA order for sorting (if available)
    sla_order = []
    if sla_data and isinstance(sla_data, dict):
        response_time_sla = sla_data.get("response_time_sla", {})
        if response_time_sla:
            sla_order = list(response_time_sla.keys())
    
    # Detect which percentile column is present in the data
    import re
    percentile_key = "95 Percent"  # default
    if summary_table and len(summary_table) > 0:
        sample_txn = summary_table[0]
        for key in sample_txn.keys():
            if 'percent' in str(key).lower() or 'percentile' in str(key).lower():
                if re.search(r'\\d+', str(key)):
                    percentile_key = key
                    break
    
    # Separate SLA and non-SLA transactions
    sla_transactions = []
    non_sla_transactions = []
    
    for txn_data in summary_table:
        sla_limit = txn_data.get("Response Time SLA")
        if sla_limit is not None and sla_limit != 0:
            sla_transactions.append(txn_data)
        else:
            non_sla_transactions.append(txn_data)
    
    # Sort SLA transactions by SLA file order
    if sla_order:
        def get_sla_order_index(txn_data):
            txn_name = txn_data.get("Transaction", "")
            try:
                return sla_order.index(txn_name)
            except ValueError:
                return len(sla_order)
        sla_transactions.sort(key=get_sla_order_index)
    
    # Combine: SLA first, then non-SLA
    sorted_transactions = sla_transactions + non_sla_transactions
    
    for txn_data in sorted_transactions:
        txn_name = txn_data.get("Transaction", "Unknown")
        sla_limit = txn_data.get("Response Time SLA")
        success_rate_sla = txn_data.get("Transaction Success Rate SLA")
        pass_count = txn_data.get("Pass", 0) or 0
        fail_count = txn_data.get("Fail", 0) or 0
        total_count = pass_count + fail_count
        success_rate = txn_data.get("Transaction Success Rate")
        if success_rate is None and total_count > 0:
            success_rate = pass_count / total_count * 100
        success_rate_sla_met = (
            "N/A" if success_rate_sla is None or success_rate is None
            else "Yes" if success_rate >= success_rate_sla
            else "No"
        )
        p95_response = txn_data.get(percentile_key, 0) or 0  # Use detected percentile column
        exp_tps_raw = txn_data.get("Expected Throughput in API(TPS)")
        ach_tps_raw = txn_data.get("Achieved Throughput in API(TPS)")
        # Convert to float if possible, else set to 'N/A'
        try:
            exp_tps = float(exp_tps_raw) if exp_tps_raw is not None and exp_tps_raw != 0 else "N/A"
        except (TypeError, ValueError):
            exp_tps = "N/A"
        try:
            ach_tps = float(ach_tps_raw) if ach_tps_raw is not None and ach_tps_raw != 0 else "N/A"
        except (TypeError, ValueError):
            ach_tps = "N/A"
        
        # Determine if this is a non-SLA transaction
        is_non_sla = (sla_limit is None or sla_limit == 0) and (success_rate_sla is None or success_rate_sla == 0)
        
        # ===== Response Time SLA Logic (matches HTML) =====
        if sla_limit is None or sla_limit == 0:
            response_time_sla_met = "N/A"
            response_time_sla_deviation = "N/A"
        else:
            response_time_sla_met = "Yes" if p95_response <= sla_limit else "No"
            if response_time_sla_met == "No":
                deviation_sec = p95_response - sla_limit
                deviation_pct = ((p95_response - sla_limit) / sla_limit) * 100
                response_time_sla_deviation = f"+{deviation_sec:.3f}s (+{deviation_pct:.1f}%)"
            else:
                response_time_sla_deviation = "-"
        
        # ===== TPS Logic (matches HTML) =====
        # Safeguard: set to 'N/A' if not numeric
        if (
            exp_tps == "N/A" or ach_tps == "N/A" or
            not isinstance(exp_tps, (int, float)) or not isinstance(ach_tps, (int, float))
        ):
            tps_met = "N/A"
            tps_deviation = "N/A"
        else:
            tps_met = "Yes" if ach_tps >= exp_tps else "No"
            if tps_met == "No":
                tps_diff = ach_tps - exp_tps
                tps_pct = ((ach_tps - exp_tps) / exp_tps) * 100
                tps_deviation = f"{tps_diff:.2f} ({tps_pct:.1f}%)"
            else:
                # Show positive deviation (exceeding) in positive format
                tps_diff = ach_tps - exp_tps
                tps_pct = ((ach_tps - exp_tps) / exp_tps) * 100
                if tps_diff > 0:
                    tps_deviation = f"+{tps_diff:.2f} (+{tps_pct:.1f}%)"
                else:
                    tps_deviation = "-"
        
        # ===== Overall SLA Met Logic (matches HTML) =====
        # Overall SLA requires BOTH response time SLA and TPS to be met
        if is_non_sla:
            overall_sla_met = "Incomplete"
        else:
            overall_checks = []
            if sla_limit is not None and sla_limit > 0:
                overall_checks.append(response_time_sla_met)
            if exp_tps != "N/A":
                overall_checks.append(tps_met)
            if success_rate_sla is not None and success_rate_sla > 0:
                overall_checks.append(success_rate_sla_met)

            if overall_checks and all(check == "Yes" for check in overall_checks):
                overall_sla_met = "Yes"
            elif any(check == "No" for check in overall_checks):
                overall_sla_met = "No"
            else:
                overall_sla_met = "Incomplete"
        
        # Build formatted row with exact HTML table column order
        logger.info(f"Formatting row for transaction: {txn_name}")
        formatted_row = {
            "Transaction Name": txn_name,
            "URLs": txn_data.get("URL", "N/A") or "N/A",
            "Response Time SLA (s)": sla_limit if sla_limit is not None else "N/A",
            "Avg (s)": f"{txn_data.get('Average'):.3f}" if txn_data.get('Average') is not None else "N/A",
            "Min (s)": f"{txn_data.get('Minimum'):.3f}" if txn_data.get('Minimum') is not None else "N/A",
            "Max (s)": f"{txn_data.get('Maximum'):.3f}" if txn_data.get('Maximum') is not None else "N/A",
            "Std Dev (s)": f"{txn_data.get('Std. Deviation'):.3f}" if txn_data.get('Std. Deviation') is not None else "N/A",
            "95% (s)": f"{p95_response:.3f}" if p95_response is not None else "N/A",
            "Pass": txn_data.get("Pass", "N/A"),
            "Fail": txn_data.get("Fail", "N/A"),
            "Error Rate": f"{txn_data.get('Error_Rate', 0):.2f}" if txn_data.get('Error_Rate') is not None else "N/A",  # No % suffix to match HTML
            "Error Status": txn_data.get("Error_Status", "N/A") or "N/A",
            "Expected TPS": f"{exp_tps:.2f}" if isinstance(exp_tps, (int, float)) else "N/A",
            "Achieved TPS": f"{ach_tps:.2f}" if isinstance(ach_tps, (int, float)) else "N/A",
            "TPS Met": tps_met,
            "TPS Deviation": tps_deviation,
            "Response Time SLA Met": response_time_sla_met,
            "Response Time SLA Deviation": response_time_sla_deviation,
            "Transaction Success Rate SLA (%)": success_rate_sla if success_rate_sla is not None else "N/A",
            "Transaction Success Rate (%)": f"{txn_data.get('Transaction Success Rate'):.2f}" if txn_data.get("Transaction Success Rate") is not None else "N/A",
            "Transaction Success Rate SLA Met": success_rate_sla_met,
            "SLA Met": overall_sla_met,
        }
        formatted_rows.append(formatted_row)
    
    return formatted_rows

# ============================================================================
# LangGraph State Schema
# ============================================================================

class PTSState(TypedDict):
    """State for the PTS workflow graph."""
    # Session info
    session_id: str
    
    # File tracking
    lr_blobs: Dict[str, Any]
    dt_blobs: Dict[str, Any]
    azure_blobs: Dict[str, Any]
    sla_blob: Optional[str]
    found_files: List[str]
    missing_files: List[str]
    
    # Analysis results
    analysis_result: Dict[str, Any]
    expected_throughput: float
    sla_data: Optional[Dict[str, Any]]  # Transaction Name -> SLA limit mapping
    sla_confirmed: bool  # Whether user has confirmed SLA values
    
    # Summary and recommendations
    summary: Optional[str]
    condensed_summary: Optional[str]  # High-level summary for frontend (no tables)
    recommendation: Optional[List[str]]
    structured_recommendations: Optional[List[Dict[str, Any]]]  # Structured recommendations with priority/category
    report: Optional[str]
    report_url: Optional[str]  # URL to PDF report in blob storage
    
    # Chat
    chat_history: List[Dict[str, str]]
    user_message: Optional[str]
    chat_response: Optional[str]
    
    # Status
    status: str
    error_message: Optional[str]  # Set when status == "failed", surfaced to frontend via progress poll

# ============================================================================
# Node Functions (adapted for LangGraph)
# ============================================================================

def node_ingest(state: PTSState) -> PTSState:
    """Ingest: list blobs for LoadRunner/Dynatrace/SLA from Azure"""
    session_id = state["session_id"]
    
    state["lr_blobs"] = list_session_files(AZURE_CONN_STR, AZURE_CONTAINER, session_id, 'loadrunner', LOADRUNNER_FILES)
    logger.info(f"LoadRunner files: {state['lr_blobs']}")
    
    state["dt_blobs"] = list_session_files(AZURE_CONN_STR, AZURE_CONTAINER, session_id, 'dynatrace', DYNATRACE_FILES)
    logger.info(f"Dynatrace files: {state['dt_blobs']}")
    
    state["azure_blobs"] = list_session_files(AZURE_CONN_STR, AZURE_CONTAINER, session_id, 'azure', AZURE_FILES)
    
    # Check for SLA file (xlsx or csv)
    from azure.storage.blob import BlobServiceClient
    blob_service_client = BlobServiceClient.from_connection_string(AZURE_CONN_STR)
    
    sla_found = False
    for ext in ['.xlsx', '.csv']:
        sla_file = f"pts/{session_id}/sla/SLA_Limits{ext}"
        blob_client = blob_service_client.get_blob_client(container=AZURE_CONTAINER, blob=sla_file)
        
        if blob_client.exists():
            state["sla_blob"] = sla_file
            logger.info(f"Found SLA file: {sla_file}")
            sla_found = True
            break
    
    if not sla_found:
        state["sla_blob"] = None
        logger.info(f"No SLA file found")
    
    # Update found/missing file lists
    lr_result = state.get("lr_blobs", {"found": [], "missing": []})
    dt_result = state.get("dt_blobs", {"found": [], "missing": []})
    
    state["found_files"] = lr_result.get("found", []) + dt_result.get("found", [])
    state["missing_files"] = lr_result.get("missing", []) + dt_result.get("missing", [])
    
    logger.info(f"Found {len(state['found_files'])} files, missing {len(state['missing_files'])} files")
    
    return state


async def node_analyze(state: PTSState) -> PTSState:
    """Analysis: run LoadRunner and Dynatrace analysis"""
    
    session_id = state["session_id"]
    
    # Check if SLA is confirmed before proceeding with analysis
    if not state.get("sla_confirmed", False):
        logger.error(f"Analysis cannot proceed for session {session_id} - SLA data not confirmed by user")
        state["status"] = "sla_confirmation_required"
        state["analysis_result"] = {
            "error": "SLA confirmation required",
            "message": "Please confirm SLA values before running analysis"
        }
        return state
    
    analysis_result: Dict[str, Any] = {}

    # Expected TPS can come from state, SLA input, or default
    expected_tps = state.get("expected_throughput", 1.0)
    
    # Check if SLA data already exists in state (from user confirmation/adjustments)
    sla_data = state.get("sla_data")
    
    # If not in state, load from blob file
    if not sla_data and state.get("sla_blob"):
        logger.info(f"Loading SLA data from {state['sla_blob']}")
        from app.pts.pts_analyze_lr import load_sla_from_blob
        try:
            sla_data = await load_sla_from_blob(AZURE_CONN_STR, AZURE_CONTAINER, state["sla_blob"])
            state["sla_data"] = sla_data
            logger.info(f"Loaded SLA data from blob")
        except Exception as e:
            logger.error(f"Failed to load SLA data: {e}")
            sla_data = None
            state["sla_data"] = None
    elif sla_data:
        logger.info(f"Using SLA data from session state (user confirmed/adjusted)")
        logger.info(f"SLA has {len(sla_data.get('tps', {}))} TPS values, "
                   f"{len(sla_data.get('response_time_sla', {}))} Response Time SLA values")
        # Log sample TPS values for verification
        tps_sample = dict(list(sla_data.get('tps', {}).items())[:3])
        logger.info(f"Sample TPS values: {tps_sample}")
    
    # Ensure sla_data is set for analysis
    if not sla_data:
        logger.warning(f"No SLA data available for session {session_id}")

    # ---- LoadRunner ----
    lr_analysis_ok = False  # Only True when LoadRunner analysis completes successfully
    lr_blobs = state.get("lr_blobs", {}).get("found", [])
    if lr_blobs:
        update_progress(session_id, "Analyzing LoadRunner Data", "Loading and processing LoadRunner Excel files")
        logger.info(f"Analyzing LoadRunner data for session {session_id}")
        try:
            lr_analysis = await analyze_loadrunner_csv_summary_session(
                session_id=session_id,
                found_blobs=lr_blobs,
                blob_conn_str=AZURE_CONN_STR,
                container=AZURE_CONTAINER,
                expected_tps=expected_tps,
                sla_data=sla_data,
            )
        except Exception as parse_err:
            user_friendly_msg = _format_file_parse_error("LoadRunner summary files", parse_err)
            logger.error(f"LoadRunner file parsing failed for session {session_id}: {parse_err}", exc_info=True)
            fail_progress(session_id, error_message=user_friendly_msg)
            state["status"] = "failed"
            state["error_message"] = user_friendly_msg
            state["analysis_result"] = {"error": user_friendly_msg}
            return state
        
        # Generate LLM summary for LoadRunner
        update_progress(session_id, "Generating LoadRunner Summary", "Analyzing LoadRunner data with LLM (30-60 seconds expected)")
        try:
            from app.pts.pts_report import _generate_llm_summary
            lr_table_list = lr_analysis.get("summary_table", [])
            comparison_data = lr_analysis.get("steady_vs_full_comparison")
            if isinstance(lr_table_list, list) and lr_table_list:
                lr_table = {item.get("Transaction", f"Unknown_{i}"): item for i, item in enumerate(lr_table_list)}
                # Offloaded: blocking LLM call inside an async node would stall the event loop
                lr_summary = await asyncio.to_thread(_generate_llm_summary, lr_table, comparison_data)
                lr_analysis["summary"] = lr_summary
                logger.info(f"LoadRunner LLM summary generated")
        except Exception as e:
            logger.error(f"Error generating LoadRunner summary: {e}")
        
        # Keep raw summary_table for PDF/HTML report generation (uses original keys)
        # Create formatted version for frontend display with calculated columns
        try:
            formatted_table = _format_summary_table_for_export(
                lr_analysis.get("summary_table", []), 
                sla_data
            )
            lr_analysis["formatted_summary_table"] = formatted_table  # For frontend/CSV
            logger.info(f"Formatted summary table created with {len(formatted_table)} rows")
        except Exception as e:
            logger.error(f"Error creating formatted summary table: {e}")
        
        analysis_result["loadrunner"] = lr_analysis
        lr_analysis_ok = True

    # ---- HTTP Response Analysis ----
    # Check if HTTPResponsesperSecond.csv exists in LoadRunner blobs
    update_progress(session_id, "Analyzing HTTP Errors", "Processing HTTP response error data")
    http_blob_path = f'pts/{session_id}/loadrunner/HTTPResponsesperSecond.csv'
    if lr_analysis_ok and lr_blobs and any('HTTPResponsesperSecond.csv' in blob for blob in lr_blobs):
        logger.info(f"Analyzing HTTP response errors for session {session_id}")
        try:
            from app.pts.pts_analyze_lr import load_http_responses_from_blob, aggregate_http_errors
            
            # Load and filter HTTP responses for 4xx and 5xx errors
            df_http_errors = await load_http_responses_from_blob(
                blob_connection_string=AZURE_CONN_STR,
                container_name=AZURE_CONTAINER,
                blob_name=http_blob_path
            )
            
            if len(df_http_errors) > 0:
                # Aggregate errors by Script Name and Error Type
                df_aggregated = aggregate_http_errors(df_http_errors)

                # Convert to dictionary format for storage
                http_analysis = {
                    "error_count": len(df_http_errors),
                    "aggregated_count": len(df_aggregated),
                    "aggregated_errors": df_aggregated.to_dict('records') if not df_aggregated.empty else [],
                    "unique_scripts": df_aggregated["Script Name"].nunique() if not df_aggregated.empty else 0,
                    "unique_error_types": df_aggregated["Error Type"].nunique() if not df_aggregated.empty else 0
                }

                # Generate LLM summary for HTTP errors
                update_progress(session_id, "Generating HTTP Error Summary", "Analyzing HTTP errors with LLM")
                try:
                    from app.pts.pts_report import _generate_http_summary
                    http_summary = await asyncio.to_thread(_generate_http_summary, http_analysis)
                    http_analysis["summary"] = http_summary
                    logger.info(f"[ErrorPerSecond] HTTP error LLM summary: {http_summary}")
                except Exception as e:
                    logger.error(f"Error generating HTTP summary: {e}")
                    http_analysis["summary"] = ""

                analysis_result["http_responses"] = http_analysis
                logger.info(f"HTTP analysis complete: {http_analysis['error_count']} errors found, "
                            f"aggregated into {http_analysis['aggregated_count']} groups across "
                            f"{http_analysis['unique_scripts']} scripts")
            else:
                logger.info(f"No 4xx or 5xx HTTP errors found in HTTPResponsesperSecond.csv")
                analysis_result["http_responses"] = {
                    "error_count": 0,
                    "aggregated_count": 0,
                    "aggregated_errors": [],
                    "unique_scripts": 0,
                    "unique_error_types": 0
                }
        except Exception as e:
            user_friendly_msg = _format_file_parse_error("HTTPResponsesperSecond.csv", e)
            logger.error(f"Error analyzing HTTP responses for session {session_id}: {e}", exc_info=True)
            fail_progress(session_id, error_message=user_friendly_msg)
            state["status"] = "failed"
            state["error_message"] = user_friendly_msg
            state["analysis_result"] = {"error": user_friendly_msg}
            return state
    else:
        logger.info(f"HTTPResponsesperSecond.csv not found for session {session_id}")

    # ---- Error per Second Analysis ----
    update_progress(session_id, "Analyzing Errors per Second", "Processing error data from ErrorsPerSecond file")
    errorspersecond_blob_path = f'pts/{session_id}/loadrunner/ErrorsPerSecond.csv'
    if lr_analysis_ok and lr_blobs and any('ErrorsPerSecond.csv' in blob for blob in lr_blobs):
        logger.info(f"Analyzing Errors per Second for session {session_id}")
        try:
            from app.pts.pts_analyze_lr import load_csv_from_blob, aggregate_errors_per_second, analyze_errors_with_llm
            
            # Load ErrorsPerSecond.csv
            df_errors = await load_csv_from_blob(
                blob_connection_string=AZURE_CONN_STR,
                container_name=AZURE_CONTAINER,
                blob_name=errorspersecond_blob_path
            )
            
            # Log DataFrame info for debugging
            logger.info(f"[ErrorPerSecond] Loaded DataFrame: {len(df_errors)} rows")
            logger.info(f"[ErrorPerSecond] Columns: {df_errors.columns.tolist()}")
            if len(df_errors) > 0:
                logger.info(f"[ErrorPerSecond] Sample first row: {df_errors.iloc[0].to_dict()}")
            
            if len(df_errors) > 0:
                # Aggregate errors by Parent Transaction
                df_aggregated = aggregate_errors_per_second(df_errors)
                
                logger.info(f"[ErrorPerSecond] Aggregated DataFrame: {len(df_aggregated)} rows")
                if len(df_aggregated) > 0:
                    logger.info(f"[ErrorPerSecond] First aggregated row: {df_aggregated.iloc[0].to_dict()}")
                
                # Check if aggregation returned "No errors found" placeholder
                is_placeholder = False
                if len(df_aggregated) == 1:
                    first_row = df_aggregated.iloc[0]
                    if first_row.get("Error Count", 1) == 0:
                        is_placeholder = True
                    elif "no errors found" in str(first_row.get("First Error Message", "")).lower():
                        is_placeholder = True
                
                if is_placeholder:
                    logger.info(f"[ErrorPerSecond] Aggregation returned 'No errors found' placeholder")
                    analysis_result["errors_per_second"] = {
                        "error_count": 0,
                        "aggregated_count": 0,
                        "aggregated_errors": [],
                        "unique_scripts": 0,
                        "unique_error_types": 0
                    }
                else:
                    # Always store aggregated data first
                    eps_analysis = {
                        "error_count": len(df_errors),
                        "aggregated_count": len(df_aggregated),
                        "aggregated_errors": df_aggregated.to_dict('records') if not df_aggregated.empty else [],
                        "unique_scripts": df_aggregated["Parent Transaction"].nunique() if "Parent Transaction" in df_aggregated.columns else 0,
                        "unique_error_types": df_aggregated["Error Message"].nunique() if "Error Message" in df_aggregated.columns else 0,
                    }
                    
                    # Try to generate LLM insights, but don't fail if LLM is unavailable
                    try:
                        update_progress(session_id, "Generating Error per Second Summary", "Analyzing errors with LLM")
                        llm_insights = await analyze_errors_with_llm(df_aggregated)
                        eps_analysis["llm_insights"] = llm_insights
                        eps_analysis["summary"] = llm_insights.get("summary", llm_insights.get("executive_summary", ""))
                        logger.info(f"[ErrorPerSecond] LLM insights keys: {list(llm_insights.keys())}")
                        logger.info(f"[ErrorPerSecond] LLM summary: {llm_insights.get('summary', llm_insights.get('executive_summary', ''))[:200]}...")
                        if llm_insights.get("executive_summary"):
                            logger.info(f"[ErrorPerSecond] Comprehensive format detected with {len(llm_insights)} sections")
                        else:
                            logger.info(f"[ErrorPerSecond] Simple format detected")
                    except Exception as llm_error:
                        logger.warning(f"[ErrorPerSecond] LLM analysis failed: {llm_error}. Continuing with aggregate data only.")
                        # Generate fallback summary from aggregate data
                        top_transactions = sorted(eps_analysis["aggregated_errors"], key=lambda x: x.get("Error Count", 0), reverse=True)[:3]
                        trans_list = [f"{t.get('Parent Transaction', 'Unknown')} ({t.get('Error Count', 0)} errors)" for t in top_transactions]
                        eps_analysis["llm_insights"] = {
                            "summary": f"Error analysis: {eps_analysis['error_count']} total errors across {eps_analysis['unique_scripts']} transactions. Top affected: {', '.join(trans_list)}.",
                            "key_error_types": [],
                            "root_cause": "LLM analysis unavailable",
                            "recommendations": ["Review detailed error breakdown below"]
                        }
                        eps_analysis["summary"] = eps_analysis["llm_insights"]["summary"]
                    
                    analysis_result["errors_per_second"] = eps_analysis
                    logger.info(f"[ErrorPerSecond] Error per second analysis complete: {eps_analysis['error_count']} errors found, "
                                f"aggregated into {eps_analysis['aggregated_count']} groups across "
                                f"{eps_analysis['unique_scripts']} transactions. LLM insights: {bool(eps_analysis.get('llm_insights', {}).get('summary'))}")
                    logger.info(f"[ErrorPerSecond] Stored in analysis_result with {len(eps_analysis.get('aggregated_errors', []))} aggregated error records")
                    if len(eps_analysis.get('aggregated_errors', [])) > 0:
                        logger.info(f"[ErrorPerSecond] First aggregated error sample: {eps_analysis['aggregated_errors'][0]}")
            else:
                logger.info(f"No errors found in ErrorsPerSecond.csv")
                analysis_result["errors_per_second"] = {
                    "error_count": 0,
                    "aggregated_count": 0,
                    "aggregated_errors": [],
                    "unique_scripts": 0,
                    "unique_error_types": 0
                }
        except Exception as e:
            user_friendly_msg = _format_file_parse_error("ErrorsPerSecond.csv", e)
            logger.error(f"Error analyzing Errors per Second for session {session_id}: {e}", exc_info=True)
            fail_progress(session_id, error_message=user_friendly_msg)
            state["status"] = "failed"
            state["error_message"] = user_friendly_msg
            state["analysis_result"] = {"error": user_friendly_msg}
            return state
    else:
        logger.info(f"ErrorsPerSecond.csv not found for session {session_id}")

    # ---- Connections + Controller Resources Analysis ----
    update_progress(session_id, "Analyzing Connections/Resources", "Processing connection throughput and CPU/memory utilization")
    has_connections_file = bool(lr_analysis_ok and lr_blobs and any('ConnectionsPerSecond.csv' in blob for blob in lr_blobs))
    has_controller_resources_file = bool(lr_analysis_ok and lr_blobs and any('ControllerandLoadGeneratorsResources.csv' in blob for blob in lr_blobs))

    if has_connections_file or has_controller_resources_file:
        try:
            from app.pts.pts_analyze_lr import load_and_analyze_connection_control_files

            connection_control_analysis = await load_and_analyze_connection_control_files(
                blob_connection_string=AZURE_CONN_STR,
                container_name=AZURE_CONTAINER,
                session_id=session_id
            )

            update_progress(session_id, "Generating Infra Insights", "Analyzing connection and resource trends with LLM")
            try:
                from app.pts.pts_report import _generate_connection_control_summary
                llm_summary = await asyncio.to_thread(_generate_connection_control_summary, connection_control_analysis)
                connection_control_analysis["summary"] = llm_summary
            except Exception as summary_error:
                logger.warning(f"Connection/resource LLM summary generation failed: {summary_error}")
                fallback_observations = connection_control_analysis.get("analytics", {}).get("observations", [])
                if fallback_observations:
                    connection_control_analysis["summary"] = "\n".join(f"- {obs}" for obs in fallback_observations[:5])
                else:
                    connection_control_analysis["summary"] = "Connection/resource analytics available; review detailed section for findings."

            analysis_result["connection_control"] = connection_control_analysis
            logger.info(
                "Connection/resource analysis complete. connections_found=%s, resources_found=%s",
                connection_control_analysis.get("connections_found"),
                connection_control_analysis.get("resources_found")
            )
        except Exception as e:
            user_friendly_msg = _format_file_parse_error(
                "ConnectionsPerSecond.csv or ControllerandLoadGeneratorsResources.csv",
                e,
            )
            logger.error(f"Error analyzing Connections/Controller resources files for session {session_id}: {e}", exc_info=True)
            fail_progress(session_id, error_message=user_friendly_msg)
            state["status"] = "failed"
            state["error_message"] = user_friendly_msg
            state["analysis_result"] = {"error": user_friendly_msg}
            return state
    else:
        update_progress(
            session_id,
            "Connections/Resources Not Found",
            "ConnectionsPerSecond.csv and ControllerandLoadGeneratorsResources.csv were not provided"
        )
        logger.info(f"ConnectionsPerSecond.csv and ControllerandLoadGeneratorsResources.csv not found for session {session_id}")
        analysis_result["connection_control"] = {
            "error": "ConnectionsPerSecond.csv and ControllerandLoadGeneratorsResources.csv not found"
        }

    # ---- Dynatrace ----
    dt_blobs = state.get("dt_blobs", {}).get("found", [])
    if dt_blobs:
        update_progress(session_id, "Analyzing Dynatrace Data", "Loading Dynatrace resource utilization data")
        logger.info(f"Analyzing Dynatrace data for session {session_id}")
        try:
            session_prefix = f"pts/{session_id}/dynatrace/"
            dyn_summary = await summarize_dynatrace_files_async(
                AZURE_CONN_STR,
                AZURE_CONTAINER,
                session_prefix,
                dt_blobs,
            )

            # Generate LLM summary for Dynatrace
            update_progress(session_id, "Generating Dynatrace Summary", "Analyzing Dynatrace data with LLM (30-60 seconds expected)")
            try:
                from app.pts.pts_report import _generate_dynatrace_summary
                if "resource_utilization_report" in dyn_summary:
                    table_data = dyn_summary["resource_utilization_report"].get("table_data", [])
                    if table_data:
                        dt_summary = await asyncio.to_thread(_generate_dynatrace_summary, table_data)
                        dyn_summary["summary"] = dt_summary
                        logger.info(f"Dynatrace LLM summary generated")
                        logger.info(f"Dynatrace table_data has {len(table_data)} services")
            except Exception as e:
                logger.error(f"Error generating Dynatrace summary: {e}")

            analysis_result["dynatrace"] = dyn_summary
            logger.info(f"Dynatrace analysis complete. Keys: {list(dyn_summary.keys())}")
        except Exception as e:
            user_friendly_msg = _format_file_parse_error("Dynatrace files", e)
            logger.error(f"Error analyzing Dynatrace data for session {session_id}: {e}", exc_info=True)
            fail_progress(session_id, error_message=user_friendly_msg)
            state["status"] = "failed"
            state["error_message"] = user_friendly_msg
            state["analysis_result"] = {"error": user_friendly_msg}
            return state
    else:
        logger.warning(f"No Dynatrace blobs found for session {session_id}")

    # ---- SLA/RCA migrated pipeline (blob-native) ----
    # Best-effort branch: enrich report payload, but do not fail whole workflow.
    try:
        update_progress(session_id, "Analyzing SLA RCA", "Running blob-native SLA/trace/infra RCA pipeline")
        sla_rca_result = await analyze_sla_rca_from_blob_async(
            connection_string=AZURE_CONN_STR,
            container_name=AZURE_CONTAINER,
            session_id=session_id,
        )

        if sla_rca_result.get("status") == "success":
            for key in [
                "sla_check",
                "degradation",
                "trace_matches",
                "util_analysis",
                "rca",
                "common_causes",
                "key_obs",
            ]:
                if key in sla_rca_result:
                    analysis_result[key] = sla_rca_result[key]
            logger.info("SLA/RCA pipeline completed for session %s", session_id)
        else:
            analysis_result["sla_rca_error"] = {
                "message": sla_rca_result.get("error", "SLA/RCA pipeline failed"),
                "status": sla_rca_result.get("status", "failed"),
            }
            logger.warning("SLA/RCA pipeline did not complete for session %s: %s", session_id, analysis_result["sla_rca_error"])
    except Exception as e:
        analysis_result["sla_rca_error"] = {"message": str(e), "status": "failed"}
        logger.warning("SLA/RCA pipeline exception for session %s: %s", session_id, e, exc_info=True)
    
    # ---- Azure Insights ----
    azure_blobs = state.get("azure_blobs", {}).get("found", [])
    if azure_blobs:
        update_progress(session_id, "Analyzing Azure Insights", "Loading Azure Application Insights data")
        logger.info(f"Analyzing Azure data for session {session_id}")
        try:
            # Extract filenames from blob paths
            azure_filenames = [blob.split("/")[-1] for blob in azure_blobs]
            
            azure_analysis = await analyze_azure_files_async(
                connection_string=AZURE_CONN_STR,
                container_name=AZURE_CONTAINER,
                session_id=session_id,
                azure_filenames=azure_filenames
            )
            
            # Generate LLM summary
            update_progress(session_id, "Generating Azure Summary", "Analyzing Azure data with LLM")
            azure_summary = await generate_azure_summary_with_llm(azure_analysis)
            
            analysis_result["azure"] = {
                **azure_analysis,
                "summary": azure_summary
            }
            
            logger.info(f"Azure analysis complete. {azure_analysis.get('file_count', 0)} files analyzed")
        except Exception as e:
            user_friendly_msg = _format_file_parse_error("Azure Application Insights files", e)
            logger.error(f"Error analyzing Azure data for session {session_id}: {e}", exc_info=True)
            fail_progress(session_id, error_message=user_friendly_msg)
            state["status"] = "failed"
            state["error_message"] = user_friendly_msg
            state["analysis_result"] = {"error": user_friendly_msg}
            return state
    else:
        logger.info(f"No Azure blobs found for session {session_id}")

    # Log summary of what was analyzed
    analyzed_sources = list(analysis_result.keys())
    logger.info(f"Analysis complete for session {session_id}. Sources analyzed: {', '.join(analyzed_sources)}")
    
    state["analysis_result"] = analysis_result
    return state


async def node_validate_files(state: PTSState) -> PTSState:
    """Validate uploaded LoadRunner files before any analysis or LLM work."""
    session_id = state["session_id"]
    lr_blobs = state.get("lr_blobs", {}).get("found", [])
    found_names = {str(blob).split("/")[-1] for blob in lr_blobs}
    filename = "LoadRunner files"

    try:
        update_progress(session_id, "Validating Uploaded Files", "Checking uploaded file formats")

        summary_files = {
            "SteadyStateSummary.xlsx",
            "FullDurationSummary.xlsx",
            "AverageTransactionResponseTime.csv",
        }
        legacy_excel_files = sorted(
            filename for filename in found_names if filename.lower().endswith(".xls")
        )
        if legacy_excel_files:
            filename = legacy_excel_files[0]
            raise ValueError(
                f"Unsupported legacy Excel file format: {', '.join(legacy_excel_files)}. "
                "Please save the file as .xlsx and upload it again."
            )
        if not found_names.intersection(summary_files):
            raise ValueError(
                "No LoadRunner summary file was found. Upload at least one of "
                "SteadyStateSummary.xlsx, FullDurationSummary.xlsx, or "
                "AverageTransactionResponseTime.csv."
            )

        from app.pts.pts_analyze_lr import load_csv_from_blob, load_http_responses_from_blob, load_table_from_blob

        excel_columns = [
            "Transaction Name", "Minimum", "Average", "Maximum",
            "Std. Deviation", "95 Percent", "Pass", "Fail", "Stop",
        ]
        csv_columns = {
            "AverageTransactionResponseTime.csv": [
                "Transaction Name", "Transaction Response Time", "Transaction End Status", "Count",
            ],
        }

        for filename in sorted(found_names):
            blob_name = f"pts/{session_id}/loadrunner/{filename}"
            if filename == "HTTPResponsesperSecond.csv":
                dataframe = await load_http_responses_from_blob(
                    blob_connection_string=AZURE_CONN_STR,
                    container_name=AZURE_CONTAINER,
                    blob_name=blob_name,
                )
            elif filename.endswith((".xlsx", ".xls")):
                dataframe = await load_table_from_blob(
                    blob_connection_string=AZURE_CONN_STR,
                    container_name=AZURE_CONTAINER,
                    blob_name=blob_name,
                    target_cols=excel_columns,
                )
            else:
                dataframe = await load_csv_from_blob(
                    blob_connection_string=AZURE_CONN_STR,
                    container_name=AZURE_CONTAINER,
                    blob_name=blob_name,
                    usecols=csv_columns.get(filename),
                )

            if dataframe is None or not hasattr(dataframe, "columns"):
                raise ValueError(f"{filename} did not produce a readable table.")

        logger.info("Uploaded file validation passed for session %s", session_id)
        state["status"] = "validated"
        return state
    except Exception as error:
        error_text = str(error)
        user_friendly_msg = _format_file_parse_error(filename, error)
        logger.error("Uploaded file validation failed for session %s: %s", session_id, error, exc_info=True)
        fail_progress(session_id, error_message=user_friendly_msg)
        state["status"] = "failed"
        state["error_message"] = user_friendly_msg
        state["analysis_result"] = {"error": user_friendly_msg, "file": filename}
        return state


def node_summary(state: PTSState) -> PTSState:
    """Generate comprehensive summary from analysis results with tables"""
    logger.info("Generating comprehensive summary with LoadRunner and Dynatrace tables")
    state["summary"] = summarize_analysis(state["analysis_result"])
    logger.info(f"Summary generated: {len(state['summary'])} characters")
    
    # Generate condensed frontend summary (high-level only, no tables)
    from app.pts.pts_report import generate_condensed_frontend_summary
    state["condensed_summary"] = generate_condensed_frontend_summary(state["analysis_result"], state["summary"])
    logger.info(f"Condensed summary generated: {len(state['condensed_summary'])} characters")
    
    return state


def node_recommend(state: PTSState) -> PTSState:
    """Generate recommendations based on analysis with structured priority system
    
    Note: This extracts the same recommendations that are in the condensed_summary's
    "Recommended Actions" section, but formats them as a simple list for backward
    compatibility with the frontend API.
    """
    from app.pts.pts_progress_manager import update_progress
    
    session_id = state["session_id"]
    update_progress(session_id, "Generating Recommendations", "Creating prioritized performance recommendations")
    logger.info("Generating recommendations with priority classification")
    
    # Extract key metrics for recommendations
    # Structure: {"priority": "HIGH/MEDIUM/LOW", "category": "ERROR/SLA/RESOURCE/COMPARISON", "message": "..."}
    recommendations = []
    analysis_result = state.get("analysis_result", {})
    
    # LoadRunner-based recommendations
    if "loadrunner" in analysis_result:
        lr = analysis_result["loadrunner"]
        if lr and isinstance(lr, dict):
            summary_table = lr.get("summary_table", [])
            
            # Detect which percentile column is present in the data
            import re
            percentile_key = "95 Percent"  # default
            if summary_table and len(summary_table) > 0:
                sample_txn = summary_table[0]
                for key in sample_txn.keys():
                    if 'percent' in str(key).lower() or 'percentile' in str(key).lower():
                        if re.search(r'\\d+', str(key)):
                            percentile_key = key
                            break
            
            # Priority 1: Critical Error Rates (highest priority)
            for txn in summary_table:
                error_status = txn.get("Error_Status", "OK")
                
                if error_status == "Critical":
                    txn_name = txn.get("Transaction", "Unknown")
                    error_rate = txn.get("Error_Rate", 0)
                    acceptable_rate = txn.get("Acceptable_Error_Rate", 2.0)
                    error_deviation = txn.get("Error_Deviation", "")
                    fail_count = txn.get("Fail", 0)
                    total_count = txn.get("Total", 0)
                    
                    recommendations.append({
                        "priority": "HIGH",
                        "category": "ERROR_RATE",
                        "transaction": txn_name,
                        "message": f"CRITICAL: {txn_name} has {error_rate:.1f}% error rate (acceptable: {acceptable_rate:.1f}%, deviation: {error_deviation}) - {fail_count}/{total_count} transactions failed. Immediate investigation required."
                    })
            
            # Priority 2: SLA Failures with High Error Rates
            for txn in summary_table:
                sla_met = txn.get("SLA Met")
                error_status = txn.get("Error_Status", "OK")
                
                if sla_met == "No" and error_status in ["Critical", "Warning"]:
                    txn_name = txn.get("Transaction", "Unknown")
                    avg_time = txn.get("Average", 0)
                    p95_time = txn.get(percentile_key, 0)  # Use detected percentile column
                    sla = txn.get("Response Time SLA", 0)
                    error_rate = txn.get("Error_Rate", 0)
                    
                    recommendations.append({
                        "priority": "HIGH",
                        "category": "SLA_AND_ERROR",
                        "transaction": txn_name,
                        "message": f"HIGH PRIORITY: {txn_name} failing both SLA and error rate - Response time: {p95_time:.2f}s (SLA: {sla}s), Error rate: {error_rate:.1f}%. Optimize transaction performance and investigate failures."
                    })
            
            # Priority 3: Warning Error Rates
            for txn in summary_table:
                error_status = txn.get("Error_Status", "OK")
                
                if error_status == "Warning":
                    txn_name = txn.get("Transaction", "Unknown")
                    error_rate = txn.get("Error_Rate", 0)
                    acceptable_rate = txn.get("Acceptable_Error_Rate", 2.0)
                    error_deviation = txn.get("Error_Deviation", "")
                    fail_count = txn.get("Fail", 0)
                    
                    recommendations.append({
                        "priority": "MEDIUM",
                        "category": "ERROR_RATE",
                        "transaction": txn_name,
                        "message": f"WARNING: {txn_name} has {error_rate:.1f}% error rate (acceptable: {acceptable_rate:.1f}%, deviation: {error_deviation}) - {fail_count} failures detected. Monitor closely and review error logs."
                    })
            
            # Priority 4: SLA Failures (without high error rates)
            for txn in summary_table:
                sla_met = txn.get("SLA Met")
                error_status = txn.get("Error_Status", "OK")
                
                if sla_met == "No" and error_status == "OK":
                    txn_name = txn.get("Transaction", "Unknown")
                    avg_time = txn.get("Average", 0)
                    p95_time = txn.get(percentile_key, 0)  # Use detected percentile column
                    sla = txn.get("Response Time SLA", 0)
                    achieved_tps = txn.get("Achieved Throughput in API(TPS)", 0)
                    expected_tps = txn.get("Expected Throughput in API(TPS)", 0)
                    
                    # Check if it's a bottleneck (low TPS + high response time)
                    if expected_tps > 0 and achieved_tps < (expected_tps * 0.8):
                        recommendations.append({
                            "priority": "HIGH",
                            "category": "BOTTLENECK",
                            "transaction": txn_name,
                            "message": f"BOTTLENECK DETECTED: {txn_name} - Response time {p95_time:.2f}s exceeds SLA ({sla}s) AND throughput is {achieved_tps:.2f} TPS (expected: {expected_tps:.2f} TPS). Application performance optimization required."
                        })
                    else:
                        recommendations.append({
                            "priority": "MEDIUM",
                            "category": "SLA",
                            "transaction": txn_name,
                            "message": f"Optimize {txn_name} - 95th percentile response time ({p95_time:.2f}s) exceeds SLA ({sla}s). Review query performance and caching strategies."
                        })
            
            # Priority 5: Steady State vs Full Duration Comparison Issues
            if "steady_vs_full_comparison" in lr:
                comparison = lr["steady_vs_full_comparison"]
                if comparison and comparison.get("has_issues_outside_steady_state"):
                    llm_analysis = comparison.get("llm_analysis", {})
                    
                    # Use LLM recommendations if available
                    if llm_analysis and llm_analysis.get("recommendations"):
                        for rec in llm_analysis.get("recommendations", [])[:3]:
                            recommendations.append({
                                "priority": "MEDIUM",
                                "category": "STEADY_STATE_COMPARISON",
                                "transaction": None,
                                "message": f"Steady State Issue: {rec}"
                            })
                    else:
                        # Fallback to rule-based
                        issue_desc = comparison.get("issue_description", "Issues detected")
                        recommendations.append({
                            "priority": "MEDIUM",
                            "category": "STEADY_STATE_COMPARISON",
                            "transaction": None,
                            "message": f"Performance variation detected: {issue_desc}"
                        })
                        
                        # Add specific transaction issues
                        for txn_diff in comparison.get("transactions_with_differences", [])[:3]:
                            txn_name = txn_diff.get("transaction")
                            issues = txn_diff.get("issues", [])
                            if issues:
                                recommendations.append({
                                    "priority": "LOW",
                                    "category": "STEADY_STATE_COMPARISON",
                                    "transaction": txn_name,
                                    "message": f"{txn_name} ramp-up/ramp-down variance: {issues[0]}"
                                })
    
    # Dynatrace-based recommendations
    if "dynatrace" in analysis_result:
        dt = analysis_result["dynatrace"]
        if dt and isinstance(dt, dict):
            resource_report = dt.get("resource_utilization_report", {})
            table_data = resource_report.get("table_data", [])
            
            for service in table_data:
                service_name = service.get("service_name", "Unknown")
                avg_cpu = service.get("avg_cpu_percent", 0)
                avg_memory = service.get("avg_memory_percent", 0)
                peak_cpu = service.get("peak_cpu_percent", 0)
                peak_memory = service.get("peak_memory_percent", 0)
                
                # Critical CPU recommendations
                if avg_cpu > 80:
                    recommendations.append({
                        "priority": "HIGH",
                        "category": "RESOURCE_CPU",
                        "transaction": None,
                        "message": f"Critical: Scale up {service_name} - CPU utilization at {avg_cpu:.0f}% average (peak: {peak_cpu:.0f}%). Infrastructure bottleneck detected."
                    })
                elif avg_cpu > 70:
                    recommendations.append({
                        "priority": "MEDIUM",
                        "category": "RESOURCE_CPU",
                        "transaction": None,
                        "message": f"Monitor {service_name} - CPU utilization approaching limits ({avg_cpu:.0f}% avg, {peak_cpu:.0f}% peak). Consider scaling before production."
                    })
                
                # Critical memory recommendations
                if avg_memory > 80:
                    recommendations.append({
                        "priority": "HIGH",
                        "category": "RESOURCE_MEMORY",
                        "transaction": None,
                        "message": f"Critical: Increase memory allocation for {service_name} - Memory at {avg_memory:.0f}% average (peak: {peak_memory:.0f}%). Risk of OOM errors."
                    })
                elif avg_memory > 70:
                    recommendations.append({
                        "priority": "MEDIUM",
                        "category": "RESOURCE_MEMORY",
                        "transaction": None,
                        "message": f"Consider memory optimization for {service_name} - Usage at {avg_memory:.0f}% (peak: {peak_memory:.0f}%). Monitor for memory leaks."
                    })
    
    # Azure Insights-based recommendations
    if "azure" in analysis_result or "azure_insights" in analysis_result:
        azure = analysis_result.get("azure") or analysis_result.get("azure_insights", {})
        if azure and isinstance(azure, dict):
            # Check for high failure rates
            if azure.get("metrics"):
                metrics = azure.get("metrics", {})
                failed_requests = metrics.get("failed_requests", 0)
                total_requests = metrics.get("total_requests", 1)
                
                if total_requests > 0:
                    failure_rate = (failed_requests / total_requests) * 100
                    if failure_rate > 5:
                        recommendations.append({
                            "priority": "HIGH",
                            "category": "DATABASE_FAILURE",
                            "transaction": None,
                            "message": f"Critical: High failure rate in Azure Cosmos DB - {failure_rate:.1f}% of requests failing. Check throttling and RU consumption."
                        })
                    elif failure_rate > 1:
                        recommendations.append({
                            "priority": "MEDIUM",
                            "category": "DATABASE_FAILURE",
                            "transaction": None,
                            "message": f"Monitor database failures - {failure_rate:.1f}% failure rate detected. Review query patterns and indexing."
                        })
                
                # Check for exceptions
                exceptions = metrics.get("exceptions", 0)
                if exceptions > 100:
                    recommendations.append({
                        "priority": "MEDIUM",
                        "category": "APPLICATION_ERROR",
                        "transaction": None,
                        "message": f"Investigate application exceptions - {exceptions} exceptions recorded during test. Review error logs."
                    })
            
            # Check dependency performance
            if azure.get("dependencies"):
                for dep in azure.get("dependencies", []):
                    success_rate = dep.get("success_rate_percent", 100)
                    if success_rate < 95:
                        dep_name = dep.get("name", "Unknown")
                        recommendations.append({
                            "priority": "MEDIUM",
                            "category": "DEPENDENCY",
                            "transaction": None,
                            "message": f"Check {dep_name} dependency - Success rate at {success_rate:.1f}%. Verify external service health."
                        })
    
    # HTTP Response Error-based recommendations (NEW)
    if "http_responses" in analysis_result:
        http_data = analysis_result["http_responses"]
        if http_data and isinstance(http_data, dict):
            aggregated_errors = http_data.get("aggregated_errors", [])
            
            if aggregated_errors:
                # Categorize errors by severity
                critical_5xx_errors = [e for e in aggregated_errors if e.get("Error_Type", "").startswith("5")]
                client_4xx_errors = [e for e in aggregated_errors if e.get("Error_Type", "").startswith("4")]
                
                # Priority 1: Critical 5xx Server Errors (highest priority)
                for error in critical_5xx_errors:
                    script_name = error.get("Script_Name", "Unknown")
                    error_type = error.get("Error_Type", "Unknown")
                    error_count = error.get("Error_Count", 0)
                    hosts = error.get("Host_Names", "N/A")
                    
                    recommendations.append({
                        "priority": "HIGH",
                        "category": "HTTP_ERROR_5XX",
                        "transaction": script_name,
                        "message": f"CRITICAL: {script_name} returning {error_type} errors ({error_count} occurrences) on hosts: {hosts}. Server-side failure requiring immediate investigation."
                    })
                
                # Priority 2: Frequent 4xx Client Errors (medium priority)
                for error in client_4xx_errors:
                    script_name = error.get("Script_Name", "Unknown")
                    error_type = error.get("Error_Type", "Unknown")
                    error_count = error.get("Error_Count", 0)
                    
                    # Only flag if error count is significant (> 10 occurrences)
                    if error_count > 10:
                        recommendations.append({
                            "priority": "MEDIUM",
                            "category": "HTTP_ERROR_4XX",
                            "transaction": script_name,
                            "message": f"WARNING: {script_name} has {error_count} {error_type} errors. Review request validation, authentication, or resource access permissions."
                        })
                    elif error_count > 0:
                        recommendations.append({
                            "priority": "LOW",
                            "category": "HTTP_ERROR_4XX",
                            "transaction": script_name,
                            "message": f"{script_name} has {error_count} {error_type} errors. Monitor for patterns or increases."
                        })
            
            # Extract LLM-generated recommendations from HTTP error analysis
            llm_insights = http_data.get("llm_insights", {})
            if llm_insights and llm_insights.get("recommendations"):
                for rec in llm_insights.get("recommendations", []):
                    # Extract priority from markers like "(Critical, System-wide, Production-blocking)"
                    import re
                    priority_match = re.search(r'\(([^,)]+),', rec)
                    
                    if priority_match:
                        priority_text = priority_match.group(1).strip().lower()
                        if priority_text == "critical":
                            priority = "HIGH"
                        elif priority_text == "high":
                            priority = "HIGH"
                        elif priority_text == "medium":
                            priority = "MEDIUM"
                        elif priority_text == "low":
                            priority = "LOW"
                        else:
                            # Fallback to keyword analysis
                            rec_lower = rec.lower()
                            if any(word in rec_lower for word in ["critical", "production-blocking", "immediate", "urgent"]):
                                priority = "HIGH"
                            elif any(word in rec_lower for word in ["high", "important", "significant"]):
                                priority = "HIGH"
                            else:
                                priority = "MEDIUM"
                    else:
                        # No explicit marker, use keyword analysis
                        rec_lower = rec.lower()
                        if any(word in rec_lower for word in ["critical", "production-blocking", "immediate", "urgent"]):
                            priority = "HIGH"
                        elif any(word in rec_lower for word in ["high", "important", "significant"]):
                            priority = "HIGH"
                        elif any(word in rec_lower for word in ["medium", "moderate"]):
                            priority = "MEDIUM"
                        else:
                            priority = "MEDIUM"
                    
                    recommendations.append({
                        "priority": priority,
                        "category": "HTTP_ERROR_LLM",
                        "transaction": None,
                        "message": rec
                    })
    
    # Error per Second-based recommendations (NEW)
    if "errors_per_second" in analysis_result:
        eps_data = analysis_result["errors_per_second"]
        if eps_data and isinstance(eps_data, dict):
            # Extract LLM-generated recommendations from Error per Second analysis
            llm_insights = eps_data.get("llm_insights", {})
            if llm_insights and llm_insights.get("recommendations"):
                for rec in llm_insights.get("recommendations", []):
                    # Extract priority from markers like "(Critical, System-wide, Production-blocking)"
                    import re
                    priority_match = re.search(r'\(([^,)]+),', rec)
                    
                    if priority_match:
                        priority_text = priority_match.group(1).strip().lower()
                        if priority_text == "critical":
                            priority = "HIGH"
                        elif priority_text == "high":
                            priority = "HIGH"
                        elif priority_text == "medium":
                            priority = "MEDIUM"
                        elif priority_text == "low":
                            priority = "LOW"
                        else:
                            # Fallback to keyword analysis
                            rec_lower = rec.lower()
                            if any(word in rec_lower for word in ["critical", "production-blocking", "immediate", "urgent"]):
                                priority = "HIGH"
                            elif any(word in rec_lower for word in ["high", "important", "significant"]):
                                priority = "HIGH"
                            else:
                                priority = "MEDIUM"
                    else:
                        # No explicit marker, use keyword analysis
                        rec_lower = rec.lower()
                        if any(word in rec_lower for word in ["critical", "production-blocking", "immediate", "urgent"]):
                            priority = "HIGH"
                        elif any(word in rec_lower for word in ["high", "important", "significant"]):
                            priority = "HIGH"
                        elif any(word in rec_lower for word in ["medium", "moderate"]):
                            priority = "MEDIUM"
                        else:
                            priority = "MEDIUM"
                    
                    recommendations.append({
                        "priority": priority,
                        "category": "ERROR_PER_SECOND_LLM",
                        "transaction": None,
                        "message": rec
                    })
    
    # LoadRunner LLM-generated recommendations (NEW)
    if "loadrunner" in analysis_result:
        lr = analysis_result["loadrunner"]
        if lr and isinstance(lr, dict):
            # Extract LLM recommendations if available
            if lr.get("recommendations"):
                for rec in lr.get("recommendations", []):
                    rec_lower = rec.lower()
                    if any(word in rec_lower for word in ["critical", "production-blocking", "immediate", "urgent"]):
                        priority = "HIGH"
                    elif any(word in rec_lower for word in ["high", "important", "significant"]):
                        priority = "HIGH"
                    elif any(word in rec_lower for word in ["medium", "moderate"]):
                        priority = "MEDIUM"
                    else:
                        priority = "MEDIUM"
                    
                    recommendations.append({
                        "priority": priority,
                        "category": "LOADRUNNER_LLM",
                        "transaction": None,
                        "message": rec
                    })
    
    # Dynatrace LLM-generated recommendations (NEW)
    if "dynatrace" in analysis_result:
        dt = analysis_result["dynatrace"]
        if dt and isinstance(dt, dict):
            resource_report = dt.get("resource_utilization_report", {})
            if resource_report.get("recommendations"):
                for rec in resource_report.get("recommendations", []):
                    rec_lower = rec.lower()
                    if any(word in rec_lower for word in ["critical", "production-blocking", "immediate", "urgent"]):
                        priority = "HIGH"
                    elif any(word in rec_lower for word in ["high", "important", "significant"]):
                        priority = "HIGH"
                    elif any(word in rec_lower for word in ["medium", "moderate"]):
                        priority = "MEDIUM"
                    else:
                        priority = "MEDIUM"
                    
                    recommendations.append({
                        "priority": priority,
                        "category": "DYNATRACE_LLM",
                        "transaction": None,
                        "message": rec
                    })
    
    # Sort recommendations by priority (HIGH -> MEDIUM -> LOW)
    priority_order = {"HIGH": 1, "MEDIUM": 2, "LOW": 3}
    sorted_recommendations = sorted(recommendations, key=lambda x: priority_order.get(x["priority"], 4))
    
    # Deduplicate recommendations based on message similarity
    # Remove duplicates while preserving the highest priority version
    seen_messages = {}
    deduplicated_recommendations = []
    
    for rec in sorted_recommendations:
        # Normalize message for comparison (remove priority markers, lowercase, strip)
        message = rec["message"]
        # Remove priority markers like "(Critical, System-wide, Production-blocking)"
        import re
        clean_message = re.sub(r'\s*\([^)]*\)\s*$', '', message)
        # Further normalize: lowercase, remove extra whitespace
        normalized = ' '.join(clean_message.lower().split())
        
        # Check if we've seen a very similar message
        if normalized not in seen_messages:
            seen_messages[normalized] = rec
            deduplicated_recommendations.append(rec)
        else:
            # Keep the higher priority version
            existing = seen_messages[normalized]
            if priority_order.get(rec["priority"], 4) < priority_order.get(existing["priority"], 4):
                # Replace with higher priority version
                seen_messages[normalized] = rec
                # Remove old version and add new one
                deduplicated_recommendations = [r for r in deduplicated_recommendations if r != existing]
                deduplicated_recommendations.append(rec)
    
    # Re-sort after deduplication
    deduplicated_recommendations = sorted(deduplicated_recommendations, key=lambda x: priority_order.get(x["priority"], 4))
    
    # Format for output (maintain backward compatibility with simple string list)
    formatted_recommendations = []
    for rec in deduplicated_recommendations:
        # Remove priority markers from message like "(Critical, System-wide, Production-blocking)"
        import re
        message = rec["message"]
        clean_message = re.sub(r'\s*\([^)]*\)\s*$', '', message).strip()
        
        # Add consistent priority prefix
        priority_prefix = f"[{rec['priority']}]" if rec["priority"] != "LOW" else ""
        formatted_recommendations.append(f"{priority_prefix} {clean_message}".strip())
    
    # Store both structured and formatted versions
    state["recommendation"] = formatted_recommendations if formatted_recommendations else ["✓ No critical recommendations - System performing within acceptable limits"]
    state["structured_recommendations"] = deduplicated_recommendations  # Keep structured version for future use
    
    logger.info(f"Generated {len(formatted_recommendations)} deduplicated recommendations (from {len(sorted_recommendations)} total): {sum(1 for r in deduplicated_recommendations if r['priority'] == 'HIGH')} HIGH, {sum(1 for r in deduplicated_recommendations if r['priority'] == 'MEDIUM')} MEDIUM, {sum(1 for r in deduplicated_recommendations if r['priority'] == 'LOW')} LOW")
    return state


def node_report(state: PTSState) -> PTSState:
    """Generate final HTML report and save to blob storage"""
    from app.pts.pts_progress_manager import update_progress
    
    session_id = state["session_id"]
    update_progress(session_id, "Creating HTML Report", "Generating comprehensive HTML report")
    logger.info(f"=== ENTERING node_report for session {state['session_id']} ===")
    
    # Log analysis result structure
    analysis_result = state.get("analysis_result", {})
    logger.info(f"Analysis result keys: {list(analysis_result.keys())}")
    if "loadrunner" in analysis_result:
        lr_data = analysis_result["loadrunner"]
        logger.info(f"LoadRunner data type: {type(lr_data)}")
        if isinstance(lr_data, dict):
            logger.info(f"LoadRunner keys: {list(lr_data.keys())}")
            summary_table = lr_data.get("summary_table", {})
            logger.info(f"Summary table type: {type(summary_table)}, size: {len(summary_table) if summary_table else 0}")
    
    # Generate HTML report using pts_report.py
    try:
        logger.info("Calling generate_html_report...")
        html_report = generate_html_report(
            state["analysis_result"], 
            session_id,
            sla_data=state.get("sla_data"),
            condensed_summary=state.get("condensed_summary")  # Pass pre-generated condensed summary
        )
        state["report"] = html_report
        logger.info(f"HTML report generated: {len(html_report)} characters")
        
        # Save HTML report to blob storage
        from azure.storage.blob import BlobServiceClient, generate_blob_sas, BlobSasPermissions
        from datetime import datetime, timedelta
        
        logger.info("Connecting to Azure Blob Storage...")
        blob_service = BlobServiceClient.from_connection_string(AZURE_CONN_STR)
        container_client = blob_service.get_container_client(AZURE_CONTAINER)
        
        # Save in the same folder as the session data
        update_progress(session_id, "Uploading Report to Blob Storage", "Saving report and artifacts")
        blob_name = f"pts/{session_id}/reports/{session_id}_performance_report.html"
        logger.info(f"Uploading HTML report to blob: {blob_name}")
        blob_client = container_client.get_blob_client(blob_name)
        
        # Upload HTML as bytes with proper content settings
        from azure.storage.blob import ContentSettings
        content_settings = ContentSettings(content_type='text/html')
        blob_client.upload_blob(html_report.encode('utf-8'), overwrite=True, content_settings=content_settings)
        logger.info(f"✓ Blob uploaded successfully")
        
        # Generate SAS URL with read permission (valid for 7 days)
        sas_token = generate_blob_sas(
            account_name=blob_service.account_name,
            container_name=AZURE_CONTAINER,
            blob_name=blob_name,
            account_key=blob_service.credential.account_key,
            permission=BlobSasPermissions(read=True),
            expiry=datetime.utcnow() + timedelta(days=7)
        )
        
        # Generate SAS URL
        report_url = f"https://{blob_service.account_name}.blob.core.windows.net/{AZURE_CONTAINER}/{blob_name}?{sas_token}"
        state["report_url"] = report_url
        
        logger.info(f"✓ HTML report saved to blob: {blob_name}")
        logger.info(f"✓ Report SAS URL: {report_url[:100]}...")
        
    except Exception as e:
        logger.error(f"✗ ERROR generating/saving HTML report: {e}", exc_info=True)
        state["report"] = None
        state["report_url"] = None
    
    logger.info(f"=== EXITING node_report - report={'set' if state.get('report') else 'None'}, url={'set' if state.get('report_url') else 'None'} ===")
    return state


def node_memory(state: PTSState) -> PTSState:
    """Persist results to MongoDB"""
    logger.info(f"Persisting session {state['session_id']} to memory")
    
    # Store session state in memory for chat access
    from app.pts.pts_memory import store_session_state, get_session_state
    
    # Log what we're storing
    logger.info(f"Storing state with report_url: {state.get('report_url')}")
    
    # IMPORTANT: Preserve existing session data including createdByNUID
    existing_session = get_session_state(state["session_id"])
    
    # Start with existing session data to preserve createdByNUID and other metadata
    if existing_session:
        session_data = existing_session.copy()
        logger.info(f"Preserving existing session data including createdByNUID: {session_data.get('createdByNUID')}")
    else:
        session_data = {}
        logger.warning(f"No existing session data found for {state['session_id']}")
    
    # Update with workflow results (this will not overwrite createdByNUID if it exists)
    session_data.update(dict(state))
    
    # Ensure status is set to completed
    session_data["status"] = "completed"
    
    store_session_state(state["session_id"], session_data)
    
    state["status"] = "completed"
    logger.info(f"Session {state['session_id']} stored and marked as completed with preserved metadata")
    
    return state



def node_memory_failed(state: PTSState) -> PTSState:
    """Persist failed analysis state to MongoDB so the error_message is visible to the frontend"""
    session_id = state["session_id"]
    logger.info(f"Persisting FAILED state for session {session_id} to memory")

    from app.pts.pts_memory import store_session_state, get_session_state

    existing_session = get_session_state(session_id)
    session_data = existing_session.copy() if existing_session else {}
    session_data.update(dict(state))

    # Preserve failed status and error message — do NOT overwrite with "completed"
    session_data["status"] = "failed"
    session_data["error_message"] = state.get("error_message", "Analysis failed")

    store_session_state(session_id, session_data)
    logger.info(f"Session {session_id} stored as failed with error: {session_data['error_message']}")

    return state


def node_chat(state: PTSState) -> PTSState:
    """Handle chat interaction with analysis context"""
    session_id = state["session_id"]
    user_message = state.get("user_message")
    
    if user_message:
        logger.info(f"Processing chat message for session {session_id}")
        
        # Build context from current state
        context = {
            "summary": state.get("summary"),
            "recommendation": state.get("recommendation"),
            "report": state.get("report"),
            "analysis_result": state.get("analysis_result", {})
        }
        
        # Call chat function with context (we'll update this function next)
        from app.pts.pts_chat import chat_with_analysis_context
        chat_response = chat_with_analysis_context(user_message, context)
        
        state["chat_response"] = chat_response
        
        # Update chat history
        if "chat_history" not in state:
            state["chat_history"] = []
        
        state["chat_history"].append({"role": "user", "content": user_message})
        state["chat_history"].append({"role": "assistant", "content": chat_response})
        
        logger.info(f"Chat response generated, history length: {len(state['chat_history'])}")
    
    return state

# ============================================================================
# LangGraph Workflow Builder
# ============================================================================

def should_continue_to_chat(state: PTSState) -> str:
    """Conditional edge: decide whether to go to chat or continue"""
    if state.get("user_message"):
        return "chat"
    return "continue"


def route_after_summarize(state: PTSState) -> str:
    """Route after summarize: memory -> chat or continue to recommend"""
    if state.get("user_message"):
        return "memory_summarize"
    return "recommend"


def route_after_recommend(state: PTSState) -> str:
    """Route after recommend: memory -> chat or continue to generate_report"""
    if state.get("user_message"):
        return "memory_recommend"
    return "generate_report"


def route_after_report(state: PTSState) -> str:
    """Route after generate_report: always go to memory"""
    return "memory_report"


def route_after_analyze(state: PTSState) -> str:
    """Route after analyze: stop at END if analysis failed, otherwise continue to summarize"""
    if state.get("status") == "failed":
        return "memory_failed"
    return "summarize"


def route_after_validation(state: PTSState) -> str:
    """Stop before analysis when uploaded-file validation fails."""
    if state.get("status") == "failed":
        return "memory_failed"
    return "analyze"


def build_pts_graph() -> StateGraph:
    """Build and compile the PTS workflow graph"""
    
    # Create the graph
    workflow = StateGraph(PTSState)
    
    # Add analysis nodes
    workflow.add_node("ingest", node_ingest)
    workflow.add_node("validate_files", node_validate_files)
    workflow.add_node("analyze", node_analyze)
    workflow.add_node("summarize", node_summary)
    workflow.add_node("recommend", node_recommend)
    workflow.add_node("generate_report", node_report)
    
    # Add memory nodes (one for each checkpoint)
    workflow.add_node("memory_summarize", node_memory)
    workflow.add_node("memory_recommend", node_memory)
    workflow.add_node("memory_report", node_memory)
    workflow.add_node("memory_failed", node_memory_failed)
    
    # Add chat nodes (one for each checkpoint)
    workflow.add_node("chat_summarize", node_chat)
    workflow.add_node("chat_recommend", node_chat)
    workflow.add_node("chat_report", node_chat)
    
    # Define the main flow
    workflow.set_entry_point("ingest")
    workflow.add_edge("ingest", "validate_files")
    workflow.add_conditional_edges(
        "validate_files",
        route_after_validation,
        {
            "memory_failed": "memory_failed",
            "analyze": "analyze",
        }
    )
    workflow.add_conditional_edges(
        "analyze",
        route_after_analyze,
        {
            "memory_failed": "memory_failed",
            "summarize": "summarize"
        }
    )
    workflow.add_edge("memory_failed", END)
    
    # After summarize: conditional routing
    workflow.add_conditional_edges(
        "summarize",
        route_after_summarize,
        {
            "memory_summarize": "memory_summarize",
            "recommend": "recommend"
        }
    )
    
    # Memory -> Chat -> END (for summarize checkpoint)
    workflow.add_conditional_edges(
        "memory_summarize",
        should_continue_to_chat,
        {
            "chat": "chat_summarize",
            "continue": "recommend"
        }
    )
    workflow.add_edge("chat_summarize", END)
    
    # After recommend: conditional routing
    workflow.add_conditional_edges(
        "recommend",
        route_after_recommend,
        {
            "memory_recommend": "memory_recommend",
            "generate_report": "generate_report"
        }
    )
    
    # Memory -> Chat -> END (for recommend checkpoint)
    workflow.add_conditional_edges(
        "memory_recommend",
        should_continue_to_chat,
        {
            "chat": "chat_recommend",
            "continue": "generate_report"
        }
    )
    workflow.add_edge("chat_recommend", END)
    
    # After generate_report: always go to memory
    workflow.add_edge("generate_report", "memory_report")
    
    # Memory -> Chat -> END (for report checkpoint)
    workflow.add_conditional_edges(
        "memory_report",
        should_continue_to_chat,
        {
            "chat": "chat_report",
            "continue": END
        }
    )
    workflow.add_edge("chat_report", END)
    
    return workflow


# Build the graph once at module level
# We'll compile it with checkpointer in run_pts_workflow
pts_graph = build_pts_graph()

# ============================================================================
# Main Workflow Entry Point
# ============================================================================

async def run_pts_workflow(
    session_id: str, 
    user_message: Optional[str] = None,
    thread_id: Optional[str] = None,
    expected_throughput: float = 1.0,
    progress_id: Optional[str] = None
) -> Dict[str, Any]:
    """
    Main entry point for PTS workflow using LangGraph.
    
    Args:
        session_id: Unique session identifier
        user_message: Optional chat message (triggers chat node)
        thread_id: Optional thread ID for checkpointing (defaults to session_id)
        expected_throughput: Expected TPS for analysis
        
    Returns:
        Dict containing analysis results and workflow state
    """
    
    logger.info(f"Starting PTS workflow for session: {session_id}, {progress_id}")
    
    # Initialize progress tracking
    try:
        metadata = {
            "session_id": session_id,
            "expected_throughput": expected_throughput,
            "user_message": user_message,
            "progress_id": progress_id
        }
        initialize_progress(session_id, metadata, progress_id=progress_id)
        logger.info(f"Initialized progress tracking for session {session_id} with progress_id {progress_id}")
    except Exception as e:
        logger.error(f"Failed to initialize progress tracking: {e}")
        # Continue anyway - progress tracking is not critical
    
    # Check if there's existing session state (e.g., SLA data from user confirmation)
    from app.pts.pts_memory import get_session_state,  store_session_state
    existing_state = get_session_state(session_id)
    
    # Log SLA data source for debugging
    if existing_state and existing_state.get("sla_data"):
        logger.info(f"Using SLA data from session state for session {session_id}")
        logger.info(f"SLA data has {len(existing_state.get('sla_data', {}).get('tps', {}))} TPS values, "
                   f"{len(existing_state.get('sla_data', {}).get('response_time_sla', {}))} Response Time SLA values")
    
    # Initialize state
    initial_state: PTSState = {
        "session_id": session_id,
        "lr_blobs": {},
        "dt_blobs": {},
        "azure_blobs": {},
        "sla_blob": existing_state.get("sla_blob") if existing_state else None,
        "found_files": [],
        "missing_files": [],
        "analysis_result": {},
        "expected_throughput": expected_throughput,
        "sla_data": existing_state.get("sla_data") if existing_state else None,
        "sla_confirmed": existing_state.get("sla_confirmed", False) if existing_state else False,
        "summary": None,
        "condensed_summary": None,  # Initialize condensed_summary
        "recommendation": None,
        "structured_recommendations": None,  # Initialize structured_recommendations
        "report": None,
        "report_url": None,  # Initialize report_url
        "chat_history": [],
        "user_message": user_message,
        "chat_response": None,
        "status": "started",
        "error_message": None
    }
    
    # Use session_id as thread_id if not provided
    if thread_id is None:
        thread_id = session_id
    
    # Configuration for checkpointing
    config = {
        "configurable": {
            "thread_id": thread_id
        }
    }
    
    try:
        # Initialize without checkpointer for now (MongoDB compatibility issue)
        # Fix MongoCheckpointSaver compatibility with LangGraph
        app = pts_graph.compile()
        
        # Invoke the graph
        logger.info(f"Invoking LangGraph workflow for session {session_id}")
        final_state = await app.ainvoke(initial_state, config)
        
        logger.info(f"Workflow completed for session {session_id}, status: {final_state.get('status')}")
        
        # Update progress to Finalizing stage before completion
        try:
            from app.pts.pts_progress_manager import update_progress
            update_progress(session_id, "Finalizing", 13)
        except Exception as prog_err:
            logger.error(f"Failed to update progress to Finalizing: {prog_err}")
        
        # Check if no files were found (handle edge case)
        if not final_state.get("found_files"):
            # Mark as completed even if no files found
            try:
                complete_progress(session_id, result_urls=None)
            except Exception as prog_err:
                logger.error(f"Failed to complete progress: {prog_err}")
            
            return {
                "status": "no_files_found",
                "session_id": session_id,
                "missing_files": final_state.get("missing_files", []),
                "analysis_result": {}
            }
        
        # Format response for API
        result = {
            "session_id": session_id,
            "status": final_state.get("status", "completed"),
            "found_files": final_state.get("found_files", []),
            "missing_files": final_state.get("missing_files", []),
            "analysis_result": final_state.get("analysis_result", {}),
            "summary": final_state.get("summary"),
            "condensed_summary": final_state.get("condensed_summary"),  # Add condensed summary for frontend
            "recommendation": final_state.get("recommendation"),
            "report": final_state.get("report"),
            "report_url": final_state.get("report_url"),  # Include report URL
            "chat_response": final_state.get("chat_response"),
            "chat_history": final_state.get("chat_history", [])
        }
        
        logger.info(f"Final result keys: {result.keys()}")
        logger.info(f"Report URL: {result.get('report_url')}")
        if "dynatrace" in result.get("analysis_result", {}):
            logger.info(f"Dynatrace data included in result")
        
        # Mark progress as completed or failed based on final state
        try:
            if final_state.get("status") == "failed":
                error_msg = final_state.get("error_message", "Analysis failed")
                logger.info(f"Marking progress as failed for session {session_id}: {error_msg}")
                fail_progress(session_id, error_message=error_msg)
            else:
                logger.info(f"Attempting to complete progress tracking for session {session_id}")
                result_urls = {
                    "result_blob_url": final_state.get("report_url"),
                    "report_blob_url": final_state.get("report_url")
                }
                complete_progress(session_id, result_urls=result_urls)
                logger.info(f"Progress tracking completed for session {session_id}")
        except Exception as prog_err:
            logger.error(f"Failed to update progress tracking: {prog_err}", exc_info=True)
        
        logger.info(f"About to return result for session {session_id}")
        logger.info(f"Result size check - summary length: {len(str(result.get('summary', '')))}, report length: {len(str(result.get('report', '')))}")
        return result
        
    except Exception as e:
        logger.error(f"Error in PTS workflow for session {session_id}: {e}", exc_info=True)
        
        # Mark progress as failed
        try:
            import traceback
            fail_progress(
                session_id,
                error_message=str(e),
                stack_trace=traceback.format_exc()
            )
            logger.info(f"Progress tracking marked as failed for session {session_id}")
            session_state = get_session_state(session_id) or {"session_id": session_id}
            session_state["status"] = "failed"
            session_state["error_message"] = str(e)
            store_session_state(session_id, session_state)
        except Exception as prog_err:
            logger.error(f"Failed to mark progress as failed: {prog_err}")
        
        return {
            "status": "error",
            "session_id": session_id,
            "error": str(e),
            "analysis_result": {}
        }


async def get_workflow_state(thread_id: str) -> Optional[Dict[str, Any]]:
    """
    Get the current state of a workflow by thread_id.
    Useful for inspecting workflow progress or resuming.
    
    Args:
        thread_id: Thread ID (usually session_id)
        
    Returns:
        Current workflow state or None if not found
    """
    try:
        checkpointer = MongoCheckpointSaver(
            connection_string=global_config.AZURE_COSMOS_STRING,
            db_name=global_config.COSMOS_DB_NAME,
            collection_name="pts_checkpoints"
        )
        app = pts_graph.compile(checkpointer=checkpointer)
        config = {"configurable": {"thread_id": thread_id}}
        state = app.get_state(config)
        return state.values if state else None
        
    except Exception as e:
        logger.error(f"Error getting workflow state for thread {thread_id}: {e}")
        return None


async def continue_workflow(thread_id: str, user_message: str) -> Dict[str, Any]:
    """
    Continue an existing workflow with a new chat message.
    Resumes from the last checkpoint.
    
    Args:
        thread_id: Thread ID (usually session_id)
        user_message: New chat message
        
    Returns:
        Updated workflow state
    """
    try:
        checkpointer = MongoCheckpointSaver(
            connection_string=global_config.AZURE_COSMOS_STRING,
            db_name=global_config.COSMOS_DB_NAME,
            collection_name="pts_checkpoints"
        )
        app = pts_graph.compile(checkpointer=checkpointer)
        config = {"configurable": {"thread_id": thread_id}}
        
        # Get current state
        current_state = app.get_state(config)
        if not current_state:
            raise ValueError(f"No workflow found for thread {thread_id}")
        
        # Update with new message
        current_state.values["user_message"] = user_message
        
        # Continue from checkpoint
        final_state = await app.ainvoke(None, config)
        
        return final_state.values
        
    except Exception as e:
        logger.error(f"Error continuing workflow for thread {thread_id}: {e}")
        raise
"""
PTS HTML Report Generator
Generates clean HTML reports for performance test analysis
"""

from typing import Dict, Any
import logging
from datetime import datetime
import json
import markdown

from pts_analysis.output.report_generator import generate_sla_section_html

logger = logging.getLogger(__name__)


def generate_html_report(analysis_result: Dict[str, Any], session_id: str, sla_data: Dict[str, Any] = None, condensed_summary: str = None) -> str:
    """
    Generate HTML report with LLM-generated high-level summary
    
    Args:
        analysis_result: Dictionary with loadrunner, dynatrace, azure data
        session_id: Session identifier
        sla_data: SLA configuration data
        condensed_summary: Pre-generated condensed summary (high-level, no tables)
        
    Returns:
        HTML string
    """
    try:
        logger.info(f"Generating HTML report for session {session_id}")
        logger.info(f"analysis_result keys: {list(analysis_result.keys())}")
        
        # Extract LoadRunner summary table - handle both dict and list
        lr_data = analysis_result.get("loadrunner", {})
        logger.info(f"lr_data type: {type(lr_data)}, keys: {list(lr_data.keys()) if isinstance(lr_data, dict) else 'N/A'}")
        
        # Get summary_table - it's a LIST of transaction dicts
        if isinstance(lr_data, dict):
            lr_table_list = lr_data.get("summary_table", [])
            logger.info(f"summary_table type: {type(lr_table_list)}, length: {len(lr_table_list) if isinstance(lr_table_list, list) else 0}")
            
            # Convert list to dict with transaction names as keys
            if isinstance(lr_table_list, list) and lr_table_list:
                lr_table = {item.get("Transaction", f"Unknown_{i}"): item for i, item in enumerate(lr_table_list)}
                logger.info(f"Converted {len(lr_table_list)} transactions from list to dict")
            elif isinstance(lr_table_list, dict):
                # Already a dict
                lr_table = lr_table_list
            else:
                lr_table = {}
        else:
            lr_table = {}
        
        logger.info(f"Final lr_table type: {type(lr_table)}, entries: {len(lr_table) if isinstance(lr_table, dict) else 0}")
        if lr_table and isinstance(lr_table, dict):
            # Log first transaction for verification
            first_txn_name = list(lr_table.keys())[0] if lr_table else None
            if first_txn_name:
                logger.info(f"Sample transaction: {first_txn_name}")
        else:
            logger.warning(f"lr_table is empty or invalid!")
        
        # Extract steady state vs full duration comparison
        comparison_data = None
        llm_comparison_html = ""
        primary_file_used = None
        has_steady_state = False
        has_full_duration = False
        
        if isinstance(lr_data, dict):
            comparison_data = lr_data.get("steady_vs_full_comparison")
            primary_file_used = lr_data.get("primary_file_used")
            has_steady_state = lr_data.get("has_steady_state", False)
            has_full_duration = lr_data.get("has_full_duration", False)
            
            if comparison_data:
                logger.info(f"Steady vs Full comparison available: {comparison_data.get('has_issues_outside_steady_state')}")
                # Generate dedicated HTML section for LLM comparison analysis
                llm_comparison_html = _build_comparison_analysis_section(comparison_data)
        
        # Generate LLM summary from LoadRunner data with comparison
        llm_summary = _generate_llm_summary(
            lr_table, 
            comparison_data, 
            primary_file_used=primary_file_used,
            has_steady_state=has_steady_state,
            has_full_duration=has_full_duration
        )
        
        # Extract HTTP response data
        http_data = analysis_result.get("http_responses", {})
        http_errors = []
        http_summary = ""
        if isinstance(http_data, dict):
            if "error" in http_data and "not found" in str(http_data["error"]).lower():
                http_summary = "HTTP error file was not provided."
                logger.info("HTTP error file was not provided.")
            elif http_data.get("error_count", 0) > 0:
                http_errors = http_data.get("aggregated_errors", [])
                # Use LLM to generate summary for HTTP errors
                try:
                    http_summary = _generate_http_summary(http_errors)
                except Exception as e:
                    logger.error(f"Error generating LLM HTTP summary: {e}")
                    http_summary = http_data.get("summary", "")
                logger.info(f"HTTP errors: {len(http_errors)} error groups")
            elif http_data.get("error_count", 0) == 0:
                http_summary = "No 4xx or 5xx HTTP errors found."
                logger.info("No 4xx or 5xx HTTP errors found.")
        
        # Extract Error per Second data
        eps_data = analysis_result.get("errors_per_second", {})
        eps_errors = []
        eps_summary = ""
        
        # Debug logging
        logger.info(f"[Report] Error per Second data type: {type(eps_data)}")
        logger.info(f"[Report] Error per Second data keys: {eps_data.keys() if isinstance(eps_data, dict) else 'N/A'}")
        logger.info(f"[Report] Error per Second error_count: {eps_data.get('error_count', 'N/A') if isinstance(eps_data, dict) else 'N/A'}")
        logger.info(f"[Report] Error per Second aggregated_count: {eps_data.get('aggregated_count', 'N/A') if isinstance(eps_data, dict) else 'N/A'}")
        logger.info(f"[Report] Error per Second aggregated_errors length: {len(eps_data.get('aggregated_errors', [])) if isinstance(eps_data, dict) else 'N/A'}")
        
        if isinstance(eps_data, dict):
            if "error" in eps_data and "not found" in str(eps_data["error"]).lower():
                eps_summary = "ErrorsPerSecond file was not provided."
                logger.info("ErrorsPerSecond file was not provided.")
            elif eps_data.get("error_count", 0) > 0:
                eps_errors = eps_data.get("aggregated_errors", [])
                eps_summary = eps_data.get("summary", "")
                logger.info(f"Errors per Second: {len(eps_errors)} error groups")
                if len(eps_errors) > 0:
                    logger.info(f"[Report] First error group sample: {eps_errors[0]}")
            elif eps_data.get("error_count", 0) == 0:
                eps_summary = "No errors found in ErrorsPerSecond file."
                logger.info("No errors found in ErrorsPerSecond file.")

        # Extract Connections/Controller resources data
        connection_control_data = analysis_result.get("connection_control", {})
        connection_control_summary = ""
        connection_control_table_data = []
        connection_event_summary_data = []
        connection_script_summary_data = []
        if isinstance(connection_control_data, dict) and connection_control_data:
            if "error" in connection_control_data and "not found" in str(connection_control_data["error"]).lower():
                connection_control_summary = "ConnectionsPerSecond.csv and/or ControllerandLoadGeneratorsResources.csv were not provided."
            else:
                analytics = connection_control_data.get("analytics", {}) if isinstance(connection_control_data.get("analytics", {}), dict) else {}
                connection_control_table_data = analytics.get("resource_table", []) if isinstance(analytics.get("resource_table", []), list) else []
                connections_analytics = analytics.get("connections", {}) if isinstance(analytics.get("connections", {}), dict) else {}
                connection_event_summary_data = connections_analytics.get("event_summary_table", []) if isinstance(connections_analytics.get("event_summary_table", []), list) else []
                connection_script_summary_data = connections_analytics.get("script_summary_table", []) if isinstance(connections_analytics.get("script_summary_table", []), list) else []
                connection_control_summary = connection_control_data.get("summary", "")
                if not connection_control_summary and (analytics or connection_control_data.get("connections_found") or connection_control_data.get("resources_found")):
                    try:
                        connection_control_summary = _generate_connection_control_summary(connection_control_data)
                    except Exception as e:
                        logger.error(f"Error generating Connections/Resources summary: {e}")
                        observations = analytics.get("observations", []) if isinstance(analytics, dict) else []
                        if observations:
                            connection_control_summary = "\n".join([f"- {obs}" for obs in observations[:5]])
                        else:
                            connection_control_summary = "Connections and controller resource analytics completed."
        else:
            connection_control_summary = "ConnectionsPerSecond.csv and ControllerandLoadGeneratorsResources.csv analysis was not available for this session."
        
        # Extract Dynatrace data
        dt_data = analysis_result.get("dynatrace", {})
        dt_table = []
        if isinstance(dt_data, dict):
            resource_report = dt_data.get("resource_utilization_report", {})
            dt_table = resource_report.get("table_data", [])
            logger.info(f"Dynatrace table_data: {len(dt_table)} services")


        # Robust extraction of trace IDs (accepts top-level or nested dynatrace shapes)
        trace_ids: list = []

        # 1) Top-level keys commonly used
        top_level = analysis_result.get("error_trace_ids") or analysis_result.get("trace_ids")
        if top_level:
            trace_ids = top_level

        # 2) Fallback to dynatrace payload keys
        if not trace_ids and isinstance(dt_data, dict):
            candidates = [
                dt_data.get("error_trace_ids"),
                dt_data.get("trace_ids"),
                dt_data.get("error_traces"),
                dt_data.get("trace_ids"),
                # nested resource_utilization_report possibilities
                (dt_data.get("resource_utilization_report") or {}).get("trace_ids") if isinstance(dt_data.get("resource_utilization_report"), dict) else None,
                (dt_data.get("resource_utilization_report") or {}).get("error_trace_ids") if isinstance(dt_data.get("resource_utilization_report"), dict) else None,
            ]
            for cand in candidates:
                if cand:
                    trace_ids = cand
                    break

        # 3) Normalize shapes: dict -> flatten, str -> list, else ensure list
        flat: list = []
        if isinstance(trace_ids, dict):
            for k, v in trace_ids.items():
                if isinstance(v, list):
                    flat.extend(v)
                elif isinstance(v, str):
                    flat.append(v)
                else:
                    # if values are not lists/strings, use keys (common when mapping id->details)
                    flat.append(k)
            trace_ids = flat

        if isinstance(trace_ids, str):
            trace_ids = [trace_ids]

        if not isinstance(trace_ids, list):
            trace_ids = []

        # 4) Dedupe while preserving order and convert to string
        seen = set()
        deduped = []
        for t in trace_ids:
            if t is None:
                continue
            tid = str(t)
            if tid and tid not in seen:
                seen.add(tid)
                deduped.append(tid)
        trace_ids = deduped

        logger.info(f"Error trace IDs: {len(trace_ids)} traces (source checked: top-level and dynatrace)")
        error_trace_table_html = _build_error_trace_calls_table(trace_ids)
        if trace_ids:
            error_trace_section = f'''<div class="section-card">
                <div class="section-card-content">
                     <h2>Dynatrace - Trace IDs With Errors</h2>
                     <p style="color: #374151; margin-bottom: 20px;">
                         The following trace IDs were captured from transactions that resulted in HTTP errors 
                         (<code>http_error_span_count &gt; 0</code> or <code>http_client_error_count &gt; 0</code>) in the trace_summary file.
                     </p>
                     <p style="color: #374151; margin-bottom: 20px;">
                         <strong>Total Error Traces: {len(trace_ids)}</strong>
                     </p>
                     {error_trace_table_html}
                 </div>
             </div>'''
        else:
            error_trace_section = '''<div class="section-card">
                <div class="section-card-content">
                    <h2>Dynatrace - Trace IDs With Errors</h2>
                    <p style="color: #374151; margin-bottom: 10px;">
                        No Dynatrace trace IDs with errors were found for this session.
                    </p>
                </div>
            </div>'''
        # ---- END ----
        traces_exceeding_details = analysis_result.get("traces_exceeding_sla", {}).get("details") if isinstance(analysis_result, dict) else None
        # normalize to list of dicts or empty
        if not traces_exceeding_details:
            traces_exceeding_details = []

        # NORMALIZE: ensure each entry has keys trace_id, exceeded_by, transaction
        normalized_traces = []
        for e in traces_exceeding_details:
            if isinstance(e, dict):
                tid = e.get("trace_id") or e.get("id") or ""
                # accept multiple possible field names from upstream
                exceeded = e.get("exceeded_by") or e.get("exclusive_s") or e.get("exclusive") or e.get("exclusive_seconds")
                txn = e.get("transaction") or e.get("transaction_name") or e.get("txn") or ""
                normalized_traces.append({"trace_id": tid, "exceeded_by": exceeded, "transaction": txn})
            else:
                normalized_traces.append({"trace_id": str(e), "exceeded_by": None, "transaction": ""})

        # Log trace exceeding SLA raw and normalized data for debugging
        try:
            logger.info(f"[Report] traces_exceeding_sla raw count: {len(traces_exceeding_details)}")
            logger.info(f"[Report] normalized_traces count: {len(normalized_traces)}")
            if normalized_traces:
                logger.info(f"[Report] sample normalized_traces (up to 5): {normalized_traces[:5]}")
            else:
                logger.info("[Report] No normalized trace entries found; check input keys (trace_id/id/exclusive/exceeded_by).")
        except Exception:
            # Avoid raising from logging in report generation
            logger.debug("Failed to log traces_exceeding_sla debug info", exc_info=True)

        trace_exceed_table_html = _build_trace_ids_exceeding_sla_table(normalized_traces)

        if traces_exceeding_details:
            trace_exceed_section = f'''<div class="section-card">
                <div class="section-card-content">
                    <h2>Dynatrace - Trace IDs Exceeding SLA</h2>
                    <p style="color: #374151; margin-bottom: 12px;">
                        Traces whose observed exclusive time exceeded the configured SLA.
                    </p>
                    <p style="color: #374151; margin-bottom: 12px;">
                       <strong>Total Traces Exceeding SLA: {len(normalized_traces)}</strong>
                    </p>
                    {trace_exceed_table_html}
                </div>
            </div>'''
        else:
            trace_exceed_section = '''<div class="section-card">
                <div class="section-card-content">
                    <h2>Dynatrace - Trace IDs Exceeding SLA</h2>
                    <p style="color: #374151; margin-bottom: 10px;">
                        No Dynatrace trace IDs exceeding SLA values were found for this session.
                    </p>
                </div>
            </div>'''

        
        # Generate Dynatrace LLM summary
        dt_summary = _generate_dynatrace_summary(dt_table)
        
        # Extract Azure data
        azure_data = analysis_result.get("azure", {})
        azure_summary = ""
        if isinstance(azure_data, dict):
            azure_summary = azure_data.get("summary", "")
            logger.info(f"Azure summary available: {bool(azure_summary)}")
        
        # Generate condensed summary if not provided (for overall performance summary at top)
        if not condensed_summary:
            logger.info("Generating condensed summary for HTML report")
            condensed_summary = generate_condensed_frontend_summary(analysis_result, llm_summary)
        
        # Build LoadRunner table HTML
        lr_table_html = _build_loadrunner_table(lr_table, sla_data)
        
        # Build HTTP errors table HTML
        http_table_html = _build_http_errors_table(http_errors) if http_errors else ""
        
        # Build Error per Second table HTML
        eps_table_html = _build_errors_per_second_table(eps_errors) if eps_errors else ""
        
        # Build Dynatrace table HTML
        dt_table_html = _build_dynatrace_table(dt_table)

        # Build Connections/Controller resource table HTML
        connection_control_table_html = _build_connection_control_table(connection_control_table_data) if connection_control_table_data else ""
        connection_event_summary_html = _build_connection_event_summary_table(connection_event_summary_data) if connection_event_summary_data else ""
        connection_script_summary_html = _build_connection_script_summary_table(connection_script_summary_data) if connection_script_summary_data else ""
        
        # Convert LoadRunner summary to HTML with proper formatting
        llm_summary_html = markdown.markdown(llm_summary, extensions=['nl2br', 'tables']) if llm_summary else ""
        
        # Convert HTTP summary to HTML with proper formatting
        http_summary_html = markdown.markdown(http_summary, extensions=['nl2br', 'tables']) if http_summary else ""
        
        # Convert Error per Second summary to HTML with proper formatting
        eps_summary_html = markdown.markdown(eps_summary, extensions=['nl2br', 'tables']) if eps_summary else ""
        
        # Build comprehensive Error per Second Analysis section with LLM insights
        eps_analysis_html = _build_error_per_second_analysis_section(eps_data)

        # Convert Connections/Controller summary to HTML
        connection_control_summary_html = markdown.markdown(connection_control_summary, extensions=['nl2br', 'tables']) if connection_control_summary else ""
        
        # Convert Dynatrace summary to HTML with proper formatting
        dt_summary_html = markdown.markdown(dt_summary, extensions=['nl2br', 'tables']) if dt_summary else ""
        
        # Convert Azure summary markdown to HTML if present
        azure_summary_html = ""
        if azure_summary:
            azure_summary_html = markdown.markdown(azure_summary, extensions=['nl2br', 'tables'])
        
        # Convert condensed_summary markdown to HTML
        condensed_summary_html = markdown.markdown(condensed_summary, extensions=['nl2br']) if condensed_summary else ""
                # ── SLA compliance section (line ~352) ────────────────────────────────
        sla_check_data = (
            analysis_result.get("sla_check")
            or analysis_result.get("sla_violations")
            or {}
        )
        sla_section_html = generate_sla_section_html(
            violations_result = sla_check_data,
            degradation       = analysis_result.get("degradation"),
            trace_matches     = analysis_result.get("trace_matches"),
            util_analysis     = analysis_result.get("util_analysis"),
            rca               = analysis_result.get("rca"),
            common_causes     = analysis_result.get("common_causes"),
        )

        # Build simple HTML
        html = f"""<!DOCTYPE html>
<html>
<head>
    <title>Performance Test Report - {session_id}</title>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
        * {{
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }}
        
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Oxygen', 'Ubuntu', 'Cantarell', sans-serif;
            line-height: 1.7;
            color: #2c3e50;
            background: #f8f9fa;
            padding: 30px 20px;
            min-height: 100vh;
        }}
        
        .container {{
            max-width: 1400px;
            margin: 0 auto;
            background: white;
            box-shadow: 0 2px 20px rgba(0,0,0,0.08);
            border-radius: 16px;
            overflow: hidden;
        }}
        
        .header {{
            background: linear-gradient(135deg, #1e3a8a 0%, #3b82f6 100%);
            color: white;
            padding: 60px 50px;
            position: relative;
            overflow: hidden;
        }}
        
        .header::before {{
            content: '';
            position: absolute;
            top: 0;
            right: 0;
            width: 400px;
            height: 400px;
            background: radial-gradient(circle, rgba(255,255,255,0.15) 0%, transparent 70%);
            border-radius: 50%;
            transform: translate(30%, -30%);
        }}
        
        .header h1 {{
            font-size: 2.5em;
            font-weight: 700;
            margin-bottom: 25px;
            letter-spacing: -0.5px;
            position: relative;
            z-index: 1;
        }}
        
        .header-info {{
            display: flex;
            gap: 30px;
            font-size: 1em;
            position: relative;
            z-index: 1;
            flex-wrap: wrap;
        }}
        
        .header-info-item {{
            display: flex;
            align-items: center;
            gap: 10px;
            background: rgba(255,255,255,0.15);
            padding: 12px 24px;
            border-radius: 10px;
            backdrop-filter: blur(10px);
        }}
        
        .header-info-item strong {{
            font-weight: 600;
            opacity: 0.9;
        }}
        
        .content {{
            padding: 50px;
            background: #ffffff;
        }}
        
        /* Modern Section Card Styling */
        .section-card {{
            background: #ffffff;
            border-radius: 16px;
            margin: 30px 0;
            padding: 35px;
            box-shadow: 0 2px 12px rgba(0,0,0,0.06);
            border: 1px solid #e5e7eb;
            transition: all 0.3s ease;
        }}
        
        .section-card:hover {{
            box-shadow: 0 4px 20px rgba(0,0,0,0.1);
            transform: translateY(-2px);
        }}
        
        .section-card h2 {{
            margin-top: 0;
            margin-bottom: 25px;
            font-size: 1.8em;
            color: #1e3a8a;
            border-bottom: 2px solid #3b82f6;
            padding-bottom: 12px;
        }}
        
        .section-card h2::before {{
            content: '';
            display: inline-block;
            width: 5px;
            height: 28px;
            background: linear-gradient(180deg, #3b82f6 0%, #1e3a8a 100%);
            margin-right: 12px;
            border-radius: 3px;
            vertical-align: middle;
        }}
        
        h2 {{
            font-size: 1.9em;
            font-weight: 700;
            color: #1e3a8a;
            margin: 45px 0 25px 0;
            padding-bottom: 15px;
            border-bottom: 3px solid #3b82f6;
            position: relative;
        }}
        
        h2::before {{
            content: '';
            display: inline-block;
            width: 6px;
            height: 30px;
            background: linear-gradient(180deg, #3b82f6 0%, #1e3a8a 100%);
            margin-right: 12px;
            border-radius: 3px;
            vertical-align: middle;
            margin-top: -3px;
        }}
        
        h3 {{
            font-size: 1.4em;
            font-weight: 600;
            color: #374151;
            margin: 30px 0 20px 0;
            padding-left: 15px;
            border-left: 4px solid #3b82f6;
        }}
        
        /* Unified Summary Card Styling */
        .overall-summary, .summary, .resource-summary, .azure-summary,
        .error-per-second-summary, .http-errors-summary, .comparison-analysis {{
            background: linear-gradient(135deg, #f0f9ff 0%, #e0f2fe 100%);
            padding: 40px;
            margin: 30px 0;
            border-radius: 16px;
            border-left: 5px solid #3b82f6;
            box-shadow: 0 2px 12px rgba(59, 130, 246, 0.1);
            transition: all 0.3s ease;
        }}
        
        .overall-summary:hover, .summary:hover, .resource-summary:hover,
        .azure-summary:hover, .error-per-second-summary:hover, .http-errors-summary:hover, .comparison-analysis:hover {{
            box-shadow: 0 4px 20px rgba(59, 130, 246, 0.15);
            transform: translateY(-2px);
        }}
        
        .overall-summary h2, .summary h2, .resource-summary h2,
        .azure-summary h2, .error-per-second-summary h2, .http-errors-summary h2, .comparison-analysis h2 {{
            margin-top: 0;
            margin-bottom: 25px;
            color: #1e3a8a;
            border-bottom: 2px solid #93c5fd;
            font-size: 1.8em;
            padding-bottom: 12px;
            font-weight: 700;
        }}
        
        .overall-summary h2:not(:first-of-type) {{
            margin-top: 30px;
            padding-top: 20px;
            border-top: 2px solid #c2d9ff;
            border-bottom: 2px solid #c2d9ff;
        }}
        
        .overall-summary h1 {{
            color: #0033A0;
            font-size: 2.2em;
            margin-bottom: 30px;
            padding-bottom: 15px;
            border-bottom: 3px solid #0033A0;
        }}
        
        .overall-summary h3, .summary h3, .resource-summary h3,
        .azure-summary h3, .error-per-second-summary h3, .http-errors-summary h3, .comparison-analysis h3 {{
            color: #1e40af;
            font-size: 1.3em;
            margin-top: 25px;
            margin-bottom: 15px;
            font-weight: 700;
            border-left: 4px solid #60a5fa;
            padding-left: 12px;
        }}
        
        .overall-summary > ul, .overall-summary > ol {{
            list-style: none;
            padding-left: 0;
            margin: 20px 0;
        }}
        
        .overall-summary > ul > li, .overall-summary > ol > li {{
            padding-left: 30px;
            position: relative;
            margin: 15px 0;
            line-height: 1.9;
            color: #2c3e50;
            font-size: 1.05em;
        }}
        
        .overall-summary li:before, .summary li:before, .resource-summary li:before,
        .azure-summary li:before, .error-per-second-summary li:before, .http-errors-summary li:before, .comparison-analysis li:before {{
            content: "→";
            color: #3b82f6;
            font-weight: bold;
            font-size: 1.2em;
            position: absolute;
            left: 8px;
            top: 0;
        }}
        
        .overall-summary > ol > li:before {{
            counter-increment: item;
        }}
        
        /* Nested lists in summary */
        .overall-summary ul ul, .overall-summary ol ol {{
            margin: 12px 0 12px 20px;
        }}
        
        .overall-summary ul li ul li, .overall-summary ul li ol li {{
            margin: 8px 0;
            font-size: 0.95em;
        }}
        
        .overall-summary ul, .summary ul, .resource-summary ul,
        .azure-summary ul, .error-per-second-summary ul, .http-errors-summary ul, .comparison-analysis ul {{
            list-style: none;
            padding-left: 0;
            margin: 20px 0;
        }}
        
        .overall-summary li, .summary li, .resource-summary li,
        .azure-summary li, .error-per-second-summary li, .http-errors-summary li, .comparison-analysis li {{
            padding-left: 35px;
            position: relative;
            margin: 12px 0;
            line-height: 1.8;
            color: #374151;
            font-size: 1.05em;
        }}
        
        .overall-summary strong, .summary strong, .resource-summary strong,
        .azure-summary strong, .error-per-second-summary strong, .http-errors-summary strong, .comparison-analysis strong {{
            color: #1e3a8a;
            font-weight: 700;
        }}
        
        .overall-summary p, .summary p, .resource-summary p,
        .azure-summary p, .error-per-second-summary p, .http-errors-summary p, .comparison-analysis p {{
            margin: 15px 0;
            line-height: 1.8;
            color: #374151;
            font-size: 1.05em;
        }}
        
        .overall-summary hr {{
            margin: 30px 0;
            border: none;
            border-top: 2px solid #93c5fd;
        }}
        
        /* Status Badge Styling */
        .status-met {{
            color: #15803d;
            font-weight: 700;
            font-size: 1.1em;
            padding: 10px 24px;
            background: linear-gradient(135deg, #d1fae5 0%, #a7f3d0 100%);\n            border-radius: 10px;
            display: inline-block;
            margin: 15px 0;
            border: 2px solid #22c55e;
            box-shadow: 0 2px 8px rgba(34, 197, 94, 0.2);
        }}
        
        .status-not-met {{
            color: #991b1b;
            font-weight: 700;
            font-size: 1.1em;
            padding: 10px 24px;
            background: linear-gradient(135deg, #fee2e2 0%, #fecaca 100%);
            border-radius: 10px;
            display: inline-block;
            margin: 15px 0;
            border: 2px solid #ef4444;
            box-shadow: 0 2px 8px rgba(239, 68, 68, 0.2);
        }}
        
        /* Table wrapper and table styling */
        .table-wrapper {{
            width: 100%;
            overflow-x: auto;
            margin: 35px 0;
            border-radius: 10px;
            box-shadow: 0 4px 15px rgba(0, 51, 160, 0.12);
            -webkit-overflow-scrolling: touch;
        }}
        
        .table-wrapper::-webkit-scrollbar {{
            height: 12px;
        }}
        
        .table-wrapper::-webkit-scrollbar-track {{
            background: #f1f1f1;
            border-radius: 10px;
        }}
        
        .table-wrapper::-webkit-scrollbar-thumb {{
            background: #3b82f6;
            border-radius: 10px;
        }}
        
        .table-wrapper::-webkit-scrollbar-thumb:hover {{
            background: #1e3a8a;
        }}
        
        table {{
            border-collapse: collapse;
            width: 100%;
            min-width: 1800px;
            background: white;
            font-size: 0.95em;
        }}
        
        th {{
            background: linear-gradient(135deg, #1e3a8a 0%, #3b82f6 100%);
            color: white;
            padding: 18px 16px;
            text-align: left;
            font-weight: 700;
            font-size: 0.9em;
            letter-spacing: 0.5px;
            text-transform: uppercase;
            border-bottom: none;
        }}
        
        td {{
            padding: 16px;
            border-bottom: 1px solid #e5e7eb;
            font-size: 0.98em;
            word-wrap: break-word;
            white-space: normal;
            max-width: 350px;
            color: #374151;
        }}
        
        /* Allow full content display for specific columns */
        td[title] {{
            white-space: normal;
            word-break: break-word;
        }}
        
        tr:nth-child(even) {{
            background: #f8fafd;
        }}
        
        tr:hover {{
            background: #ecf2ff;
            transition: background 0.3s ease;
        }}
        
        tr:first-child:hover {{
            background: linear-gradient(135deg, #1e3a8a 0%, #3b82f6 100%);
        }}
        
        /* Badge Styling - SLA Status */
        .sla-met {{
            color: #15803d;
            font-weight: 700;
            background: linear-gradient(135deg, #d1fae5 0%, #a7f3d0 100%);
            padding: 6px 14px;
            border-radius: 8px;
            border: 1px solid #22c55e;
            box-shadow: 0 2px 4px rgba(34, 197, 94, 0.15);
        }}
        
        .sla-not-met {{
            color: #991b1b;
            font-weight: 700;
            background: linear-gradient(135deg, #fee2e2 0%, #fecaca 100%);
            padding: 6px 14px;
            border-radius: 8px;
            border: 1px solid #ef4444;
            box-shadow: 0 2px 4px rgba(239, 68, 68, 0.15);
        }}
        
        /* Resource Usage Indicators */
        .high-usage {{
            color: #991b1b;
            font-weight: 700;
            background: linear-gradient(135deg, #fee2e2 0%, #fecaca 100%);
            padding: 6px 14px;
            border-radius: 8px;
            border: 1px solid #ef4444;
            box-shadow: 0 2px 4px rgba(239, 68, 68, 0.15);
        }}
        
        .medium-usage {{
            color: #9a3412;
            font-weight: 700;
            background: linear-gradient(135deg, #fed7aa 0%, #fdba74 100%);
            padding: 6px 14px;
            border-radius: 8px;
            border: 1px solid #f97316;
            box-shadow: 0 2px 4px rgba(249, 115, 22, 0.15);
        }}
        
        .normal-usage {{
            color: #15803d;
            font-weight: 600;
            background: linear-gradient(135deg, #d1fae5 0%, #a7f3d0 100%);
            padding: 5px 12px;
            border-radius: 8px;
            border: 1px solid #22c55e;
        }}
        
        /* Error Severity Indicators */
        .error-critical {{
            color: #991b1b;
            font-weight: 700;
            background: linear-gradient(135deg, #fee2e2 0%, #fecaca 100%);
            padding: 6px 14px;
            border-radius: 8px;
            border: 1px solid #ef4444;
            box-shadow: 0 2px 4px rgba(239, 68, 68, 0.15);
        }}
        
        .error-high {{
            color: #9a3412;
            font-weight: 700;
            background: linear-gradient(135deg, #fed7aa 0%, #fdba74 100%);
            padding: 6px 14px;
            border-radius: 8px;
            border: 1px solid #f97316;
            box-shadow: 0 2px 4px rgba(249, 115, 22, 0.15);
        }}
        
        .error-medium {{
            color: #a16207;
            font-weight: 700;
            background: linear-gradient(135deg, #fef3c7 0%, #fde68a 100%);
            padding: 6px 14px;
            border-radius: 8px;
            border: 1px solid #eab308;
            box-shadow: 0 2px 4px rgba(234, 179, 8, 0.15);
        }}
        
        .error-low {{
            color: #4d7c0f;
            font-weight: 600;
            background: linear-gradient(135deg, #ecfccb 0%, #d9f99d 100%);
            padding: 5px 12px;
            border-radius: 8px;
            border: 1px solid #84cc16;
        }}
        
        /* Non-SLA transaction styling - grayed out and italic */
        .non-sla-transaction {{
            opacity: 0.6;
            font-style: italic;
            background: #f5f5f5 !important;
        }}
        
        .non-sla-transaction td {{
            color: #757575;
        }}
        
        .non-sla-label {{
            color: #9e9e9e;
            font-style: italic;
            font-size: 0.9em;
        }}
        
        /* Enhanced section cards with better visual separation */
        .section-card {{
            background: white;
            border-radius: 12px;
            margin: 30px 0;
            padding: 0;
            overflow: hidden;
            box-shadow: 0 4px 15px rgba(0, 0, 0, 0.08);
            border-top: 5px solid #0033A0;
            transition: box-shadow 0.3s ease;
        }}
        
        .section-card:hover {{
            box-shadow: 0 6px 20px rgba(0, 0, 0, 0.12);
        }}
        
        .section-card-content {{
            padding: 30px;
        }}

        .sla-scroll-card {{
            overflow-x: auto;
            max-width: 100%;
            padding-bottom: 4px;
            -webkit-overflow-scrolling: touch;
        }}

        .sla-scroll-shell {{
            width: 100%;
        }}

        .sla-scroll-help {{
            font-size: 12px;
            color: #4b5563;
            margin: 2px 0 8px;
        }}

        .sla-scroll-top {{
            overflow-x: auto;
            overflow-y: hidden;
            height: 12px;
            margin-bottom: 8px;
            border-radius: 999px;
            background: #eef2ff;
            border: 1px solid #dbeafe;
            -webkit-overflow-scrolling: touch;
        }}

        .sla-scroll-top-inner {{
            height: 1px;
        }}

        .sla-scroll-content {{
            min-width: 1100px;
        }}
        
        /* Metric cards for key indicators */
        .metrics-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
            gap: 20px;
            margin: 30px 0;
        }}
        
        .metric-card {{
            background: linear-gradient(135deg, #f5f9ff 0%, #e8f1ff 100%);
            padding: 25px;
            border-radius: 10px;
            border-left: 5px solid #0033A0;
            box-shadow: 0 2px 8px rgba(0, 51, 160, 0.08);
            transition: transform 0.2s ease;
        }}
        
        .metric-card:hover {{
            transform: translateY(-3px);
            box-shadow: 0 4px 12px rgba(0, 51, 160, 0.15);
        }}
        
        .metric-label {{
            font-size: 0.9em;
            color: #666;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.5px;
            margin-bottom: 8px;
        }}
        
        .metric-value {{
            font-size: 2em;
            font-weight: 700;
            color: #0033A0;
        }}
        
        /* Better comparison section styling */
        .comparison-analysis {{
            background: linear-gradient(135deg, #fff9e6 0%, #fffef5 100%);
            padding: 35px;
            margin: 35px 0;
            border-radius: 12px;
            border-left: 6px solid #ff9800;
            box-shadow: 0 4px 15px rgba(255, 152, 0, 0.1);
        }}
        
        .comparison-analysis h2 {{
            color: #e65100;
            margin-top: 0;
            border-bottom: 2px solid #ffe0b2;
        }}
        
        .comparison-analysis ul {{
            list-style: none;
            padding-left: 0;
            margin: 15px 0;
        }}
        
        .comparison-analysis li {{
            padding-left: 30px;
            position: relative;
            margin: 10px 0;
            line-height: 1.8;
        }}
        
        .comparison-analysis li:before {{
            content: "•";
            color: #ff9800;
            font-weight: bold;
            font-size: 1.2em;
            position: absolute;
            left: 0;
            top: -1px;
        }}
        
        /* Code block styling for better readability */
        code {{
            background: #f5f5f5;
            padding: 2px 6px;
            border-radius: 4px;
            font-family: 'Courier New', monospace;
            font-size: 0.9em;
            color: #c62828;
        }}
        
        /* Improved links */
        a {{
            color: #0033A0;
            text-decoration: none;
            transition: color 0.2s ease;
            border-bottom: 1px solid transparent;
        }}
        
        a:hover {{
            color: #0051cc;
            border-bottom: 1px solid #0051cc;
        }}
        
        /* Scrollbar styling */
        ::-webkit-scrollbar {{
            width: 10px;
        }}
        
        ::-webkit-scrollbar-track {{
            background: #f1f1f1;
        }}
        
        ::-webkit-scrollbar-thumb {{
            background: #0033A0;
            border-radius: 5px;
        }}
        
        ::-webkit-scrollbar-thumb:hover {{
            background: #0051cc;
        }}
        
        @media print {{
            body {{
                background: white;
            }}
            .container {{
                box-shadow: none;
            }}
            .header {{
                background: #0033A0;
                print-color-adjust: exact;
                -webkit-print-color-adjust: exact;
            }}
            .content {{
                padding: 0;
            }}
        }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>Performance Test Report</h1>
            <div class="header-info">
                <div class="header-info-item">
                    <strong>Session:</strong> <span>{session_id}</span>
                </div>
                <div class="header-info-item">
                    <strong>Generated:</strong> <span>{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}</span>
                </div>
            </div>
        </div>
        <div class="content">
            
            <div class="overall-summary">
                {condensed_summary_html}
            </div>
            
            {llm_comparison_html}
            
            <div class="summary">
                <h2>LoadRunner Performance Summary</h2>
                <div>{llm_summary_html}</div>
            </div>
            <div class="summary">
                <h2>LoadRunner Performance Summary</h2>
                <div>{llm_summary_html}</div>
            </div>
            
            <h2>LoadRunner Analysis - Detailed Results</h2>
            {lr_table_html}
            
            {eps_analysis_html if eps_analysis_html else ''}
            {f'''<h3>Errors per Second - Detailed Breakdown</h3>
            {eps_table_html if eps_table_html else '<p>No aggregated error data available.</p>'}''' if eps_errors else ''}

            {f'''<div class="resource-summary">
                <h2>Connections and Controller Resource Analysis</h2>
                <div>{connection_control_summary_html}</div>
            </div>

            <h3>Controller/Load Generator CPU & Memory Details</h3>
            {connection_control_table_html}

            <h3>Connections Event Breakdown</h3>
            {connection_event_summary_html if connection_event_summary_html else '<p>No connection event summary available.</p>'}

            <h3>Top Scripts by Connection Events</h3>
            {connection_script_summary_html if connection_script_summary_html else '<p>No script-level connection summary available.</p>'}''' if connection_control_summary_html or connection_control_table_html or connection_event_summary_html or connection_script_summary_html else ''}
            
            {f'''<div class="http-errors-summary">
                <h2>HTTP Error Analysis</h2>
                <div>{http_summary_html}</div>
            </div>
            
            <h3>HTTP Errors - Detailed Breakdown</h3>
            {http_table_html}''' if http_table_html else ''}
            
       <div class="resource-summary">
                <h2>Dynatrace Resource Utilization Summary</h2>
                <div>{dt_summary_html}</div>
            </div>
            
            <div class="section-card">
                <div class="section-card-content">
                    <h2>Dynatrace - Resource Utilization Details</h2>
                    {dt_table_html}
                </div>
            </div>

            {f'''<div class="section-card">
                <div class="section-card-content">
                    <h2>SLA Compliance Analysis</h2>
                    {sla_section_html}
                </div>
            </div>''' if sla_section_html else ''}

                        </div>
<script>
(() => {{
    const shells = document.querySelectorAll('.sla-scroll-shell');
    shells.forEach((shell) => {{
        const top = shell.querySelector('.sla-scroll-top');
        const topInner = shell.querySelector('.sla-scroll-top-inner');
        const bottom = shell.querySelector('.sla-scroll-card');
        const content = shell.querySelector('.sla-scroll-content');
        if (!top || !topInner || !bottom || !content) return;

        const syncWidth = () => {{
            topInner.style.width = `${{content.scrollWidth}}px`;
        }};

        let syncingTop = false;
        let syncingBottom = false;

        top.addEventListener('scroll', () => {{
            if (syncingBottom) return;
            syncingTop = true;
            bottom.scrollLeft = top.scrollLeft;
            syncingTop = false;
        }});

        bottom.addEventListener('scroll', () => {{
            if (syncingTop) return;
            syncingBottom = true;
            top.scrollLeft = bottom.scrollLeft;
            syncingBottom = false;
        }});

        syncWidth();
        window.addEventListener('resize', syncWidth);
    }});
}})();
</script>
</body>
</html>"""
        
        logger.info(f"HTML report generated")
        return html
        
    except Exception as e:
        logger.error(f"Error generating HTML report: {e}", exc_info=True)
        # Return a minimal error report instead of crashing
        return f"""<!DOCTYPE html>
<html>
<head><title>Error Report - {session_id}</title></head>
<body>
    <h1>Error Generating Report</h1>
    <p>Session: {session_id}</p>
    <p>Error: {str(e)}</p>
</body>
</html>"""


def _build_comparison_analysis_section(comparison_data: dict) -> str:
    """
    Build HTML section for steady state vs full duration comparison with LLM analysis.
    
    Args:
        comparison_data: Dictionary containing comparison results and LLM analysis
        
    Returns:
        HTML string for the comparison analysis section
    """
    if not comparison_data or not comparison_data.get("has_issues_outside_steady_state"):
        # No issues detected
        return """
        <div class="comparison-analysis" style="background: #e8f5e9; padding: 25px; margin: 30px 0; border-radius: 10px; border-left: 6px solid #4caf50;">
            <h2 style="color: #2e7d32; margin-top: 0;">Steady State vs Full Duration Analysis</h2>
            <p style="font-size: 1.1em; color: #1b5e20;"><strong>Result:</strong> Steady state analysis accurately reflects the overall test performance. No significant differences detected between steady state and full test duration.</p>
        </div>
        """
    
    # Issues detected - build detailed analysis
    llm_analysis = comparison_data.get("llm_analysis", {})
    has_llm = llm_analysis and llm_analysis.get("summary")
    
    # Use LLM analysis if available, otherwise fallback to rule-based
    summary = llm_analysis.get("summary", comparison_data.get("issue_description", "Issues detected")) if has_llm else comparison_data.get("issue_description", "Issues detected")
    key_transactions = llm_analysis.get("key_transactions", []) if has_llm else [t["transaction"] for t in comparison_data.get("transactions_with_differences", [])[:5]]
    root_cause = llm_analysis.get("root_cause", "Analysis in progress") if has_llm else None
    recommendations = llm_analysis.get("recommendations", []) if has_llm else []
    
    # Build transaction list HTML
    transaction_list_html = ""
    if key_transactions:
        transaction_items = "".join([f"<li><code>{txn}</code></li>" for txn in key_transactions])
        transaction_list_html = f"""
        <div style="margin: 15px 0;">
            <strong>Key Transactions with Significant Differences:</strong>
            <ul style="margin-top: 10px; padding-left: 25px;">
                {transaction_items}
            </ul>
        </div>
        """
    
    # Build root cause HTML
    root_cause_html = ""
    if root_cause:
        root_cause_html = f"""
        <div style="margin: 15px 0; padding: 15px; background: #f8f9fa; border-radius: 6px;">
            <strong style="color: #e65100;">Root Cause Analysis:</strong>
            <p style="margin-top: 8px; color: #555;">{root_cause}</p>
        </div>
        """
    
    # Build recommendations HTML
    recommendations_html = ""
    if recommendations:
        rec_items = "".join([f"<li style='margin: 8px 0;'>{rec}</li>" for rec in recommendations])
        recommendations_html = f"""
        <div style="margin: 15px 0;">
            <strong style="color: #0033A0;">Recommended Actions:</strong>
            <ul style="margin-top: 10px; padding-left: 25px; line-height: 1.7;">
                {rec_items}
            </ul>
        </div>
        """
    
    # Build complete section
    return f"""
    <div class="comparison-analysis" style="background: #f8f9fa; padding: 25px; margin: 30px 0; border-radius: 10px; border-left: 6px solid #ff9800;">
        <h2 style="color: #e65100; margin-top: 0;">Steady State vs Full Duration Analysis</h2>
        <div style="font-size: 1.05em; margin: 15px 0;">
            <strong>Finding:</strong> {summary}
        </div>
        {transaction_list_html}
        {root_cause_html}
        {recommendations_html}
        <div style="margin-top: 20px; padding: 12px; background: white; border-radius: 6px; font-size: 0.95em; color: #666;">
            <strong>Note:</strong> This analysis compares performance during steady state period vs full test duration (including ramp-up/ramp-down). 
            Differences indicate performance variations outside the steady state window.
        </div>
    </div>
    """


def _build_error_per_second_analysis_section(eps_data: dict) -> str:
    """
    Build HTML section for Error per Second Analysis with full LLM insights.
    
    Args:
        eps_data: Dictionary containing error analysis with llm_insights
        
    Returns:
        HTML string for the error per second analysis section
    """
    if not eps_data or not isinstance(eps_data, dict):
        return ""
    
    # Check if file was not provided
    if "error" in eps_data and "not found" in str(eps_data.get("error", "")).lower():
        return ""
    
    # Check if no errors found
    if eps_data.get("error_count", 0) == 0:
        return """
        <div class="error-per-second-summary" style="background: #e8f5e9; padding: 25px; margin: 30px 0; border-radius: 10px; border-left: 6px solid #4caf50;">
            <h2 style="color: #2e7d32; margin-top: 0;">Error per Second Analysis</h2>
            <p style="font-size: 1.1em; color: #1b5e20;"><strong>Result:</strong> No errors found in ErrorsPerSecond file.</p>
        </div>
        """
    
    # Extract LLM insights
    llm_insights = eps_data.get("llm_insights", {})
    logger.info(f"[Report] Error per Second LLM insights available: {bool(llm_insights)}")
    if llm_insights:
        logger.info(f"[Report] Error per Second LLM insights keys: {list(llm_insights.keys())}")
    
    if not llm_insights:
        # Fallback to simple summary if LLM insights not available
        summary = eps_data.get("summary", "Error analysis available. See detailed breakdown below.")
        return f"""
        <div class="error-per-second-summary" style="background: #f8f9fa; padding: 25px; margin: 30px 0; border-radius: 10px; border-left: 6px solid #0033A0;">
            <h2 style="color: #0033A0; margin-top: 0;">Error per Second Analysis</h2>
            <p style="font-size: 1.05em;">{summary}</p>
        </div>
        """
    
    # Check if we have the new comprehensive format or old simple format
    has_comprehensive_format = llm_insights.get("executive_summary") or llm_insights.get("error_taxonomy")
    logger.info(f"[Report] Error per Second using comprehensive format: {has_comprehensive_format}")
    
    if not has_comprehensive_format:
        # Old format with just summary, key_error_types, root_cause, recommendations
        summary = llm_insights.get("summary", "Error analysis in progress.")
        key_error_types = llm_insights.get("key_error_types", [])
        root_cause = llm_insights.get("root_cause", "")
        recommendations = llm_insights.get("recommendations", [])
        
        key_errors_html = ""
        if key_error_types:
            error_items = "".join([f"<li>{err}</li>" for err in key_error_types])
            key_errors_html = f"<div style='margin: 15px 0;'><strong>Key Error Types:</strong><ul style='margin-top: 8px; padding-left: 25px;'>{error_items}</ul></div>"
        
        root_cause_html = ""
        if root_cause:
            root_cause_html = f"<div style='margin: 15px 0; padding: 15px; background: #f8f9fa; border-radius: 6px;'><strong style='color: #e65100;'>Root Cause:</strong><p style='margin-top: 8px; color: #555;'>{root_cause}</p></div>"
        
        recommendations_html = ""
        if recommendations:
            rec_items = "".join([f"<li style='margin: 8px 0;'>{rec}</li>" for rec in recommendations])
            recommendations_html = f"<div style='margin: 15px 0;'><strong style='color: #0033A0;'>Recommendations:</strong><ul style='margin-top: 10px; padding-left: 25px; line-height: 1.7;'>{rec_items}</ul></div>"
        
        return f"""
        <div class="error-per-second-summary" style="background: #f8f9fa; padding: 25px; margin: 30px 0; border-radius: 10px; border-left: 6px solid #0033A0;">
            <h2 style="color: #0033A0; margin-top: 0;">Error per Second Analysis</h2>
            <p style="font-size: 1.05em;">{summary}</p>
            {key_errors_html}
            {root_cause_html}
            {recommendations_html}
        </div>
        """
    
    # Build comprehensive LLM analysis display with consistent formatting
    exec_summary = llm_insights.get("executive_summary", "")
    error_taxonomy = llm_insights.get("error_taxonomy", "")
    top_offenders = llm_insights.get("top_offenders", "")
    endpoint_findings = llm_insights.get("endpoint_findings", "")
    severity_matrix = llm_insights.get("severity_matrix", "")
    recommendations = llm_insights.get("recommendations", "")
    risks = llm_insights.get("risks", "")
    quick_wins = llm_insights.get("quick_wins", "")
        
    # Build main summary
    finding_html = ""
    if exec_summary:
        # Convert markdown to HTML if needed
        exec_summary_html = markdown.markdown(exec_summary, extensions=['nl2br', 'tables']) if exec_summary else exec_summary
        finding_html = f"""
        <div style="font-size: 1.05em; margin: 15px 0; line-height: 1.7;">
            <strong>Summary:</strong>
            <div style="margin-top: 8px; color: #555;">{exec_summary_html}</div>
        </div>
        """
    
    # Build error taxonomy section
    taxonomy_html = ""
    if error_taxonomy:
        taxonomy_html_content = markdown.markdown(error_taxonomy, extensions=['nl2br', 'tables']) if error_taxonomy else error_taxonomy
        taxonomy_html = f"""
        <div style="margin: 15px 0;">
            <div style="margin-top: 10px; color: #555; line-height: 1.6;">{taxonomy_html_content}</div>
        </div>
        """
    
    # Build top offenders section
    offenders_html = ""
    if top_offenders:
        offenders_html_content = markdown.markdown(top_offenders, extensions=['nl2br', 'tables']) if top_offenders else top_offenders
        offenders_html = f"""
        <div style="margin: 15px 0;">
            <strong>Top Offenders:</strong>
            <div style="margin-top: 10px; color: #555; line-height: 1.6;">{offenders_html_content}</div>
        </div>
        """
    
    # Build endpoint findings section
    endpoints_html = ""
    if endpoint_findings:
        endpoints_html_content = markdown.markdown(endpoint_findings, extensions=['nl2br', 'tables']) if endpoint_findings else endpoint_findings
        endpoints_html = f"""
        <div style="margin: 15px 0;">
            <strong>Endpoint Analysis:</strong>
            <div style="margin-top: 10px; color: #555; line-height: 1.6;">{endpoints_html_content}</div>
        </div>
        """
    
    # Build severity matrix section (highlighted like root cause)
    severity_html = ""
    if severity_matrix:
        severity_html_content = markdown.markdown(severity_matrix, extensions=['nl2br', 'tables']) if severity_matrix else severity_matrix
        severity_html = f"""
        <div style="margin: 15px 0; padding: 15px; background: #f8f9fa; border-radius: 6px;">
            <strong style="color: #e65100;">Severity & Priority Matrix:</strong>
            <div style="margin-top: 8px; color: #555; line-height: 1.6;">{severity_html_content}</div>
        </div>
        """
    
    # Build recommendations section (like comparison analysis)
    recommendations_html = ""
    if recommendations:
        # Convert markdown to HTML for proper formatting
        if isinstance(recommendations, list):
            rec_items = "".join([f"<li style='margin: 8px 0;'>{rec}</li>" for rec in recommendations])
        else:
            # Parse markdown text into HTML
            recommendations_html_content = markdown.markdown(recommendations, extensions=['nl2br', 'tables']) if recommendations else recommendations
            rec_items = recommendations_html_content
        
        recommendations_html = f"""
        <div style="margin: 15px 0;">
            <strong style="color: #0033A0;">Recommended Actions:</strong>
            <div style="margin-top: 10px; color: #555; line-height: 1.7;">{rec_items}</div>
        </div>
        """
    
    # Build risks and quick wins section
    risks_html = ""
    if risks or quick_wins:
        risks_html_content = markdown.markdown(risks, extensions=['nl2br', 'tables']) if risks else ""
        wins_html_content = markdown.markdown(quick_wins, extensions=['nl2br', 'tables']) if quick_wins else ""
        
        risks_section = f"<div style='margin-top: 8px;'><strong>Risks if Unresolved:</strong><div style='margin-top: 5px; color: #555;'>{risks_html_content}</div></div>" if risks else ""
        wins_section = f"<div style='margin-top: 12px;'><strong>Quick Wins:</strong><div style='margin-top: 5px; color: #555;'>{wins_html_content}</div></div>" if quick_wins else ""
        risks_html = f"""
        <div style="margin: 15px 0;">
            <strong style="color: #0033A0;">Risk Assessment:</strong>
            {risks_section}
            {wins_section}
        </div>
        """
    
    return f"""
    <div class="error-per-second-summary" style="background: #f8f9fa; padding: 25px; margin: 30px 0; border-radius: 10px; border-left: 6px solid #0033A0;">
        <h2 style="color: #0033A0; margin-top: 0;">Error per Second Analysis</h2>
        {finding_html}
        {offenders_html}
        {endpoints_html}
        {severity_html}
        {recommendations_html}
        {risks_html}
    </div>
    """

def _build_error_trace_calls_table(trace_ids: list) -> str:
    """Build simple HTML table for Dynatrace trace IDs with errors.

    Args:
        trace_ids: list of trace id strings

    Returns:
        HTML string (empty string if no trace ids)
    """
    if not trace_ids or not isinstance(trace_ids, list):
        return ""

    try:
        rows = []
        for tid in trace_ids:
            tid_display = str(tid)
            rows.append(f"""
                <tr>
                    <td><code>{tid_display}</code></td>
                </tr>
            """)

        html = f"""
        <div class="table-wrapper" data-title="Trace IDs With Errors">
        <table>
            <caption style="caption-side: top; text-align: left; font-weight: 600; padding: 8px 12px;">
                Trace IDs With Errors
            </caption>
            <thead>
                <tr>
                    <th>Trace ID</th>
                </tr>
            </thead>
            <tbody>
                {''.join(rows)}
            </tbody>
        </table>
        </div>
        """
        return html
    except Exception as e:
        logger.error(f"Error building error trace calls table: {e}")
        return ""

def _build_trace_ids_exceeding_sla_table(trace_entries: list) -> str:
    """Build HTML table for Dynatrace trace IDs that exceeded SLA.

    Args:
        trace_entries: list of dicts or strings. Preferred dict shape:
            {"trace_id": "<id>", "exceeded_by": <seconds>, "transaction": "<txn_name>"}

    Returns:
        HTML string (empty string if no entries)
    """
    if not trace_entries or not isinstance(trace_entries, list):
        return ""

    try:
        rows = []
        for entry in trace_entries:
            tid = None
            exceeded_by = None
            txn = None

            if isinstance(entry, dict):
                # tolerate multiple possible key names
                tid = entry.get("trace_id") or entry.get("traceId") or entry.get("id") or entry.get("tid")
                exceeded_by = entry.get("exceeded_by") or entry.get("exceeded") or entry.get("exceeded_secs") or entry.get("exceeded_seconds")
                txn = entry.get("transaction") or entry.get("txn") or entry.get("transaction_name") or entry.get("transactionName")
            else:
                # treat simple strings/numbers as trace id
                tid = str(entry)

            if not tid:
                # skip entries we can't identify
                continue

            # Format exceeded_by display
            exceeded_display = "N/A"
            try:
                if exceeded_by is not None and str(exceeded_by) != "":
                    exceeded_num = float(exceeded_by)
                    exceeded_display = f"{exceeded_num:.3f}s"
            except (TypeError, ValueError):
                exceeded_display = str(exceeded_by) if exceeded_by else "N/A"

            txn_display = txn or "N/A"

            rows.append(f"""
                <tr>
                    <td><code>{tid}</code></td>
                    <td style="text-align: right;">{exceeded_display}</td>
                    <td>{txn_display}</td>
                </tr>
            """)

        if not rows:
            return ""

        html = f"""
        <div class="table-wrapper" data-title="Trace IDs Exceeding SLA">
        <table>
            <caption style="caption-side: top; text-align: left; font-weight: 600; padding: 8px 12px;">
                Trace IDs Exceeding SLA
            </caption>
            <thead>
                <tr>
                    <th>Trace ID</th>
                    <th>Exceeded By</th>
                    <th>Transaction</th>
                </tr>
            </thead>
            <tbody>
                {''.join(rows)}
            </tbody>
        </table>
        </div>
        """
        logger.info(f"Built trace-exceeding-SLA table with {len(rows)} rows")
        return html
    except Exception as e:
        logger.error(f"Error building trace-exceeding-SLA table: {e}", exc_info=True)
        return ""

def _generate_llm_summary(lr_table: dict, comparison_data: dict = None, primary_file_used: str = None, has_steady_state: bool = False, has_full_duration: bool = False) -> str:
    """Generate high-level summary using LLM from LoadRunner summary table
    
    Args:
        lr_table: Dictionary with transaction names as keys and metrics as values
        comparison_data: Optional steady state vs full duration comparison data
        primary_file_used: Name of the file used for analysis (when only one file exists)
        has_steady_state: Whether SteadyStateSummary.xlsx exists
        has_full_duration: Whether FullDurationSummary.xlsx exists
    """
    
    if not lr_table or not isinstance(lr_table, dict):
        return "No LoadRunner data available for analysis."
    
    try:
        from app.pts.pts_utils import get_llm
        from langchain_core.messages import SystemMessage, HumanMessage
        import re
        
        llm = get_llm()
        if not llm:
            logger.warning("LLM not available, using template summary")
            return _generate_template_summary(lr_table)
        
        # Detect which percentile column is present in the data
        percentile_col = None
        percentile_value = 95  # default
        if lr_table:
            sample_txn = next(iter(lr_table.values()))
            for col_name in sample_txn.keys():
                col_lower = str(col_name).lower()
                if 'percent' in col_lower or 'percentile' in col_lower:
                    match = re.search(r'(\d+)', str(col_name))
                    if match:
                        percentile_value = int(match.group(1))
                        percentile_col = col_name
                        break
        
        # If no percentile column detected, default to "95 Percent"
        if not percentile_col:
            percentile_col = "95 Percent"
            percentile_value = 95
        
        logger.info(f"[Report] Detected percentile column: '{percentile_col}' (p{percentile_value})")
        
        # Prepare data for LLM - include transactions with and without SLA
        summary_data = {
            "total_transactions": 0,  # Will count only SLA transactions
            "transactions": [],
            "transactions_without_sla": []
        }

        response_time_sla_met_count = 0
        sla_not_met_count = 0
        success_rate_sla_met_count = 0
        success_rate_sla_not_met_count = 0
        tps_met_count = 0
        tps_not_met_count = 0
        overall_sla_met_count = 0
        overall_sla_not_met_count = 0
        total_pass = 0
        total_fail = 0
        failed_sla_txns = []
        failed_success_rate_txns = []
        failed_tps_txns = []
        failed_overall_sla_txns = []
        failed_details = []  # Detailed failure information for each transaction

        for txn_name, txn in lr_table.items():
            # Check SLA compliance - use detected percentile for comparison
            pXX_response = txn.get(percentile_col, 0) or 0
            avg_response = txn.get("Average", 0) or 0
            sla_limit = txn.get("Response Time SLA")
            success_rate_sla = txn.get("Transaction Success Rate SLA")

            if (sla_limit is None or sla_limit == 0) and (success_rate_sla is None or success_rate_sla == 0):
                summary_data["transactions_without_sla"].append(txn_name)
                continue

            response_time_sla_met = (
                "N/A" if sla_limit is None or sla_limit == 0
                else "Yes" if pXX_response <= sla_limit
                else "No"
            )

            # Check TPS compliance - achieved vs expected
            expected_tps = txn.get("Expected Throughput in API(TPS)", 0)
            achieved_tps = txn.get("Achieved Throughput in API(TPS)", 0)

            if expected_tps is None or expected_tps == 0:
                tps_met = "N/A"
            else:
                # TPS is met if achieved >= 95% of expected (5% tolerance)
                tps_met = "Yes" if achieved_tps >= (expected_tps * 0.95) else "No"

            pass_count = txn.get("Pass", 0) or 0
            fail_count = txn.get("Fail", 0) or 0
            total_count = pass_count + fail_count
            success_rate = txn.get("Transaction Success Rate")
            if success_rate is None and total_count > 0:
                success_rate = pass_count / total_count * 100
            success_rate_sla_met = (
                "N/A" if success_rate_sla is None or success_rate is None
                else "Yes" if success_rate >= success_rate_sla
                else "No"
            )

            txn_data = {
                "name": txn_name,
                "average_response_time": avg_response,
                f"percentile_{percentile_value}_response_time": pXX_response,
                "minimum": txn.get("Minimum", 0),
                "maximum": txn.get("Maximum", 0),
                "std_deviation": txn.get("Std. Deviation", 0),
                f"percentile_{percentile_value}": txn.get(percentile_col, 0),
                "sla": sla_limit,
                "response_time_sla_met": response_time_sla_met,
                "pass_count": pass_count,
                "fail_count": fail_count,
                "transaction_success_rate": success_rate,
                "success_rate_sla": success_rate_sla,
                "success_rate_sla_met": success_rate_sla_met,
                "expected_tps": expected_tps,
                "achieved_tps": achieved_tps,
                "tps_met": tps_met,
                "error_rate": txn.get("Error_Rate", 0),
                "error_status": txn.get("Error_Status", "N/A"),
                "acceptable_error_rate": txn.get("Acceptable_Error_Rate", 2.0)
            }
            summary_data["transactions"].append(txn_data)

            if response_time_sla_met != "N/A":
                if response_time_sla_met == "Yes":
                    response_time_sla_met_count += 1
                else:
                    sla_not_met_count += 1
                    failed_sla_txns.append(txn_name)

            if success_rate_sla_met != "N/A":
                if success_rate_sla_met == "Yes":
                    success_rate_sla_met_count += 1
                else:
                    success_rate_sla_not_met_count += 1
                    failed_success_rate_txns.append(txn_name)

            # Count TPS met/not met
            if tps_met == "Yes":
                tps_met_count += 1
            elif tps_met == "No":
                tps_not_met_count += 1
                failed_tps_txns.append(txn_name)
            # Skip counting N/A

            overall_checks = []
            if sla_limit is not None and sla_limit > 0:
                overall_checks.append(response_time_sla_met)
            if expected_tps is not None and expected_tps > 0:
                overall_checks.append(tps_met)
            if success_rate_sla is not None and success_rate_sla > 0:
                overall_checks.append(success_rate_sla_met)

            if overall_checks:
                if all(check == "Yes" for check in overall_checks):
                    overall_sla_met_count += 1
                else:
                    overall_sla_not_met_count += 1
                    failed_overall_sla_txns.append(txn_name)
                    # Add detailed failure information
                    failure_detail = {
                        "transaction_name": txn_name,
                        "response_time_failed": response_time_sla_met == "No",
                        "tps_failed": tps_met == "No",
                        "success_rate_failed": success_rate_sla_met == "No",
                        f"percentile_{percentile_value}": pXX_response,
                        "sla_limit": sla_limit,
                        "achieved_tps": achieved_tps,
                        "expected_tps": expected_tps,
                        "transaction_success_rate": success_rate,
                        "success_rate_sla": success_rate_sla
                    }
                    failed_details.append(failure_detail)

            total_pass += txn.get("Pass", 0)
            total_fail += txn.get("Fail", 0)

        # Update total_transactions to reflect only SLA transactions analyzed
        summary_data["total_transactions"] = len(summary_data["transactions"])
        summary_data["response_time_sla_met_count"] = response_time_sla_met_count
        summary_data["sla_not_met_count"] = sla_not_met_count
        summary_data["success_rate_sla_met_count"] = success_rate_sla_met_count
        summary_data["success_rate_sla_not_met_count"] = success_rate_sla_not_met_count
        summary_data["tps_met_count"] = tps_met_count
        summary_data["tps_not_met_count"] = tps_not_met_count
        summary_data["overall_sla_met_count"] = overall_sla_met_count
        summary_data["overall_sla_not_met_count"] = overall_sla_not_met_count
        summary_data["total_pass"] = total_pass
        summary_data["total_fail"] = total_fail
        summary_data["failed_sla_transactions"] = failed_sla_txns
        summary_data["failed_success_rate_transactions"] = failed_success_rate_txns
        summary_data["failed_tps_transactions"] = failed_tps_txns
        summary_data["failed_overall_sla_transactions"] = failed_overall_sla_txns
        summary_data["failed_transaction_details"] = failed_details  # Add detailed failure info
        
        # Add steady state vs full duration comparison if available
        if comparison_data:
            summary_data["steady_vs_full_comparison"] = {
                "has_issues": comparison_data.get("has_issues_outside_steady_state", False),
                "issue_description": comparison_data.get("issue_description", ""),
                "transactions_with_differences": comparison_data.get("transactions_with_differences", []),
                "overall_summary": comparison_data.get("overall_summary", {}),
                "llm_analysis": comparison_data.get("llm_analysis", None)  # Include LLM analysis
            }
        else:
            summary_data["steady_vs_full_comparison"] = None
        
        # Create LLM prompt
        system_prompt = """You are a performance testing expert. Analyze the LoadRunner test results and provide a concise high-level summary with actionable recommendations.

Provide your response in this format:

**SLA Status:** Met / Partially Met / Not Met
  - If 'Partially Met', always state the explicit reason after the status, e.g.:
    • 'Partially Met -- Reason: Some transactions failed SLA requirements.'
    • 'Partially Met -- Reason: Some transactions do not have SLA value defined.'
    • 'Partially Met -- Reason: Some transactions met SLA and some do not have SLA value defined.'

**Overall SLA Compliance:**
- X% (Y out of Z transactions) met overall SLA
- Failed Transactions:
    • [Transaction Name] - Response Time SLA Failed (95th percentile: Xs vs SLA: Ys)
    • [Transaction Name] - TPS Failed (achieved: X TPS vs expected: Y TPS)
    • [Transaction Name] - Transaction Success Rate SLA Failed (actual: X% vs SLA: Y%)
- List of transaction names without defined SLA
**Summary:**
[4-5 sentences covering: transactions tested, pass/fail counts, Response Time SLA, TPS, Transaction Success Rate SLA, overall compliance, and specific transactions that failed each type]

**Steady State vs Full Duration Analysis:**
[IMPORTANT: 
- If both steady state and full duration files were analyzed (comparison data available):
  * If llm_analysis is available in comparison data, use its summary and key_transactions
  * Otherwise use rule-based issue_description
  * Always state whether steady state reflects the overall test
- If only ONE file exists (no comparison data):
  * State: "No comparison between steady state and full duration is available. Analysis is done on {FILE_NAME}"
  * Use the specific file name provided in the context (e.g., "SteadyStateSummary.xlsx" or "FullDurationSummary.xlsx")
]

**Bottleneck Identification:**
[If bottlenecks detected, identify the PRIMARY bottleneck type and affected transactions. If no bottlenecks, state "No significant bottlenecks detected."]

**Recommended Actions:**
[3-5 bullet points with specific, actionable recommendations based on the findings]

Focus on:
1. **SLA STATUS** - Provide overall test status:
     - "Met" if all transactions met SLA and all transactions have SLA values defined.
     - "Partially Met" if some transactions failed SLA requirements (all have SLA defined).
     - "Partially Met" if some transactions do not have SLA value defined (all others met SLA).
     - "Partially Met" if some transactions met SLA and some do not have SLA value defined.
     - "Not Met" if all transactions failed overall SLA.
     - Display prominently at the top of the summary
2. **OVERALL SLA PERCENTAGE** - Calculate and display clearly:
   - Percentage: (overall_sla_met_count / total_transactions) × 100
   - Format: "X% (Y out of Z transactions) met overall SLA"
3. **FAILED TRANSACTIONS BREAKDOWN** - For each transaction that failed overall SLA, specify:
   - Transaction name
   - What failed: "Response Time SLA Failed", "TPS Failed", or "Both Response Time and TPS Failed"
   - For Response Time failures: Show "95th percentile: X.XXXs vs SLA: Y.XXXs"
   - For TPS failures: Show "achieved: X.XX TPS vs expected: Y.XX TPS"
   - Group by failure type for clarity
4. How many transactions were tested and overall pass/fail counts
5. **RESPONSE TIME SLA COMPLIANCE** - how many met vs didn't meet response time SLA requirements (based on 95th percentile response time)
   - Provide percentage: "X% (Y out of Z transactions with defined SLA) met response time SLA"
   - Name specific transactions that failed: "Failed transactions: [list transaction names]"
6. **TPS COMPLIANCE** - how many met vs didn't meet throughput targets (achieved TPS >= 95% of expected TPS)
   - Provide percentage: "X% (Y out of Z transactions with defined TPS targets) met throughput targets"
   - Name specific transactions that failed: "Failed transactions: [list transaction names]"
   - If the test achieves more than the target TPS with a buffer of 50% or higher,
    the recommendation should be to adjust throughput settings in the scenario configuration for optimal test design.
   -If the detailed metrics show:   
    Only a small number of transactions (e.g., a few) missed TPS targets
    Response times still met SLA limits
    TPS shortfall is marginal (achieved TPS is close to expected TPS)
    Then the recommendation should NOT assume application bottlenecks or configuration issues by default, and certainly not "Application is not ready for Production”.
    Instead, the recommendation should:

    Recognize that the majority of SLAs were met, except for a few borderline TPS misses.
    Suggest rerunning the test, especially if:
    Throughput was slightly under‑achieved These transactions typically pass
    Recommend fine‑tuning scenario or throughput settings (e.g., increasing target TPS or adjusting pacing/ramp-up) as the more appropriate action.
    State that the application may still pass if the throughput is aligned with the expected TPS and the test is executed again.


7. Clearly distinguish between these three types of compliance in your summary
8. **ERROR RATE ANALYSIS** - Even if response times and TPS meet SLAs:
   - Check error rate for each transaction: (fail_count / (pass_count + fail_count)) * 100
   - Compare against acceptable error rate threshold (default 2%)
   - Flag transactions with error_status "Critical" or "Warning"
   - Critical: error rate > 5% OR > 2× acceptable threshold
   - Warning: error rate > acceptable threshold
9. **STEADY STATE vs FULL DURATION** (if comparison data provided):
   - If llm_analysis is present: Use llm_analysis.summary (which explicitly states if steady state reflects overall test)
   - Use llm_analysis.key_transactions to identify the most significant transactions
   - Include llm_analysis.root_cause for explaining why differences exist
   - Use llm_analysis.recommendations for specific actions
   - Fallback to rule-based issue_description if llm_analysis is not available
   - Report transactions with significant differences (>1% error rate increase, >10% response time increase, >10% TPS decrease)
   - Recommend further investigation if full duration metrics are worse than steady state
10. **THROUGHPUT ANALYSIS** - Check TPS compliance for each transaction:
   - Compare achieved_tps vs expected_tps
   - Each transaction has tps_met field: "Yes" (achieved >= 95% of expected), "No" (achieved < 95% of expected), or "N/A"
   - Report which transactions failed to meet TPS targets
   - Low TPS can indicate application bottlenecks, resource constraints, or load generation issues
**TRANSACTION SUCCESS RATE SLA COMPLIANCE** - compare each observed success rate (pass_count / (pass_count + fail_count) × 100) with that transaction's configured SLA. Report the number met and not met, name every transaction below target, and include actual and target percentages.
11. **BOTTLENECK ANALYSIS** - Identify transactions with BOTH:
   - SLA failures (95th percentile response time > SLA limit)
   - Low throughput (achieved TPS significantly lower than expected TPS)
   These are PRIMARY APPLICATION BOTTLENECKS that need immediate attention
12. Classify bottleneck severity:
   - CRITICAL: SLA failed AND achieved TPS < 50% of expected TPS
   - HIGH: SLA failed AND achieved TPS < 80% of expected TPS
   - MEDIUM: SLA failed OR low TPS individually
13. For each bottleneck transaction, indicate likely root cause:
   - High response time + low TPS = Application code inefficiency or database query issues
   - High max response time with high std deviation = Inconsistent performance, possible resource contention
   - High failure count = Application errors or timeouts
14. **ERROR PATTERN RECOGNITION** - Analyze error distribution across transactions:
   - **Transaction-type patterns**: Do similar transactions (e.g., all "Search_*" or "Update_*" transactions) show similar error rates?
   - **Severity clustering**: Are all Critical errors concentrated in a few transactions or spread across many?
   - **Error correlation**: Do transactions with high error rates also have high response times or low TPS?
   - **Outlier detection**: Are there transactions with dramatically different error behavior compared to others?
12. **ROOT CAUSE CORRELATION** - Connect performance issues across data sources:
   - **Infrastructure correlation**: If transaction errors are high AND Dynatrace shows CPU/Memory >80%, root cause is likely RESOURCE EXHAUSTION
   - **Database correlation**: If transaction errors are high AND Azure shows throttling/high RU consumption, root cause is likely DATABASE CAPACITY
   - **Application isolation**: If transaction errors are high BUT infrastructure metrics are normal (<70%), root cause is likely APPLICATION CODE DEFECTS
   - **Network/Load issues**: If TPS is low BUT response times are normal, root cause is likely LOAD GENERATION or NETWORK CONSTRAINTS
   - **Cascading failures**: If multiple related transactions fail together, identify the UPSTREAM dependency causing the cascade
13. **TREND ANALYSIS** - Detect performance degradation patterns:
   - **Gradual degradation**: Compare standard deviation - high std dev suggests performance deteriorates over time (e.g., memory leaks, cache saturation)
   - **Sudden spikes**: Large gap between average and maximum response times indicates INTERMITTENT ISSUES (e.g., garbage collection, batch jobs)
   - **Consistency check**: Low std deviation with high response times = CONSISTENT BOTTLENECK (application code issue)
   - **Error progression**: If steady state comparison shows increasing errors during ramp-up, indicates WARMUP ISSUES; if increasing during steady state, indicates RESOURCE EXHAUSTION
   - **Throughput trends**: Achieved TPS < expected in steady state suggests SUSTAINED BOTTLENECK; achieved TPS drops over time suggests DEGRADATION

IMPORTANT: 
- SLA compliance is measured using 95th PERCENTILE response time (not average)
- TPS compliance is measured as achieved TPS >= 95% of expected TPS
- Transaction success-rate compliance compares pass_count / (pass_count + fail_count) × 100 with the configured per-transaction threshold
- Error rates > acceptable threshold are ISSUES even if SLA is met
- Lower achieved TPS compared to expected TPS is a PERFORMANCE PROBLEM
- Each transaction has response_time_sla_met, tps_met, success_rate_sla_met, and error_status indicators
- Transactions failing BOTH SLA AND TPS targets are CRITICAL BOTTLENECKS
- Include statement about full duration analysis (ramp-up/ramp-down) IF analysis includes FullDurationSummary WITHOUT comparison
- **PATTERN RECOGNITION**: Look for commonalities in failing transactions (naming patterns, similar error rates, correlated metrics)
- **ROOT CAUSE PRIORITY**: Infrastructure → Database → Application → Network (check in this order)
- **TREND DETECTION**: Use std_deviation and min/max values to identify degradation patterns
- Prioritize recommendations based on business impact and severity

Be direct and specific. Use business-friendly language."""

        human_prompt = f"""Analyze this LoadRunner test data and provide a high-level summary with recommended actions:

{json.dumps(summary_data, indent=2)}

Key metrics provided for each transaction:
- response_time_sla_met: "Yes"/"No"/"N/A" (whether 95th percentile response time meets SLA)
- tps_met: "Yes"/"No"/"N/A" (whether achieved TPS >= 95% of expected TPS)
- success_rate_sla_met: "Yes"/"No"/"N/A" based on observed success rate versus the configured threshold
- overall_sla: "Yes" only if every configured response-time, TPS, and success-rate SLA is met
- error_status: "OK"/"Warning"/"Critical" (error rate compliance)
- std_deviation: Used to detect consistency (low = consistent, high = variable performance)
- minimum/maximum: Range analysis for trend detection
- steady_vs_full_comparison: {summary_data.get('steady_vs_full_comparison')} (If null/None, only one summary file analyzed)

File Context:
- SteadyStateSummary.xlsx exists: {has_steady_state}
- FullDurationSummary.xlsx exists: {has_full_duration}
- Primary file used for analysis: {primary_file_used if primary_file_used else "Not specified"}
- IMPORTANT: If only one file exists, state: "No comparison between steady state and full duration is available. Analysis is done on {primary_file_used}"

Summary data includes:
- overall_sla_met_count: {summary_data['overall_sla_met_count']} transactions met every configured SLA
- overall_sla_not_met_count: {summary_data['overall_sla_not_met_count']} transactions failed overall SLA
- total_transactions: {summary_data['total_transactions']} transactions with defined SLA
- response_time_sla_met_count: {summary_data['response_time_sla_met_count']} transactions meeting response time SLA
- tps_met_count: {summary_data['tps_met_count']} transactions meeting TPS targets
- success_rate_sla_met_count: {summary_data['success_rate_sla_met_count']} transactions meeting Transaction Success Rate SLA
- success_rate_sla_not_met_count: {summary_data['success_rate_sla_not_met_count']} transactions below Transaction Success Rate SLA
- failed_transaction_details: Detailed breakdown of each failed transaction showing:
  * transaction_name: Name of the transaction
  * response_time_failed: true/false (whether response time SLA was not met)
  * tps_failed: true/false (whether TPS target was not met)
    * success_rate_failed: true/false (whether Transaction Success Rate SLA was not met)
  * percentile_95: Actual 95th percentile response time in seconds
  * sla_limit: Expected SLA limit in seconds
  * achieved_tps: Actual TPS achieved
  * expected_tps: Expected TPS target
- transactions_without_sla: {', '.join(summary_data['transactions_without_sla']) if summary_data['transactions_without_sla'] else 'None'}
    (These transactions did not have a defined SLA and were excluded from compliance calculations.)


CRITICAL REQUIREMENTS FOR YOUR RESPONSE:
1. START with "**SLA Status:** Met" if overall_sla_met_count equals total_transactions, "**SLA Status:** Partially Met" if only some transactions met all configured SLAs, otherwise "**SLA Status:** Not Met"
2. Calculate and display: "{summary_data['overall_sla_met_count'] / summary_data['total_transactions'] * 100 if summary_data['total_transactions'] > 0 else 0:.1f}% ({summary_data['overall_sla_met_count']} out of {summary_data['total_transactions']} transactions) met overall SLA"
3. For EACH transaction in failed_transaction_details, list:
   - Transaction name
   - If response_time_failed is true: "Response Time SLA Failed (95th percentile: X.XXXs vs SLA: Y.XXXs)"
   - If tps_failed is true: "TPS Failed (achieved: X.XX TPS vs expected: Y.XX TPS)"
    - If success_rate_failed is true: "Transaction Success Rate SLA Failed (actual: X.XX% vs SLA: Y.XX%)"
    - If multiple flags are true, state each failed SLA dimension

IMPORTANT ANALYSIS STEPS:
1. Identify ERROR PATTERNS: Look for transaction naming patterns in failures (e.g., all "Login_*" transactions failing)
2. Determine ROOT CAUSE: Correlate transaction errors with infrastructure/database metrics if available
3. Detect TRENDS: Use std_deviation and min/max spread to identify gradual degradation vs sudden spikes
4. Prioritize by BUSINESS IMPACT: Critical errors + SLA failures + low TPS = highest priority
5. If the test achieves more than the target TPS with a buffer of 50% or higher, 
   the recommendation should be to adjust throughput settings in the scenario configuration for optimal test design.

Provide a concise summary focusing on SLA status, overall SLA percentage, detailed failure breakdown, error patterns, root cause analysis, trend detection, and actionable recommendations."""

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=human_prompt)
        ]
        
        logger.info("Calling LLM for summary generation...")
        response = llm.invoke(messages)
        summary = response.content if hasattr(response, 'content') else str(response)

        # Insert explicit reason for 'Partially Met' in SLA Status if present
        # Find the SLA Status line and append the reason
        sla_status_line = ""
        reason = ""
        met_count = summary_data['overall_sla_met_count']
        total_txn = summary_data['total_transactions']
        no_sla_count = len(summary_data['transactions_without_sla'])
        fail_count = summary_data['overall_sla_not_met_count']

        if met_count == total_txn and no_sla_count == 0:
            sla_status_line = "**SLA Status:** Met"
        elif fail_count == total_txn:
            sla_status_line = "**SLA Status:** Not Met"
        elif fail_count > 0 and no_sla_count == 0:
            sla_status_line = "**SLA Status:** Partially Met"
            reason = f" -- Reason: {fail_count} transaction(s) failed SLA requirements."
        elif fail_count == 0 and no_sla_count > 0:
            sla_status_line = "**SLA Status:** Partially Met"
            reason = f" -- Reason: {no_sla_count} transaction(s) do not have SLA value defined."
        elif fail_count > 0 and no_sla_count > 0:
            sla_status_line = "**SLA Status:** Partially Met"
            reason = f" -- Reason: {fail_count} transaction(s) failed SLA and {no_sla_count} transaction(s) do not have SLA value defined."

        # Replace SLA Status line in summary with explicit reason, removing any duplicate 'Reason:' text
        import re
        summary = re.sub(r"\*\*SLA Status:\*\*\s*Met|\*\*SLA Status:\*\*\s*Partially Met( -- Reason:[^\n]*)?|\*\*SLA Status:\*\*\s*Not Met", sla_status_line + reason, summary, count=1)

        logger.info("LLM summary generated successfully")
        return summary
        
    except Exception as e:
        logger.error(f"Error generating LLM summary: {e}")
        return _generate_template_summary(lr_table)


def _generate_template_summary(lr_table: dict) -> str:
    """Generate template-based summary when LLM is unavailable - only include transactions with defined SLA"""
    import re
    
    # Detect which percentile column is present in the data
    percentile_col = None
    percentile_value = 95  # default
    if lr_table:
        sample_txn = next(iter(lr_table.values()))
        for col_name in sample_txn.keys():
            col_lower = str(col_name).lower()
            if 'percent' in col_lower or 'percentile' in col_lower:
                match = re.search(r'(\d+)', str(col_name))
                if match:
                    percentile_value = int(match.group(1))
                    percentile_col = col_name
                    break
    
    # If no percentile column detected, default to "95 Percent"
    if not percentile_col:
        percentile_col = "95 Percent"
        percentile_value = 95
    
    response_time_sla_met = 0
    sla_not_met = 0
    success_rate_sla_met_count = 0
    success_rate_sla_not_met_count = 0
    success_rate_sla_defined_count = 0
    failed_success_rate_names = []
    total_pass = 0
    total_fail = 0
    failed_sla_names = []
    sla_txns_count = 0
    no_sla_names = []

    for txn_name, txn in lr_table.items():
        # Use detected percentile for SLA comparison
        pXX_response = txn.get(percentile_col, 0) or 0
        sla_limit = txn.get("Response Time SLA")
        success_rate_sla = txn.get("Transaction Success Rate SLA")
        pass_count = txn.get("Pass", 0) or 0
        fail_count = txn.get("Fail", 0) or 0
        total_count = pass_count + fail_count
        success_rate = txn.get("Transaction Success Rate")
        if success_rate is None and total_count > 0:
            success_rate = pass_count / total_count * 100

        if (sla_limit is not None and sla_limit > 0) or (success_rate_sla is not None and success_rate_sla > 0):
            sla_txns_count += 1
            if sla_limit is not None and sla_limit > 0:
                if pXX_response <= sla_limit:
                    response_time_sla_met += 1
                else:
                    sla_not_met += 1
                    failed_sla_names.append(txn_name)
            if success_rate_sla is not None and success_rate_sla > 0:
                success_rate_sla_defined_count += 1
                if success_rate is not None:
                    if success_rate >= success_rate_sla:
                        success_rate_sla_met_count += 1
                    else:
                        success_rate_sla_not_met_count += 1
                        failed_success_rate_names.append(txn_name)
            total_pass += pass_count
            total_fail += fail_count
        else:
            no_sla_names.append(txn_name)
    
    summary = f"**Summary:**\nPerformance test completed for {sla_txns_count} transactions with defined SLA. "
    summary += f"{total_pass} transactions passed, {total_fail} failed. "
    summary += f"SLA compliance: {response_time_sla_met} transactions met SLA, {sla_not_met} did not meet SLA. "
    if success_rate_sla_defined_count:
        unavailable_count = success_rate_sla_defined_count - success_rate_sla_met_count - success_rate_sla_not_met_count
        summary += (
            f"Transaction Success Rate SLA: {success_rate_sla_met_count} met, "
            f"{success_rate_sla_not_met_count} did not meet, and {unavailable_count} unavailable "
            f"(out of {success_rate_sla_defined_count}). "
        )

    if failed_sla_names:
        summary += f"Transactions not meeting SLA: {', '.join(failed_sla_names)}.\n"
    if failed_success_rate_names:
        summary += f"Transactions below Transaction Success Rate SLA: {', '.join(failed_success_rate_names)}.\n"
    if no_sla_names:
        summary += f"Transactions with SLA value not provided: {', '.join(no_sla_names)}.\n"
    summary += "\n"
    
    summary += "**Recommended Actions:**\n"
    if failed_sla_names:
        summary += f"• Investigate and optimize transactions failing SLA: {', '.join(failed_sla_names)}\n"
        summary += "• Review application logs and database queries for performance bottlenecks\n"
        summary += "• Consider scaling resources or implementing caching strategies"
    elif total_fail > 0:
        summary += "• Investigate failed transactions for root cause analysis\n"
        summary += "• Review error logs and implement error handling improvements"
    else:
        summary += "• Continue monitoring performance trends\n"
        summary += "• Maintain current system configuration and resource allocation"
    
    return summary


def _build_loadrunner_table(lr_table: dict, sla_data: dict = None) -> str:
    """Build HTML table for LoadRunner detailed results
    
    Args:
        lr_table: Dictionary with transaction names as keys and metrics as values
        sla_data: SLA configuration data with response_time_sla, tps, and url mappings
    """
    
    if not lr_table or not isinstance(lr_table, dict):
        return "<p>No LoadRunner data available.</p>"
    
    # Get the order of transactions from SLA file (if available)
    sla_order = []
    if sla_data and isinstance(sla_data, dict):
        response_time_sla = sla_data.get("response_time_sla", {})
        if response_time_sla:
            sla_order = list(response_time_sla.keys())
    
    # Separate transactions with SLA from those without SLA
    # SLA transactions come first (in SLA file order), non-SLA transactions at the end
    sla_transactions = []
    non_sla_transactions = []
    
    for txn_name, txn in lr_table.items():
        sla_limit = txn.get("Response Time SLA")
        if sla_limit is not None and sla_limit != 0:
            sla_transactions.append((txn_name, txn))
        else:
            non_sla_transactions.append((txn_name, txn))
    
    # Sort SLA transactions by the order they appear in the SLA file
    if sla_order:
        def get_sla_order_index(item):
            txn_name = item[0]
            try:
                return sla_order.index(txn_name)
            except ValueError:
                # If not found in SLA order, put at end of SLA transactions
                return len(sla_order)
        sla_transactions.sort(key=get_sla_order_index)
    
    # Combine: SLA transactions first (in SLA file order), then non-SLA transactions
    sorted_transactions = sla_transactions + non_sla_transactions
    
    # Detect which percentile column is present in the data (e.g., "90 Percent", "95 Percent", "99 Percent")
    percentile_col = None
    percentile_value = 95  # default
    if sorted_transactions:
        # Check the first transaction to see what percentile column exists
        sample_txn = sorted_transactions[0][1]
        import re
        for col_name in sample_txn.keys():
            col_lower = str(col_name).lower()
            if 'percent' in col_lower or 'percentile' in col_lower:
                match = re.search(r'(\d+)', str(col_name))
                if match:
                    percentile_value = int(match.group(1))
                    percentile_col = col_name
                    break
    
    # If no percentile column detected, default to "95 Percent"
    if not percentile_col:
        percentile_col = "95 Percent"
        percentile_value = 95
    
    # Table header with wrapper for horizontal scrolling
    html = f"""<div class="table-wrapper">
<table>
    <thead>
        <tr>
            <th>Transaction Name</th>
            <th>Response Time SLA (s)</th>
            <th>Avg (s)</th>
            <th>Min (s)</th>
            <th>Max (s)</th>
            <th>Std Dev (s)</th>
            <th>{percentile_value}% (s)</th>
            <th>Pass</th>
            <th>Fail</th>
            <th>Error Rate</th>
            <th>Transaction Success Rate SLA (%)</th>
            <th>Transaction Success Rate (%)</th>
            <th>Success Rate SLA Met</th>
            <th>Error Status</th>
            <th>Expected TPS</th>
            <th>Achieved TPS</th>
            <th>TPS Met</th>
            <th>TPS Deviation</th>
            <th>Response Time SLA Met</th>
            <th>Response Time SLA Deviation</th>
            <th>SLA Met</th>
        </tr>
    </thead>
    <tbody>
"""
    
    # Table rows - iterate through sorted transactions
    for txn_name, txn in sorted_transactions:
        # Check SLA compliance - use detected percentile for comparison
        p95_response = txn.get(percentile_col, 0) or 0
        sla_limit = txn.get("Response Time SLA")
        success_rate_sla = txn.get("Transaction Success Rate SLA")
        pass_count = txn.get("Pass", 0) or 0
        fail_count = txn.get("Fail", 0) or 0
        total_count = pass_count + fail_count
        success_rate = txn.get("Transaction Success Rate")
        if success_rate is None and total_count > 0:
            success_rate = pass_count / total_count * 100
        success_rate_sla_met = (
            "N/A" if success_rate_sla is None or success_rate is None
            else "Yes" if success_rate >= success_rate_sla
            else "No"
        )
        
        # Handle None/missing SLA values - these are non-SLA transactions
        is_non_sla = (sla_limit is None or sla_limit == 0) and (success_rate_sla is None or success_rate_sla == 0)
        row_class = "non-sla-transaction" if is_non_sla else ""
        
        if sla_limit is None or sla_limit == 0:
            response_time_sla_met = "N/A"
            sla_class = "non-sla-label"
            response_time_sla_met_display = '<span class="non-sla-label">N/A</span>'
            deviation_display = '<span class="non-sla-label">N/A</span>'
            sla_display = '<span class="non-sla-label">N/A</span>'
        else:
            response_time_sla_met = "Yes" if p95_response <= sla_limit  else "No"
            sla_class = "sla-met" if response_time_sla_met == "Yes" else "sla-not-met"
            response_time_sla_met_display = f'<span class="{sla_class}">{response_time_sla_met}</span>'
            sla_display = sla_limit
            # Calculate deviation when SLA is not met (based on detected percentile)
            if response_time_sla_met == "No":
                deviation_sec = p95_response - sla_limit
                deviation_pct = ((p95_response - sla_limit) / sla_limit) * 100
                deviation_display = f'<span class="sla-not-met">+{deviation_sec:.3f}s (+{deviation_pct:.1f}%)</span>'
            else:
                deviation_display = "-"
        
        # Format numeric values safely
        min_val = txn.get("Minimum")
        avg_val = txn.get("Average")
        max_val = txn.get("Maximum")
        std_val = txn.get("Std. Deviation")
        p95_val = txn.get(percentile_col)  # Use detected percentile column
        exp_tps_raw = txn.get("Expected Throughput in API(TPS)")
        ach_tps = txn.get("Achieved Throughput in API(TPS)")
        # Safeguard: set exp_tps to 'N/A' if missing, None, zero, or not a valid number
        if exp_tps_raw is None or exp_tps_raw == 0:
            exp_tps = "N/A"
        else:
            try:
                exp_tps = float(exp_tps_raw)
            except (TypeError, ValueError):
                exp_tps = "N/A"

        # Check TPS compliance
        if (
            exp_tps == "N/A" or ach_tps is None or ach_tps == "N/A" or
            not isinstance(exp_tps, (int, float)) or not isinstance(ach_tps, (int, float))
        ):
            tps_met = "N/A"
            if is_non_sla:
                tps_met_display = '<span class="non-sla-label">N/A</span>'
                tps_deviation_display = '<span class="non-sla-label">N/A</span>'
            else:
                tps_met_display = "N/A"
                tps_deviation_display = "N/A"
        else:
            try:
                exp_tps_numeric = float(exp_tps)
                ach_tps_numeric = float(ach_tps)
                tps_met = "Yes" if ach_tps_numeric >= exp_tps_numeric else "No"
                tps_class = "sla-met" if tps_met == "Yes" else "sla-not-met"
                tps_met_display = f'<span class="{tps_class}">{tps_met}</span>'
                # Calculate TPS deviation
                if tps_met == "No":
                    tps_diff = ach_tps_numeric - exp_tps_numeric
                    tps_pct = ((ach_tps_numeric - exp_tps_numeric) / exp_tps_numeric) * 100
                    tps_deviation_display = f'<span class="sla-not-met">{tps_diff:.2f} ({tps_pct:.1f}%)</span>'
                else:
                    # Show positive deviation (exceeding) in green
                    tps_diff = ach_tps_numeric - exp_tps_numeric
                    tps_pct = ((ach_tps_numeric - exp_tps_numeric) / exp_tps_numeric) * 100
                    if tps_diff > 0:
                        tps_deviation_display = f'<span class="sla-met">+{tps_diff:.2f} (+{tps_pct:.1f}%)</span>'
                    else:
                        tps_deviation_display = "-"
            except (TypeError, ValueError):
                tps_met = "N/A"
                tps_met_display = '<span class="non-sla-label">N/A</span>'
                tps_deviation_display = '<span class="non-sla-label">N/A</span>'
        
        # Determine overall SLA Met across all configured thresholds.
        if is_non_sla:
            overall_sla_met = "N/A"
            overall_sla_met_display = '<span class="non-sla-label">Incomplete</span>'
            txn_name_class = ""  # No color for non-SLA transactions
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
                overall_sla_met_display = '<span class="sla-met">Yes</span>'
                txn_name_class = "sla-met"  # Green for transaction name when both SLAs are met
            elif any(check == "No" for check in overall_checks):
                overall_sla_met = "No"
                overall_sla_met_display = '<span class="sla-not-met">No</span>'
                txn_name_class = "sla-not-met"
            else:
                overall_sla_met = "N/A"
                overall_sla_met_display = '<span class="non-sla-label">Incomplete</span>'
                txn_name_class = ""  # No color when N/A
        
        html += f"""        <tr class="{row_class}">
            <td class="{txn_name_class}">{txn_name}</td>
            <td>{sla_display}</td>
            <td>{f"{avg_val:.3f}" if avg_val is not None else "N/A"}</td>
            <td>{f"{min_val:.3f}" if min_val is not None else "N/A"}</td>
            <td>{f"{max_val:.3f}" if max_val is not None else "N/A"}</td>
            <td>{f"{std_val:.3f}" if std_val is not None else "N/A"}</td>
            <td>{f"{p95_val:.3f}" if p95_val is not None else "N/A"}</td>
            <td>{txn.get("Pass", "N/A")}</td>
            <td>{txn.get("Fail", "N/A")}</td>
            <td>{txn.get("Error_Rate", "N/A") if txn.get("Error_Rate") is not None else "N/A"}</td>
            <td>{f"{success_rate_sla:.2f}" if isinstance(success_rate_sla, (int, float)) else "N/A"}</td>
            <td>{f"{success_rate:.2f}" if isinstance(success_rate, (int, float)) else "N/A"}</td>
            <td>{success_rate_sla_met}</td>
            <td>{txn.get("Error_Status", "N/A") or "N/A"}</td>
            <td>{f"{float(exp_tps):.2f}" if exp_tps is not None and isinstance(exp_tps, (int, float)) else (exp_tps if exp_tps == "N/A" else "N/A")}</td>
            <td>{f"{float(ach_tps):.2f}" if ach_tps is not None and isinstance(ach_tps, (int, float)) else (ach_tps if ach_tps == "N/A" else "N/A")}</td>
            <td>{tps_met_display}</td>
            <td>{tps_deviation_display}</td>
            <td>{response_time_sla_met_display}</td>
            <td>{deviation_display}</td>
            <td>{overall_sla_met_display}</td>
        </tr>
"""
    
    html += """    </tbody>
</table>
</div>"""
    
    return html


def _generate_dynatrace_summary(dt_table: list) -> str:
    """Generate high-level summary for Dynatrace resource utilization using LLM"""
    
    if not dt_table or not isinstance(dt_table, list):
        return "No Dynatrace resource utilization data available for analysis."
    
    try:
        from app.pts.pts_utils import get_llm
        from langchain_core.messages import SystemMessage, HumanMessage
        
        llm = get_llm()
        if not llm:
            logger.warning("LLM not available, using template summary for Dynatrace")
            return _generate_dynatrace_template_summary(dt_table)
        
        # Prepare data for LLM analysis
        summary_data = {
            "total_services": len(dt_table),
            "services": []
        }
        
        high_cpu_services = []
        high_memory_services = []
        bottleneck_services = []
        cpu_range = {"min": 100, "max": 0, "avg": 0}
        memory_range = {"min": 100, "max": 0, "avg": 0}
        
        total_cpu = 0
        total_memory = 0
        
        for service in dt_table:
            service_name = service.get("service_name", "Unknown")
            host_id = service.get("host_id", "N/A")
            instance_id = service.get("instance_id", "N/A")
            instance_name = service.get("instance_name", "N/A")
            memory_allocation = service.get("memory_allocation_gb", 0)
            memory_total = service.get("memory_total_gb", 0)
            avg_cpu = service.get("avg_cpu_percent", 0) or 0
            avg_memory = service.get("avg_memory_percent", 0) or 0
            
            service_data = {
                "service_name": service_name,
                "host_id": host_id,
                "instance_id": instance_id,
                "instance_name": instance_name,
                "memory_allocation_gb": memory_allocation,
                "memory_total_gb": memory_total,
                "avg_cpu_percent": avg_cpu,
                "avg_memory_percent": avg_memory
            }
            summary_data["services"].append(service_data)
            
            # Track CPU/Memory ranges
            cpu_range["min"] = min(cpu_range["min"], avg_cpu)
            cpu_range["max"] = max(cpu_range["max"], avg_cpu)
            memory_range["min"] = min(memory_range["min"], avg_memory)
            memory_range["max"] = max(memory_range["max"], avg_memory)
            
            total_cpu += avg_cpu
            total_memory += avg_memory
            
            # Identify high utilization (>70%)
            if avg_cpu > 70:
                high_cpu_services.append({"name": service_name, "cpu": avg_cpu})
            if avg_memory > 70:
                high_memory_services.append({"name": service_name, "memory": avg_memory})
            
            # Identify bottlenecks (>80% CPU or Memory)
            if avg_cpu > 80 or avg_memory > 80:
                bottleneck_services.append({
                    "name": service_name,
                    "cpu": avg_cpu,
                    "memory": avg_memory
                })
        
        cpu_range["avg"] = total_cpu / len(dt_table) if dt_table else 0
        memory_range["avg"] = total_memory / len(dt_table) if dt_table else 0
        
        summary_data["cpu_range"] = cpu_range
        summary_data["memory_range"] = memory_range
        summary_data["high_cpu_services"] = high_cpu_services
        summary_data["high_memory_services"] = high_memory_services
        summary_data["bottleneck_services"] = bottleneck_services
        
        # Create LLM prompt
        system_prompt = """You are a performance testing expert analyzing Dynatrace resource utilization data. Provide a concise summary with actionable recommendations.

Provide your response in this format:

**Summary:**
[3-4 sentences covering: overall CPU/memory utilization, services within/exceeding limits, and bottlenecks]

**Infrastructure Bottleneck Identification:**
[If bottlenecks detected, identify services/instances causing infrastructure bottlenecks. If no bottlenecks, state "No infrastructure bottlenecks detected."]

**Recommended Actions:**
[3-5 bullet points with specific, actionable recommendations based on the findings]

Focus on:
1. Overall CPU and memory utilization across all services (min, max, average ranges)
2. Which services/instances are within acceptable limits (<70%) vs high utilization (>70%)
3. **INFRASTRUCTURE BOTTLENECK ANALYSIS** - Identify services with:
   - CRITICAL: CPU or Memory >90% (immediate scaling required)
   - HIGH: CPU or Memory 80-90% (bottleneck causing performance degradation)
   - MEDIUM: CPU or Memory 70-80% (approaching capacity limits)
4. Which specific services/instances have the highest CPU and memory utilization
5. For each bottleneck service, indicate likely impact:
   - High CPU = Compute-bound operations, slow request processing
   - High Memory = Memory leaks, large data caching, or insufficient heap size
   - Both high = Severe resource exhaustion, likely causing application slowdowns
6. **PATTERN RECOGNITION** - Analyze resource utilization patterns:
   - **Service clustering**: Do similar services (same service_name) show similar resource patterns?
   - **Outlier detection**: Are there services with dramatically different CPU/Memory usage compared to peers?
   - **Balance analysis**: Is load distributed evenly across instances or concentrated on specific hosts?
   - **Resource correlation**: Do services with high CPU also have high Memory, or are they independent?
7. **ROOT CAUSE IDENTIFICATION** - Determine infrastructure impact on application:
   - If CPU/Memory >80% across MULTIPLE services → **SYSTEM-WIDE RESOURCE EXHAUSTION** (scaling needed)
   - If CPU/Memory >80% on SPECIFIC services → **SERVICE-SPECIFIC BOTTLENECK** (optimize that service)
   - If CPU high but Memory normal → **CPU-BOUND OPERATIONS** (algorithm optimization or more cores)
   - If Memory high but CPU normal → **MEMORY-INTENSIVE OPERATIONS** (memory leaks or increase heap)
   - If BOTH high → **SEVERE BOTTLENECK** (immediate scaling + code optimization)
8. **TREND DETECTION** - Identify resource utilization patterns:
   - Compare min/max/avg ranges to detect variability
   - High max with low avg suggests **INTERMITTENT SPIKES** (batch jobs, GC pauses)
   - High avg with high max suggests **SUSTAINED LOAD** (insufficient capacity)
   - Low avg with high max suggests **LOAD IMBALANCE** (uneven distribution)
9. **CORRELATION GUIDANCE**: If you see infrastructure bottlenecks (>80%):
   - This is likely THE ROOT CAUSE of application performance issues
   - Slow API response times are probably due to insufficient resources
   - High error rates may be caused by resource exhaustion (timeouts, OOM errors)
   - Recommend immediate scaling or optimization
10. Specific actions (e.g., scale instances, optimize memory usage, investigate bottlenecks, add monitoring, rebalance load)

IMPORTANT:
- Services with >80% CPU or Memory are INFRASTRUCTURE BOTTLENECKS
- These bottlenecks directly impact application response times and throughput
- **PATTERN ANALYSIS**: Look for commonalities in high-utilization services (same host, same service type)
- **ROOT CAUSE PRIORITY**: System-wide exhaustion vs service-specific bottleneck
- **TREND DETECTION**: Use min/max/avg to identify spikes vs sustained load
- Prioritize by severity (>90% is critical, 80-90% is high priority)

Be direct and actionable. Use business-friendly language."""

        human_prompt = f"""Analyze this Dynatrace resource utilization data and provide a high-level summary with recommended actions:

{json.dumps(summary_data, indent=2)}

Key data provided:
- cpu_range/memory_range: min/max/avg values across all services
- bottleneck_services: Services with >80% CPU or Memory
- Service distribution: Multiple instances per service

IMPORTANT ANALYSIS STEPS:
1. Identify RESOURCE PATTERNS: Check if similar services show similar utilization (clustering)
2. Detect OUTLIERS: Find services with abnormal CPU/Memory compared to peers
3. Determine ROOT CAUSE: System-wide exhaustion vs service-specific bottleneck
4. Analyze TRENDS: Use min/max/avg spread to identify spikes vs sustained load
5. Correlate with APPLICATION: High resource usage likely causes slow response times and errors

Focus on: CPU/memory ranges, services within/exceeding limits, bottlenecks, patterns, root cause analysis, and actionable recommendations."""

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=human_prompt)
        ]
        
        logger.info("Calling LLM for Dynatrace summary generation...")
        response = llm.invoke(messages)
        summary = response.content if hasattr(response, 'content') else str(response)
        
        logger.info("Dynatrace LLM summary generated successfully")
        return summary
        
    except Exception as e:
        logger.error(f"Error generating Dynatrace LLM summary: {e}", exc_info=True)
        return _generate_dynatrace_template_summary(dt_table)


def _generate_dynatrace_template_summary(dt_table: list) -> str:
    """Generate template-based summary for Dynatrace when LLM is unavailable"""
    
    total_services = len(dt_table)
    high_cpu = []
    high_memory = []
    bottlenecks = []
    
    cpu_values = []
    memory_values = []
    
    for service in dt_table:
        service_name = service.get("service_name", "Unknown")
        host_id = service.get("host_id", "N/A")
        instance_id = service.get("instance_id", "N/A")
        instance_name = service.get("instance_name", "N/A")
        memory_allocation = service.get("memory_allocation_gb", 0)
        avg_cpu = service.get("avg_cpu_percent", 0) or 0
        avg_memory = service.get("avg_memory_percent", 0) or 0
        
        cpu_values.append(avg_cpu)
        memory_values.append(avg_memory)
        
        # Use instance_id for identification (more specific than service name)
        instance_label = f"{service_name} (Host: {host_id}, Instance: {instance_id})"
        
        if avg_cpu > 70:
            high_cpu.append(f"{instance_label} - {avg_cpu:.1f}% CPU")
        if avg_memory > 70:
            high_memory.append(f"{instance_label} - {avg_memory:.1f}% Memory")
        if avg_cpu > 80 or avg_memory > 80:
            bottlenecks.append(instance_label)
    
    avg_cpu = sum(cpu_values) / len(cpu_values) if cpu_values else 0
    avg_memory = sum(memory_values) / len(memory_values) if memory_values else 0
    max_cpu = max(cpu_values) if cpu_values else 0
    max_memory = max(memory_values) if memory_values else 0
    
    summary = f"**Summary:**\nAnalyzed {total_services} services. "
    summary += f"CPU utilization: average {avg_cpu:.1f}%, peak {max_cpu:.1f}%. "
    summary += f"Memory utilization: average {avg_memory:.1f}%, peak {max_memory:.1f}%. "
    
    if bottlenecks:
        summary += f"Bottlenecks detected: {', '.join(bottlenecks)} require immediate attention.\n\n"
    elif high_cpu or high_memory:
        summary += f"Services approaching limits: {', '.join(set(high_cpu + high_memory))}.\n\n"
    else:
        summary += "All services operating within acceptable resource limits.\n\n"
    
    summary += "**Recommended Actions:**\n"
    if bottlenecks:
        summary += f"• Immediately investigate and optimize: {', '.join(bottlenecks)}\n"
        summary += "• Scale up instances with high resource utilization (>80%)\n"
        summary += "• Review application code for memory leaks and CPU-intensive operations\n"
        summary += "• Consider horizontal scaling to distribute load"
    elif high_cpu or high_memory:
        summary += "• Monitor services approaching resource limits (>70%)\n"
        summary += "• Plan capacity upgrades before reaching critical thresholds\n"
        summary += "• Optimize resource-intensive services"
    else:
        summary += "• Continue regular monitoring of resource utilization\n"
        summary += "• Maintain current resource allocation\n"
        summary += "• Document baseline performance for future comparisons"
    
    return summary


def _generate_connection_control_summary(connection_control_data: dict) -> str:
    """Generate high-level summary for ConnectionsPerSecond and Controller resources data using LLM."""

    analytics = connection_control_data.get("analytics", {}) if isinstance(connection_control_data, dict) else {}
    connections = analytics.get("connections", {}) if isinstance(analytics, dict) else {}
    resources = analytics.get("resources", {}) if isinstance(analytics, dict) else {}
    resource_table = analytics.get("resource_table", []) if isinstance(analytics, dict) else []

    if not analytics:
        return "No ConnectionsPerSecond or ControllerandLoadGeneratorsResources analytics data available."

    try:
        from app.pts.pts_utils import get_llm
        from langchain_core.messages import SystemMessage, HumanMessage

        llm = get_llm()
        if not llm:
            return _generate_connection_control_template_summary(connection_control_data)

        summary_data = {
            "files": {
                "connections_found": connection_control_data.get("connections_found", False),
                "resources_found": connection_control_data.get("resources_found", False),
                "connections_columns": connection_control_data.get("connections_columns", []),
                "resources_columns": connection_control_data.get("resources_columns", [])
            },
            "connections": connections,
            "resources": resources,
            "resource_table_top": resource_table[:10],
            "observations": analytics.get("observations", [])
        }

        system_prompt = """You are a performance engineering expert analyzing two LoadRunner infrastructure files:
1) ConnectionsPerSecond.csv
2) ControllerandLoadGeneratorsResources.csv

Produce a concise operational insight summary in this exact markdown structure:

**Summary:**
[2-3 sentences describing connection trend and controller/load-generator health]

**Key Observations:**
- [Connection throughput observation with peak/average and implication]
- [CPU utilization observation with risk level and sustained-threshold behavior]
- [Memory utilization observation with risk level and sustained-threshold behavior]
- [Disk utilization observation - CRITICAL if peak approaches 100%]
- [Host-level concentration or hotspot pattern]

**Bottleneck Identification:**
[State PRIMARY bottleneck layer and impacted hosts/components. If none, explicitly say no critical bottleneck.]

**Recommended Actions:**
- [3-5 specific, actionable steps]

Rules:
- Classify CPU/Memory severity using: >=90% Critical, 80-89% High, 70-79% Medium, <70% Normal.
- Raise WARNING when CPU >70% sustained for >=120 seconds on LG/Controller hosts.
- Raise WARNING when Memory >80% sustained for >=120 seconds on LG/Controller hosts.
- Raise CRITICAL when Disk usage spikes to >=95% (especially 100%) on any LG/Controller host.
- Prioritize hosts with the highest peak CPU or peak memory.
- Correlate connection peaks with CPU/memory/disk pressure when possible.
- Explicitly clarify scope: these metrics are for Load Generator and Controller machines; do not infer application server resource status if not provided.
- Keep language business-friendly and direct.
- Do not fabricate metrics that are not in the input data."""

        human_prompt = f"""Analyze this Connections/Controller resource analytics payload:

{json.dumps(summary_data, indent=2)}

Return markdown using the exact section headers requested."""

        response = llm.invoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=human_prompt)
        ])
        return response.content if hasattr(response, 'content') else str(response)
    except Exception as e:
        logger.error(f"Error generating connection/resource LLM summary: {e}", exc_info=True)
        return _generate_connection_control_template_summary(connection_control_data)


def _generate_connection_control_template_summary(connection_control_data: dict) -> str:
    """Template fallback for connection/resource summary when LLM is unavailable."""

    analytics = connection_control_data.get("analytics", {}) if isinstance(connection_control_data, dict) else {}
    connections = analytics.get("connections", {}) if isinstance(analytics, dict) else {}
    resources = analytics.get("resources", {}) if isinstance(analytics, dict) else {}
    observations = analytics.get("observations", []) if isinstance(analytics, dict) else []

    peak_conn = connections.get("peak_connections_per_sec")
    avg_conn = connections.get("avg_connections_per_sec")
    cpu_peak = resources.get("cpu_peak_percent")
    mem_peak = resources.get("memory_peak_percent")
    disk_peak = resources.get("disk_peak_percent")
    high_cpu_hosts = resources.get("high_cpu_hosts", [])
    high_memory_hosts = resources.get("high_memory_hosts", [])
    critical_disk_hosts = resources.get("critical_disk_hosts", [])
    sustained_cpu_hosts = resources.get("sustained_cpu_warning_hosts", [])
    sustained_memory_hosts = resources.get("sustained_memory_warning_hosts", [])

    summary = "**Summary:**\n"
    if peak_conn is not None:
        summary += f"Connections throughput peaked at {peak_conn} (avg {avg_conn}). "
    else:
        summary += "Connections throughput data is limited. "

    if cpu_peak is not None or mem_peak is not None:
        summary += f"Controller/load-generator resource pressure observed with CPU peak {cpu_peak if cpu_peak is not None else 'N/A'}%, memory peak {mem_peak if mem_peak is not None else 'N/A'}%, and disk peak {disk_peak if disk_peak is not None else 'N/A'}%.\n\n"
    else:
        summary += "Controller/load-generator CPU and memory metrics were not fully available.\n\n"

    summary += "**Key Observations:**\n"
    if observations:
        summary += "\n".join([f"- {obs}" for obs in observations[:4]]) + "\n"
    else:
        summary += "- No significant connection or resource anomalies detected from available data.\n"

    if sustained_cpu_hosts:
        summary += f"- WARNING: CPU exceeded 70% for >=2 minutes on LG/Controller hosts: {', '.join(sorted(set(sustained_cpu_hosts)))}\n"
    if sustained_memory_hosts:
        summary += f"- WARNING: Memory exceeded 80% for >=2 minutes on LG/Controller hosts: {', '.join(sorted(set(sustained_memory_hosts)))}\n"
    if critical_disk_hosts:
        summary += f"- CRITICAL: Disk usage spike observed (>=95%, potentially 100%) on LG/Controller hosts: {', '.join(sorted(set(critical_disk_hosts)))}\n"
    summary += "- Scope clarification: Resource inferences here are limited to Load Generator/Controller machines; application-side resource metrics were not provided.\n"

    summary += "\n**Bottleneck Identification:**\n"
    if high_cpu_hosts or high_memory_hosts:
        summary += "Infrastructure bottleneck risk detected on controller/load-generator hosts with high CPU or memory peaks.\n"
    else:
        summary += "No critical controller/load-generator bottleneck detected from available metrics.\n"

    if critical_disk_hosts:
        summary += "Disk spike behavior indicates load-generator machine contention and must be treated as critical test-environment risk.\n"

    summary += "\n**Recommended Actions:**\n"
    summary += "- Validate controller and load-generator sizing for observed connection peaks.\n"
    summary += "- Investigate hosts with peak CPU or memory above 80% and tune load distribution.\n"
    summary += "- Add alerting thresholds for CPU, memory, and connection spikes before next run.\n"
    summary += "- Re-run with the same scenario after infra tuning to confirm stability."

    return summary


def _generate_http_summary(http_data: dict) -> str:

    logger.info("Generating HTTP error summary...{http_data}")
    """Generate high-level summary for HTTP error analysis using LLM
    
    Parameters
    ----------
    http_data : dict
        HTTP analysis data with keys:
        - error_count: Total number of HTTP errors
        - aggregated_count: Number of aggregated error groups
        - aggregated_errors: List of dicts with Script Name, Error Type, Host Names, Elapsed Times, Error Count
        - unique_scripts: Number of unique scripts with errors
        - unique_error_types: Number of unique error types
    
    Returns
    -------
    str
        High-level summary with error patterns, root causes, and recommendations
    """
    
    # If a list is passed instead of a dict, wrap it in a dict with expected keys
    if isinstance(http_data, list):
        http_data = {
            "error_count": len(http_data),
            "aggregated_count": len(http_data),
            "aggregated_errors": http_data,
            "unique_scripts": len(set(e.get("Script Name", "") for e in http_data)),
            "unique_error_types": len(set(e.get("Error Type", "") for e in http_data)),
        }

    if not http_data or http_data.get("error_count", 0) == 0:
        return "No HTTP 4xx or 5xx errors detected during the test. All HTTP requests completed successfully."
    
    try:
        from app.pts.pts_utils import get_llm
        from langchain_core.messages import SystemMessage, HumanMessage
        import json
        
        llm = get_llm()
        if not llm:
            logger.warning("LLM not available, using template summary for HTTP errors")
            return _generate_http_template_summary(http_data)
        
        # Prepare data for LLM analysis
        aggregated_errors = http_data.get("aggregated_errors", [])
        
        # Sort errors by count (descending) to prioritize most frequent
        # Convert to int in case Error Count is stored as string
        sorted_errors = sorted(aggregated_errors, key=lambda x: int(x.get("Error Count", 0)) if x.get("Error Count") else 0, reverse=True)
        
        # Categorize errors
        client_errors = []  # 4xx
        server_errors = []  # 5xx
        
        for error in sorted_errors:
            error_type = error.get("Error Type", "")
            error_count = error.get("Error Count", 0)
            script_name = error.get("Script Name", "Unknown")
            host_names = error.get("Host Names", "")
            elapsed_times = error.get("Elapsed Times", "")
            
            error_info = {
                "script": script_name,
                "error_type": error_type,
                "count": error_count,
                "hosts": host_names,
                "times": elapsed_times
            }
            
            # Categorize by error code range
            if "4" in error_type and any(c.isdigit() for c in error_type):
                client_errors.append(error_info)
            elif "5" in error_type and any(c.isdigit() for c in error_type):
                server_errors.append(error_info)
        
        summary_data = {
            "total_errors": http_data.get("error_count", 0),
            "unique_scripts": http_data.get("unique_scripts", 0),
            "unique_error_types": http_data.get("unique_error_types", 0),
            "aggregated_groups": http_data.get("aggregated_count", 0),
            "client_errors_4xx": client_errors[:10],  # Top 10 client errors
            "server_errors_5xx": server_errors[:10],  # Top 10 server errors
            "top_errors": sorted_errors[:10]  # Top 10 overall
        }
        
        # Create LLM prompt
        system_prompt = """You are a performance testing expert analyzing HTTP error codes from LoadRunner test results. Provide a concise summary with root cause analysis and actionable recommendations.

Provide your response in this format:

**Summary:**
[2-3 sentences covering: total errors, error distribution (4xx vs 5xx), affected scripts, and overall severity]

**Error Pattern Analysis:**
[Identify patterns in error distribution across scripts, hosts, and time periods. Note if errors are isolated or widespread.]

**Root Cause Analysis:**
[For each significant error type, provide likely root causes:
- 400 Bad Request: Invalid request format, missing parameters, malformed data
- 401 Unauthorized: Authentication failures, invalid credentials, expired tokens
- 403 Forbidden: Insufficient permissions, IP restrictions, resource access denied
- 404 Not Found: Invalid URLs, deleted resources, misconfigured routing
- 429 Too Many Requests: Rate limiting exceeded, insufficient API quotas
- 500 Internal Server Error: Application crashes, unhandled exceptions, code bugs
- 502 Bad Gateway: Upstream service failures, proxy/gateway issues
- 503 Service Unavailable: Service overload, maintenance mode, resource exhaustion
- 504 Gateway Timeout: Slow upstream services, network latency, connection timeouts]

**Recommended Actions:**
[3-5 bullet points with specific, actionable recommendations prioritized by severity and frequency]

Focus on:
1. **ERROR SEVERITY CLASSIFICATION**:
   - CRITICAL: 5xx errors (server-side failures) - indicate application/infrastructure problems
   - HIGH: High-frequency 4xx errors (>100 occurrences) - indicate client/integration issues
   - MEDIUM: Low-frequency 4xx errors (<100 occurrences) - may be expected or edge cases

2. **PATTERN RECOGNITION** - Analyze error distribution:
   - **Time-based patterns**: Do errors occur at specific elapsed times? (startup, peak load, shutdown)
   - **Script clustering**: Are errors concentrated in specific scripts? (indicates script-specific issues)
   - **Host clustering**: Are errors concentrated on specific hosts? (indicates host-specific issues)
   - **Error type patterns**: Single error type vs multiple (single = specific issue, multiple = widespread problem)

3. **ROOT CAUSE CORRELATION**:
   - If errors span MULTIPLE scripts + hosts → **SYSTEM-WIDE ISSUE** (backend service down, network problem)
   - If errors isolated to SPECIFIC script → **SCRIPT-SPECIFIC ISSUE** (test data, script logic, endpoint)
   - If errors isolated to SPECIFIC host → **HOST-SPECIFIC ISSUE** (configuration, network, resource limits)
   - If 5xx errors correlate with high CPU/Memory → **RESOURCE EXHAUSTION** (scale infrastructure)
   - If 4xx errors at test start → **AUTHENTICATION/SETUP ISSUE** (invalid tokens, missing headers)
   - If errors increase over time → **RESOURCE LEAK** (connection pool exhaustion, memory leak)

4. **IMPACT ASSESSMENT**:
   - 5xx errors directly cause transaction failures and impact SLA compliance
   - High-frequency 4xx errors may indicate integration problems or test data issues
   - Correlate with LoadRunner transaction failures to assess business impact

5. **ACTIONABLE RECOMMENDATIONS** prioritized by:
   - Severity: 5xx > frequent 4xx > infrequent 4xx
   - Scope: System-wide > script-specific > host-specific
   - Impact: Errors affecting multiple transactions > isolated errors

IMPORTANT:
- 5xx errors are CRITICAL infrastructure/application issues requiring immediate attention
- Patterns reveal root cause (time-based, script-based, host-based clustering)
- Correlate HTTP errors with infrastructure metrics and transaction failures
- Prioritize recommendations by severity and business impact"""

        human_prompt = f"""Analyze this HTTP error data from LoadRunner performance test and provide a high-level summary with root cause analysis and recommended actions:

{json.dumps(summary_data, indent=2)}

Key data provided:
- Total errors across all HTTP requests
- Error distribution: 4xx (client errors) vs 5xx (server errors)
- Error grouping by Script Name and Error Type
- Host distribution showing which servers encountered errors
- Elapsed times showing when errors occurred during the test

IMPORTANT ANALYSIS STEPS:
1. Classify error severity: 5xx (critical) vs 4xx (high/medium based on frequency)
2. Identify PATTERNS: Time-based, script-based, or host-based clustering
3. Determine ROOT CAUSE: System-wide vs script-specific vs host-specific issues
4. Assess IMPACT: How do these HTTP errors affect transaction success rates?
5. Prioritize ACTIONS: Focus on high-severity, high-frequency errors first

Focus on: Error severity classification, pattern recognition, root cause correlation, impact assessment, and prioritized actionable recommendations."""

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=human_prompt)
        ]
        
        logger.info("Calling LLM for HTTP error summary generation...")
        response = llm.invoke(messages)
        summary = response.content if hasattr(response, 'content') else str(response)
        
        logger.info("HTTP error LLM summary generated successfully")
        return summary
        
    except Exception as e:
        logger.error(f"Error generating HTTP LLM summary: {e}", exc_info=True)
        return _generate_http_template_summary(http_data)


def _generate_http_template_summary(http_data: dict) -> str:
    """Generate template-based summary for HTTP errors when LLM is unavailable"""
    
    total_errors = http_data.get("error_count", 0)
    unique_scripts = http_data.get("unique_scripts", 0)
    unique_error_types = http_data.get("unique_error_types", 0)
    aggregated_errors = http_data.get("aggregated_errors", [])
    
    # Sort by error count
    # Convert to int in case Error Count is stored as string
    sorted_errors = sorted(aggregated_errors, key=lambda x: int(x.get("Error Count", 0)) if x.get("Error Count") else 0, reverse=True)
    
    # Categorize errors
    client_errors = [e for e in sorted_errors if "4" in e.get("Error Type", "")]
    server_errors = [e for e in sorted_errors if "5" in e.get("Error Type", "")]
    
    summary = f"**Summary:**\n"
    summary += f"Detected {total_errors} HTTP errors across {unique_scripts} script(s) with {unique_error_types} unique error type(s). "
    
    if server_errors:
        summary += f"CRITICAL: {len(server_errors)} server error groups (5xx) detected indicating backend service issues. "
    if client_errors:
        summary += f"{len(client_errors)} client error groups (4xx) detected.\n\n"
    else:
        summary += "\n\n"
    
    summary += "**Top Errors:**\n"
    for i, error in enumerate(sorted_errors[:5], 1):
        script = error.get("Script Name", "Unknown")
        error_type = error.get("Error Type", "Unknown")
        count = error.get("Error Count", 0)
        summary += f"{i}. {error_type} in {script}: {count} occurrences\n"
    
    summary += "\n**Recommended Actions:**\n"
    if server_errors:
        summary += "• CRITICAL: Investigate server errors (5xx) immediately - indicates backend service failures\n"
        summary += "• Check application logs and server health during error timestamps\n"
    if client_errors:
        summary += "• Review client errors (4xx) - may indicate test data or script configuration issues\n"
    summary += "• Correlate error timestamps with infrastructure metrics (CPU, memory)\n"
    summary += "• Analyze error distribution across hosts to identify problematic servers"
    
    return summary


def _build_http_errors_table(http_errors: list) -> str:
    """Build HTML table for HTTP errors with severity-based color coding"""
    
    if not http_errors or not isinstance(http_errors, list):
        return "<p>No 4xx or 5xx HTTP errors found.</p>"
    
    # HTTP error code descriptions
    error_descriptions = {
        "400": "Bad Request - Invalid request format",
        "401": "Unauthorized - Authentication required",
        "403": "Forbidden - Access denied",
        "404": "Not Found - Resource doesn't exist",
        "429": "Too Many Requests - Rate limit exceeded",
        "500": "Internal Server Error - Application error",
        "502": "Bad Gateway - Upstream service failure",
        "503": "Service Unavailable - Service overloaded",
        "504": "Gateway Timeout - Upstream timeout"
    }
    
    # Table header
    html = """<div class="table-wrapper">
<table>
    <thead>
        <tr>
            <th>Script Name</th>
            <th>Error Type</th>
            <th>Description</th>
            <th>Error Count</th>
            <th>Severity</th>
            <th>Affected Hosts</th>
        </tr>
    </thead>
    <tbody>
"""
    
    # Table rows - one row per error group
    for error in http_errors:
        script_name = error.get("Script Name", "Unknown")
        error_type = error.get("Error Type", "Unknown")
        error_count = error.get("Error Count", 0)
        host_names = error.get("Host Names", "N/A")
        
        # Ensure error_count is an integer for comparison
        try:
            error_count = int(error_count) if error_count else 0
        except (ValueError, TypeError):
            error_count = 0
        
        # Extract error code from error type (e.g., "HTTP 500" -> "500")
        error_code = ""
        for code in error_descriptions.keys():
            if code in error_type:
                error_code = code
                break
        
        description = error_descriptions.get(error_code, "HTTP Error")
        
        # Determine severity based on error code and count
        # 5xx errors are always critical
        # 4xx errors: >100 = high, >50 = medium, <50 = low
        if error_code.startswith("5"):
            severity = "CRITICAL"
            severity_class = "error-critical"
        elif error_code.startswith("4"):
            if error_count > 100:
                severity = "HIGH"
                severity_class = "error-high"
            elif error_count > 50:
                severity = "MEDIUM"
                severity_class = "error-medium"
            else:
                severity = "LOW"
                severity_class = "error-low"
        else:
            severity = "MEDIUM"
            severity_class = "error-medium"
        
        # Display full host names without truncation
        host_names_display = str(host_names)
        
        html += f"""        <tr>
            <td>{script_name}</td>
            <td><strong>{error_type}</strong></td>
            <td>{description}</td>
            <td><strong>{error_count}</strong></td>
            <td><span class="{severity_class}">{severity}</span></td>
            <td style="font-size: 0.85em; color: #666; white-space: normal;">{host_names_display}</td>
        </tr>
"""
    
    html += """    </tbody>
</table>
</div>"""
    
    return html


def _build_errors_per_second_table(eps_errors: list) -> str:
    """Build HTML table for Errors per Second with severity-based color coding.
    
    Displays errors grouped by Parent Transaction with business context including:
    - Error count and severity
    - Time window (when errors occurred)
    - First and last error messages
    - Affected hosts, scripts, actions, and line numbers
    """
    
    if not eps_errors or not isinstance(eps_errors, list):
        return "<p>No errors found in ErrorsPerSecond file.</p>"
    
    # Table header with new columns
    html = """<div class="table-wrapper">
<table style="font-size: 0.9em;">
    <thead>
        <tr>
            <th>Parent Transaction</th>
            <th>Error Count</th>
            <th>Severity</th>
            <th>Time Window</th>
            <th>First Error</th>
            <th>Last Error</th>
            <th>Scripts</th>
            <th>Hosts</th>
            <th>Actions</th>
            <th>Line Numbers</th>
        </tr>
    </thead>
    <tbody>
"""
    
    # Table rows - one row per transaction group
    for error in eps_errors:
        parent_transaction = error.get("Parent Transaction", "Unknown")
        error_count = error.get("Error Count", 0)
        
        # Ensure error_count is an integer for comparison
        try:
            error_count = int(error_count) if error_count else 0
        except (ValueError, TypeError):
            error_count = 0
        
        unique_hosts = error.get("Unique Hosts", "N/A")
        unique_scripts = error.get("Unique Scripts", "N/A")
        unique_actions = error.get("Unique Actions", "N/A")
        unique_lines = error.get("Unique Line Numbers", "N/A")
        min_time = error.get("Min Elapsed Time", "N/A")
        max_time = error.get("Max Elapsed Time", "N/A")
        time_window = error.get("Time Window", "N/A")
        first_error = error.get("First Error Message", "N/A")
        last_error = error.get("Last Error Message", "N/A")
        
        # Determine severity based on error count
        if error_count > 1000:
            severity = "CRITICAL"
            severity_class = "error-critical"
        elif error_count > 500:
            severity = "HIGH"
            severity_class = "error-high"
        elif error_count > 100:
            severity = "MEDIUM"
            severity_class = "error-medium"
        else:
            severity = "LOW"
            severity_class = "error-low"
        
        # Format time window display (show both range and duration)
        time_info = f"{min_time} → {max_time}<br><small style='color: #888;'>({time_window})</small>"
        
        # Display full content without truncation
        first_error_display = str(first_error)
        last_error_display = str(last_error)
        scripts_display = str(unique_scripts)
        hosts_display = str(unique_hosts)
        actions_display = str(unique_actions)
        lines_display = str(unique_lines)
        
        html += f"""        <tr>
            <td><strong>{parent_transaction}</strong></td>
            <td style="text-align: center;"><strong>{error_count}</strong></td>
            <td><span class="{severity_class}">{severity}</span></td>
            <td style="font-size: 0.85em; text-align: center;">{time_info}</td>
            <td style="font-size: 0.8em; white-space: normal; word-break: break-word;">{first_error_display}</td>
            <td style="font-size: 0.8em; white-space: normal; word-break: break-word;">{last_error_display}</td>
            <td style="font-size: 0.8em; color: #666; white-space: normal;">{scripts_display}</td>
            <td style="font-size: 0.8em; color: #666; white-space: normal;">{hosts_display}</td>
            <td style="font-size: 0.8em; color: #666; white-space: normal;">{actions_display}</td>
            <td style="font-size: 0.8em; color: #666; white-space: normal;">{lines_display}</td>
        </tr>
"""
    
    html += """    </tbody>
</table>
</div>"""
    
    return html


def _build_connection_control_table(resource_table: list) -> str:
    """Build HTML table for controller/load-generator CPU and memory utilization."""

    if not resource_table or not isinstance(resource_table, list):
        return "<p>No controller/load-generator resource rows available.</p>"

    html = """<div class="table-wrapper">
<table>
    <thead>
        <tr>
            <th>Host</th>
            <th>Samples</th>
            <th>CPU Avg %</th>
            <th>CPU Peak %</th>
            <th>Memory Avg %</th>
            <th>Memory Peak %</th>
            <th>Disk Avg %</th>
            <th>Disk Peak %</th>
            <th>CPU >70% Sustained (s)</th>
            <th>Memory >80% Sustained (s)</th>
        </tr>
    </thead>
    <tbody>
"""

    for row in resource_table:
        host = row.get("host", "Unknown")
        samples = row.get("samples", "-")
        cpu_avg = row.get("cpu_avg_percent")
        cpu_peak = row.get("cpu_peak_percent")
        mem_avg = row.get("memory_avg_percent")
        mem_peak = row.get("memory_peak_percent")
        disk_avg = row.get("disk_avg_percent")
        disk_peak = row.get("disk_peak_percent")
        cpu_sustained = row.get("cpu_sustained_over_70_seconds")
        mem_sustained = row.get("memory_sustained_over_80_seconds")

        cpu_peak_class = "high-usage" if isinstance(cpu_peak, (int, float)) and cpu_peak > 80 else ("medium-usage" if isinstance(cpu_peak, (int, float)) and cpu_peak > 70 else "normal-usage")
        mem_peak_class = "high-usage" if isinstance(mem_peak, (int, float)) and mem_peak > 80 else ("medium-usage" if isinstance(mem_peak, (int, float)) and mem_peak > 70 else "normal-usage")
        disk_peak_class = "error-critical" if isinstance(disk_peak, (int, float)) and disk_peak >= 95 else ("high-usage" if isinstance(disk_peak, (int, float)) and disk_peak >= 80 else "normal-usage")
        cpu_sustained_class = "error-high" if isinstance(cpu_sustained, (int, float)) and cpu_sustained >= 120 else "normal-usage"
        mem_sustained_class = "error-high" if isinstance(mem_sustained, (int, float)) and mem_sustained >= 120 else "normal-usage"

        html += f"""        <tr>
            <td>{host}</td>
            <td>{samples}</td>
            <td>{f'{cpu_avg:.2f}' if isinstance(cpu_avg, (int, float)) else '-'}</td>
            <td class="{cpu_peak_class}">{f'{cpu_peak:.2f}' if isinstance(cpu_peak, (int, float)) else '-'}</td>
            <td>{f'{mem_avg:.2f}' if isinstance(mem_avg, (int, float)) else '-'}</td>
            <td class="{mem_peak_class}">{f'{mem_peak:.2f}' if isinstance(mem_peak, (int, float)) else '-'}</td>
            <td>{f'{disk_avg:.2f}' if isinstance(disk_avg, (int, float)) else '-'}</td>
            <td class="{disk_peak_class}">{f'{disk_peak:.2f}' if isinstance(disk_peak, (int, float)) else '-'}</td>
            <td class="{cpu_sustained_class}">{f'{cpu_sustained:.0f}' if isinstance(cpu_sustained, (int, float)) else '-'}</td>
            <td class="{mem_sustained_class}">{f'{mem_sustained:.0f}' if isinstance(mem_sustained, (int, float)) else '-'}</td>
        </tr>
"""

    html += """    </tbody>
</table>
</div>"""
    return html


def _build_connection_event_summary_table(event_summary_table: list) -> str:
    """Build HTML table for connection event totals (new vs shutdown)."""

    if not event_summary_table or not isinstance(event_summary_table, list):
        return "<p>No connection event summary available.</p>"

    html = """<div class="table-wrapper">
<table>
    <thead>
        <tr>
            <th>Connection Event</th>
            <th>Total Count</th>
        </tr>
    </thead>
    <tbody>
"""

    for row in event_summary_table:
        event_name = row.get("event", "Unknown")
        value = row.get("value", 0)
        html += f"""        <tr>
            <td>{event_name}</td>
            <td><strong>{f'{float(value):.2f}' if isinstance(value, (int, float)) else value}</strong></td>
        </tr>
"""

    html += """    </tbody>
</table>
</div>"""
    return html


def _build_connection_script_summary_table(script_summary_table: list) -> str:
    """Build HTML table for top scripts by connection events."""

    if not script_summary_table or not isinstance(script_summary_table, list):
        return "<p>No script-level connection summary available.</p>"

    html = """<div class="table-wrapper">
<table>
    <thead>
        <tr>
            <th>Script Name</th>
            <th>New Connections</th>
            <th>Connection Shutdowns</th>
            <th>Total Events</th>
        </tr>
    </thead>
    <tbody>
"""

    for row in script_summary_table:
        script_name = row.get("script_name", "Unknown")
        new_connections = row.get("new_connections", 0)
        shutdowns = row.get("connection_shutdowns", 0)
        total_events = row.get("total_events", 0)

        html += f"""        <tr>
            <td>{script_name}</td>
            <td>{f'{float(new_connections):.2f}' if isinstance(new_connections, (int, float)) else new_connections}</td>
            <td>{f'{float(shutdowns):.2f}' if isinstance(shutdowns, (int, float)) else shutdowns}</td>
            <td><strong>{f'{float(total_events):.2f}' if isinstance(total_events, (int, float)) else total_events}</strong></td>
        </tr>
"""

    html += """    </tbody>
</table>
</div>"""
    return html


def _build_dynatrace_table(dt_table: list) -> str:
    """Build HTML table for Dynatrace resource utilization per instance"""
    
    if not dt_table or not isinstance(dt_table, list):
        return "<p>No Dynatrace resource utilization data available.</p>"
    
    # Table header
    html = """<div class="table-wrapper">
<table>
    <thead>
        <tr>
            <th>Service</th>
            <th>Host ID</th>
            <th>Instance ID</th>
            <th>Memory Total (GB)</th>
            <th>Avg CPU %</th>
            <th>Avg Memory %</th>
        </tr>
    </thead>
    <tbody>
"""
    
    # Table rows - one row per instance
    for instance in dt_table:
        service_name = instance.get("service_name", "Unknown")
        host_id = instance.get("host_id", "N/A")
        instance_id = instance.get("instance_id", "N/A")
        memory_total = instance.get("memory_total_gb", 0)
        avg_cpu = instance.get("avg_cpu_percent", 0) or 0
        avg_memory = instance.get("avg_memory_percent", 0) or 0
        
        # Determine CSS class based on utilization
        cpu_class = "high-usage" if avg_cpu > 80 else ("medium-usage" if avg_cpu > 70 else "normal-usage")
        memory_class = "high-usage" if avg_memory > 80 else ("medium-usage" if avg_memory > 70 else "normal-usage")
        
        html += f"""        <tr>
            <td>{service_name}</td>
            <td>{host_id}</td>
            <td>{instance_id}</td>
            <td>{memory_total:.2f}</td>
            <td class="{cpu_class}">{avg_cpu:.1f}%</td>
            <td class="{memory_class}">{avg_memory:.1f}%</td>
        </tr>
"""
    
    html += """    </tbody>
</table>
</div>"""
    
    return html


def generate_condensed_frontend_summary(analysis_result: dict, summary: str = "") -> str:
    """Generate condensed high-level summary using LLM to synthesize insights from all data sources.
    
    This uses LLM to create a coherent executive summary from LoadRunner, Dynatrace, and Azure insights.
    Does NOT pass tables to LLM - only passes the pre-generated summaries.
    
    Args:
        analysis_result: Dictionary containing loadrunner, dynatrace, azure analysis data
        summary: Full summary markdown (not used)
        
    Returns:
        Markdown string with LLM-generated condensed executive summary
    """
    try:
        from app.pts.pts_utils import get_llm
        from langchain_core.messages import SystemMessage, HumanMessage
        
        # Extract pre-generated LLM summaries from analysis_result
        lr_summary = ""
        lr_bottleneck = ""
        lr_recommendations = []
        dt_summary = ""
        dt_bottleneck = ""
        dt_recommendations = []
        connection_summary = ""
        connection_bottleneck = ""
        connection_recommendations = []
        connection_has_scope_metrics = False
        connection_has_critical_disk_spike = False
        tps_over_target_50_percent = False
        azure_summary = ""
        comparison_summary = ""
        comparison_bottleneck = ""
        comparison_recommendations = []
        
        # LoadRunner summary
        lr_data = analysis_result.get("loadrunner", {})
        if isinstance(lr_data, dict):
            lr_summary = lr_data.get("summary", "")
            lr_bottleneck = lr_data.get("bottleneck_identification", "")
            lr_recommendations = lr_data.get("recommendations", [])
            
            # Check which summary file was used (for observation about ramp-up/ramp-down)
            per_blob_summaries = lr_data.get("per_blob_summaries", {})
            has_full_duration_only = any("FullDurationSummary" in blob for blob in per_blob_summaries.keys()) and \
                                     not any("SteadyStateSummary" in blob for blob in per_blob_summaries.keys())
            
            # Extract steady state vs full duration comparison
            comparison_data = lr_data.get("steady_vs_full_comparison")
            if comparison_data:
                llm_analysis = comparison_data.get("llm_analysis", {})
                if llm_analysis and llm_analysis.get("summary"):
                    # Use LLM-generated analysis
                    comparison_summary = f"""**Steady State vs Full Duration:**
{llm_analysis['summary']}

**Key Transactions:** {', '.join(llm_analysis.get('key_transactions', [])[:3])}

**Root Cause:** {llm_analysis.get('root_cause', 'Analysis in progress')}"""
                    comparison_bottleneck = llm_analysis.get('bottleneck_identification', '')
                    comparison_recommendations = llm_analysis.get('recommendations', [])
                else:
                    # Fallback to rule-based description
                    comparison_summary = f"**Steady State vs Full Duration:** {comparison_data.get('issue_description', 'No significant differences detected')}"
            elif has_full_duration_only:
                # FullDurationSummary includes ramp-up/ramp-down periods
                comparison_summary = "**Analysis includes ramp-up and ramp-down periods:** Full duration summary encompasses the complete test including warmup and cooldown phases."
        
        # Dynatrace summary
        dt_data = analysis_result.get("dynatrace", {})
        if isinstance(dt_data, dict):
            resource_report = dt_data.get("resource_utilization_report", {})
            dt_summary = resource_report.get("summary", "") or dt_data.get("summary", "")
            dt_bottleneck = resource_report.get("bottleneck_identification", "") or dt_data.get("bottleneck_identification", "")
            dt_recommendations = resource_report.get("recommendations", []) or dt_data.get("recommendations", [])
        
        # Azure summary
        azure_data = analysis_result.get("azure", {}) or analysis_result.get("azure_insights", {})
        if isinstance(azure_data, dict):
            azure_summary = azure_data.get("summary", "")

        # Connections/Controller resources summary
        connection_data = analysis_result.get("connection_control", {})
        if isinstance(connection_data, dict) and connection_data:
            connection_summary = connection_data.get("summary", "")
            analytics = connection_data.get("analytics", {}) if isinstance(connection_data.get("analytics", {}), dict) else {}
            resources = analytics.get("resources", {}) if isinstance(analytics, dict) else {}
            connection_has_scope_metrics = bool(connection_data.get("connections_found") or connection_data.get("resources_found") or analytics)

            critical_disk_hosts = resources.get("critical_disk_hosts", []) if isinstance(resources, dict) else []
            sustained_cpu_hosts = resources.get("sustained_cpu_warning_hosts", []) if isinstance(resources, dict) else []
            sustained_memory_hosts = resources.get("sustained_memory_warning_hosts", []) if isinstance(resources, dict) else []
            connection_has_critical_disk_spike = bool(critical_disk_hosts)

        # Check for TPS over-target by 50%+ for optimization recommendation
        lr_data = analysis_result.get("loadrunner", {})
        if isinstance(lr_data, dict):
            summary_table = lr_data.get("summary_table", [])
            if isinstance(summary_table, list):
                for txn_data in summary_table:
                    if isinstance(txn_data, dict):
                        expected_tps = txn_data.get("Expected Throughput in API(TPS)")
                        achieved_tps = txn_data.get("Achieved Throughput in API(TPS)")
                        if isinstance(expected_tps, (int, float)) and isinstance(achieved_tps, (int, float)):
                            if expected_tps > 0 and achieved_tps >= (expected_tps * 1.5):
                                tps_over_target_50_percent = True
                                break

            if critical_disk_hosts:
                connection_bottleneck = f"Critical disk pressure on load generator/controller hosts: {', '.join(sorted(set(critical_disk_hosts)))}"
            elif sustained_cpu_hosts or sustained_memory_hosts:
                connection_bottleneck = "Sustained load generator/controller resource pressure detected (CPU >70% or Memory >80% for >=2 minutes)."

            if critical_disk_hosts:
                connection_recommendations.append("Investigate and remediate LG/controller disk spikes (>=95%, including 100%) before interpreting server-side performance conclusions.")
            if sustained_cpu_hosts:
                connection_recommendations.append("Rebalance/scale load generator hosts with sustained CPU >70% for >=2 minutes to reduce client-side response inflation.")
            if sustained_memory_hosts:
                connection_recommendations.append("Increase memory headroom or reduce load concentration on LG/controller hosts sustaining memory >80% for >=2 minutes.")
            connection_recommendations.append("Document that these findings are limited to load-driving machines unless application server resource telemetry is provided.")
        
        # HTTP error summary (NEW)
        http_summary = ""
        http_bottleneck = ""
        http_recommendations = []
        http_data = analysis_result.get("http_responses", {})
        if isinstance(http_data, dict):
            if http_data.get("error_count", 0) > 0:
                aggregated_errors = http_data.get("aggregated_errors", [])
                critical_5xx = len([e for e in aggregated_errors if e.get("Error_Type", "").startswith("5")])
                client_4xx = len([e for e in aggregated_errors if e.get("Error_Type", "").startswith("4")])
                total_errors = http_data.get("error_count", 0)

                http_summary = f"HTTP Errors Detected: {total_errors} total errors ({critical_5xx} server 5xx errors, {client_4xx} client 4xx errors)"
                if http_data.get("summary"):
                    http_summary += f"\n{http_data['summary'][:300]}..."  # Include brief LLM summary

                # Extract bottleneck and recommendations from LLM insights
                llm_insights = http_data.get("llm_insights", {})
                if llm_insights:
                    http_bottleneck = llm_insights.get("bottleneck_identification", "")
                    http_recommendations = llm_insights.get("recommendations", [])
            elif "error" not in http_data:
                # File was processed but no 4xx/5xx errors were observed.
                http_summary = "HTTPResponsesperSecond file was provided and analyzed; no 4xx or 5xx errors were observed."
        
        # Error per Second summary (NEW)
        eps_summary = ""
        eps_bottleneck = ""
        eps_recommendations = []
        eps_data = analysis_result.get("errors_per_second", {})
        if isinstance(eps_data, dict) and eps_data.get("error_count", 0) > 0:
            total_errors = eps_data.get("error_count", 0)
            aggregated_count = eps_data.get("aggregated_count", 0)
            unique_scripts = eps_data.get("unique_scripts", 0)
            unique_error_types = eps_data.get("unique_error_types", 0)
            
            # Get top 3 parent transactions by error count
            aggregated_errors = eps_data.get("aggregated_errors", [])
            # Convert to int in case Error Count is stored as string
            top_transactions = sorted(aggregated_errors, key=lambda x: int(x.get("Error Count", 0)) if x.get("Error Count") else 0, reverse=True)[:3]
            
            # Build summary with transaction context
            eps_summary = f"Errors per Second Analysis: {total_errors} total errors grouped into {aggregated_count} parent transactions"
            
            if top_transactions:
                trans_details = []
                for trans in top_transactions:
                    parent_trans = trans.get("Parent Transaction", "Unknown")
                    error_count = trans.get("Error Count", 0)
                    time_window = trans.get("Time Window", "N/A")
                    first_error = trans.get("First Error Message", "")
                    # Truncate error message for summary
                    error_preview = first_error[:50] + "..." if len(first_error) > 50 else first_error
                    trans_details.append(f"{parent_trans} ({error_count} errors in {time_window}): {error_preview}")
                
                eps_summary += f"\n\nTop Affected Transactions:\n" + "\n".join([f"- {d}" for d in trans_details])
            
            # Include LLM insights summary if available
            llm_insights = eps_data.get("llm_insights", {})
            if llm_insights.get("summary"):
                eps_summary += f"\n\nAnalysis: {llm_insights['summary'][:250]}..."
            
            # Extract bottleneck and recommendations
            if llm_insights:
                eps_bottleneck = llm_insights.get("bottleneck_identification", "")
                eps_recommendations = llm_insights.get("recommendations", [])
        
        # Get LLM
        llm = get_llm()
        if not llm:
            logger.warning("LLM not available for condensed summary; using template fallback")
            return _generate_template_condensed_summary(lr_summary, dt_summary, azure_summary, comparison_summary, http_summary, eps_summary, connection_summary)
        
        # Build context from summaries only (no tables)
        context_parts = []
        
        if lr_summary and lr_summary != "No LoadRunner data available for analysis.":
            lr_context = f"**LoadRunner Analysis:**\n{lr_summary}"
            if lr_bottleneck:
                lr_context += f"\n\n**Bottleneck:** {lr_bottleneck}"
            if lr_recommendations:
                lr_context += f"\n\n**Recommendations:**\n" + "\n".join([f"- {rec}" for rec in lr_recommendations[:5]])
            context_parts.append(lr_context)
        
        # Add steady state vs full duration comparison if available
        if comparison_summary:
            comp_context = f"\n{comparison_summary}"
            if comparison_bottleneck:
                comp_context += f"\n\n**Bottleneck:** {comparison_bottleneck}"
            if comparison_recommendations:
                comp_context += f"\n\n**Recommendations:**\n" + "\n".join([f"- {rec}" for rec in comparison_recommendations[:3]])
            context_parts.append(comp_context)
        
        if dt_summary and dt_summary != "No Dynatrace resource utilization data available for analysis.":
            dt_context = f"**Dynatrace Resource Utilization:**\n{dt_summary}"
            if dt_bottleneck:
                dt_context += f"\n\n**Bottleneck:** {dt_bottleneck}"
            if dt_recommendations:
                dt_context += f"\n\n**Recommendations:**\n" + "\n".join([f"- {rec}" for rec in dt_recommendations[:5]])
            context_parts.append(dt_context)
        else:
            context_parts.append("**Dynatrace Resource Utilization:**\nResource utilization metrics were not provided; no conclusions can be drawn about infrastructure bottlenecks.")

        if connection_summary:
            connection_context = f"**Connections and Controller Resource Analysis:**\n{connection_summary}"
            if connection_bottleneck:
                connection_context += f"\n\n**Bottleneck:** {connection_bottleneck}"
            if connection_recommendations:
                connection_context += f"\n\n**Recommendations:**\n" + "\n".join([f"- {rec}" for rec in connection_recommendations[:5]])
            context_parts.append(connection_context)
        else:
            context_parts.append("**Connections and Controller Resource Analysis:**\nNo explicit LG/controller connection-resource summary was available.")

        if azure_summary:
            context_parts.append(f"**Azure Cosmos DB Performance:**\n{azure_summary}")
        else:
            context_parts.append("**Azure Cosmos DB Performance:**\nDatabase and Azure performance metrics were not provided; no conclusions can be drawn about database performance.")
        
        if http_summary:
            http_context = f"**HTTP Response Errors:**\n{http_summary}"
            if http_bottleneck:
                http_context += f"\n\n**Bottleneck:** {http_bottleneck}"
            if http_recommendations:
                http_context += f"\n\n**Recommendations:**\n" + "\n".join([f"- {rec}" for rec in http_recommendations[:5]])
            context_parts.append(http_context)
        
        if eps_summary:
            eps_context = f"**Errors per Second:**\n{eps_summary}"
            if eps_bottleneck:
                eps_context += f"\n\n**Bottleneck:** {eps_bottleneck}"
            if eps_recommendations:
                eps_context += f"\n\n**Recommendations:**\n" + "\n".join([f"- {rec}" for rec in eps_recommendations[:5]])
            context_parts.append(eps_context)
        
        combined_context = "\n\n".join(context_parts)
        
        if not combined_context:
            return "# Overall Performance Summary\n\nNo performance data available for analysis."
        
        # Create LLM prompt for executive summary
        system_prompt = """You are a senior performance testing consultant creating an executive summary for stakeholders.
Synthesize the provided analysis summaries into a concise, coherent high-level assessment.

Generate a summary with this EXACT structure and formatting:

# Overall Performance Summary

## SLA Status: [Met, Partially Met -- X transaction(s) failed SLA requirements, Partially Met -- Y transaction(s) do not have SLA value defined, Partially Met -- X transaction(s) failed SLA and Y transaction(s) do not have SLA value defined, or Not Met]

## Overall Assessment:
[A few sentences assessing system readiness and production stability based on bottlenecks and recommended actions]

## Key Observations:

• [Observation about API response times and SLA compliance - 1-2 sentences]

• [Observation about throughput/TPS achievement - 1 sentence]

• [**TPS OPTIMIZATION** - If test achieves more than target TPS with a buffer of 50% or higher, recommend adjusting throughput settings in scenario configuration for optimal test design - 1 sentence]

• [**ERRORS PER SECOND** - If Error per Second data provided, state total error count, affected parent transactions, time windows, and top error messages - 1-2 sentences]

• [**HTTP ERRORS** - If HTTP error data provided, state count of 5xx (critical server errors) and 4xx (client errors) - 1-2 sentences]

• [Observation about errors and system stability (if no specific error data above) - 1 sentence]

• [**FULL DURATION ANALYSIS** - If full duration summary file is used (includes ramp-up/ramp-down periods), state that the analysis includes complete test duration from warmup to cooldown. If steady state comparison exists, show comparison results instead. If neither, OMIT this bullet - 1-2 sentences]

• [Observation about resource utilization (CPU, memory) - 1-2 sentences]

• [**LOAD GENERATOR/CONTROLLER RESOURCES** - If Connections and Controller Resource Analysis is provided, include CPU/memory sustained-threshold warnings and any critical disk spikes (e.g., 100%) as test-environment risks; clarify scope is LG/controller side - 1-2 sentences]

• [When Connection/Controller Resource Analysis data is provided, include this exact bullet: "These metrics are ONLY from Load Generators/Controller, not application servers. Any high resource usage on these machines can affect test validity, not server performance."]

• [When Load Generator/Controller disk usage spike (>90%) is detected, include this exact bullet: "CRITICAL: Disk spike on Load Generators/Controller must be treated as a Key Observations test-validity risk."]

• [Observation about database/Azure performance if available - 1-2 sentences]

• [When ANY transaction achieved 150% or more of its target TPS (50%+ buffer), include this exact bullet: "TPS OPTIMIZATION: Test achieved significantly higher throughput than target (50%+ buffer) - consider adjusting scenario configuration for optimal test design."]

• [**BOTTLENECK IDENTIFICATION** - Synthesize ALL bottleneck identifications from all analysis sources (LoadRunner, Dynatrace, HTTP Errors, Error per Second, Steady State, Load Generators/Controller, and all the others). State the PRIMARY bottleneck layer (Application/Infrastructure/Database/Network) and root cause - 1-2 sentences]

## Recommended Actions:

• [Top recommendation - highest priority, most impactful]

• [Second recommendation]

• [Third recommendation]

• [When TPS significantly exceeds target (50%+ buffer), include: "Adjust scenario configuration to optimize test design - current TPS settings may not reflect realistic load patterns."]

• [Fourth recommendation]

• [Fifth recommendation if applicable]

---
*For detailed metrics, charts, and data tables, please refer to the analysis sections below.*

CRITICAL FORMATTING RULES:
- **ALWAYS** put each bullet point on a SEPARATE LINE with blank line between them
- Use single bullet point (•) at start of each line
- NO multi-line bullet points - each bullet is a complete observation
- NO dashes (-) - ONLY use bullets (•)
- Keep observations concise (1-2 sentences max per bullet)
- Blank line separates sections
- Blank line separates each bullet point

IMPORTANT CONTENT RULES:
- Be concise and executive-friendly
- Focus on business impact, not technical details
- Ensure SLA Status is consistent with observations
- **MANDATORY INCLUSIONS** (only when conditions are met):
  * Load Generator scope disclaimer ONLY when Connection/Controller Resource data exists
  * CRITICAL disk spike alert ONLY when LG/Controller disk usage >90% detected  
  * TPS optimization note ONLY when any transaction achieves ≥50% over target TPS (include in BOTH Key Observations AND Recommendations)
- **PATTERN RECOGNITION**: Look for commonalities across data sources:
  * Do multiple transactions from LoadRunner show similar failure patterns?
  * Do multiple services from Dynatrace show similar resource exhaustion?
  * Is there a correlation between infrastructure issues and application errors?
- **ROOT CAUSE ANALYSIS**: Synthesize findings across all layers:
  * Infrastructure → Dynatrace metrics (CPU/Memory >80% = resource bottleneck)
  * Database → Azure metrics (throttling, high RU = database bottleneck)
  * Application → LoadRunner metrics (errors with normal infrastructure = code issues)
  * Network/Load → Low TPS with normal response times = external factors
  * Cascading failures: If multiple related transactions fail together, identify the UPSTREAM dependency causing the cascade
- **TREND DETECTION**: Identify performance patterns:
  * Gradual degradation: Steady state vs full duration shows increasing issues over time
  * Sudden spikes: High std deviation or max values indicate intermittent problems
  * Consistent issues: All metrics show same pattern = systemic problem
  * Isolated issues: Only specific transactions/services affected = localized problem
- **STEADY STATE ANALYSIS**: If "Steady State vs Full Duration" data is provided:
  * State clearly if steady state reflects overall test: "Steady state analysis accurately reflects overall test performance"
  * OR flag issues: "Performance issues detected during ramp-up/ramp-down periods affecting X transactions"
  * Mention key transactions if significant differences exist
  * Include this observation in Key Observations list
- **BOTTLENECK CORRELATION**: Analyze across all data sources to identify ROOT CAUSE:
  * If LoadRunner shows slow transactions AND Dynatrace shows high CPU/Memory (>80%) → PRIMARY bottleneck is INFRASTRUCTURE (insufficient resources)
  * If LoadRunner shows slow transactions AND Azure shows throttling/high RU → PRIMARY bottleneck is DATABASE (capacity or query optimization needed)
  * If LoadRunner shows slow transactions BUT infrastructure is normal (<70%) → PRIMARY bottleneck is APPLICATION CODE (inefficient logic or queries)
  * If LoadRunner shows low TPS with normal response times → PRIMARY bottleneck is LOAD GENERATION or NETWORK
- Clearly state which layer (Application/Infrastructure/Database/Network) is the bottleneck
- Make observations coherent and relevant
- **RECOMMENDATIONS**: Consolidate from all sources and prioritize by severity, scope, and impact"""

        human_prompt = f"""Based on the following performance analysis summaries, create a cohesive executive summary:

{combined_context}

ANALYSIS INSTRUCTIONS:
1. **Pattern Recognition**: Identify commonalities in failures/bottlenecks across different data sources
2. **Root Cause Analysis**: Correlate LoadRunner errors with Dynatrace resource metrics and Azure database metrics
3. **Trend Detection**: Look for gradual degradation, sudden spikes, or consistent issues across the test
4. **Business Impact**: Prioritize observations by severity and production readiness impact
5. **360-DEGREE BOTTLENECK SYNTHESIS**: Review ALL bottleneck identifications provided above from:
   - LoadRunner Analysis (application-level transaction performance)
   - Steady State vs Full Duration (temporal patterns)
   - Dynatrace Resource Utilization (infrastructure CPU/Memory)
    - Connections and Controller Resource Analysis (LG/controller CPU/memory/disk)
   - HTTP Response Errors (backend service failures)
   - Errors per Second (error patterns and clustering)
   Identify the PRIMARY root cause bottleneck that is driving the issues across all layers
6. **COMPREHENSIVE RECOMMENDATIONS**: Consolidate ALL recommendations from all sources and prioritize by:
   - Severity (Critical > High > Medium)
   - Scope (System-wide > Service-specific > Transaction-specific)
   - Impact (Production-blocking > Performance degradation > Optimization)

Provide a clear assessment covering SLA compliance, error patterns, root cause, PRIMARY BOTTLENECK (synthesized from all sources), system stability, resource utilization, and CONSOLIDATED ACTIONABLE RECOMMENDATIONS for production readiness."""

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=human_prompt)
        ]
        
        logger.info("Calling LLM for condensed executive summary generation...")
        response = llm.invoke(messages)
        condensed_summary = response.content if hasattr(response, 'content') else str(response)
        
        logger.info("Condensed executive summary generated successfully")
        return condensed_summary
        
    except Exception as e:
        logger.error(f"Error generating condensed LLM summary: {e}", exc_info=True)
        return _generate_template_condensed_summary(lr_summary, dt_summary, azure_summary, comparison_summary, http_summary, eps_summary, connection_summary)


def _generate_template_condensed_summary(lr_summary: str, dt_summary: str, azure_summary: str, comparison_summary: str = "", http_summary: str = "", eps_summary: str = "", connection_summary: str = "") -> str:
    """Generate template-based condensed summary when LLM is unavailable"""
    
    # Check for mandatory inclusions
    has_connection_metrics = bool(connection_summary and connection_summary.strip() and "not provided" not in connection_summary.lower())
    has_disk_spike = has_connection_metrics and any(term in connection_summary.lower() for term in ['disk spike', 'disk usage', '100%', '90%', 'critical'])
    
    # Check for TPS optimization (simplified detection for template - look for 50%+ over target indicators)
    has_tps_optimization = ("TPS" in lr_summary and 
                          ("150%" in lr_summary or "1.5x" in lr_summary or "50%+ buffer" in lr_summary or 
                           "buffer" in lr_summary or "optimization" in lr_summary.lower() or 
                           "significantly higher" in lr_summary.lower()))
    
    # Determine SLA status from LoadRunner summary
    sla_status = "Met"
    if lr_summary and ("not meet" in lr_summary.lower() or "failed" in lr_summary.lower() or "sla not met" in lr_summary.lower()):
        sla_status = "Not Met"
    if lr_summary and ("partially meet" in lr_summary.lower() or "partial sla" in lr_summary.lower()):
        sla_status = "Partially Met"
    
    # Build template with improved formatting
    parts = []
    parts.append("# Overall Performance Summary")
    parts.append("")
    parts.append(f"## SLA Status: {sla_status}")
    parts.append("")
    parts.append("## Overall Assessment:")
    parts.append("")
    
    if sla_status == "Met":
        parts.append("The system performed within expected parameters and is stable for production use.")
    else:
        parts.append("Performance issues detected. Review detailed analysis before production deployment.")
    
    parts.append("")
    parts.append("## Key Observations:")
    parts.append("")
    
    # Add mandatory inclusions first
    if has_tps_optimization:
        parts.append("• TPS OPTIMIZATION: Test achieved significantly higher throughput than target (50%+ buffer) - consider adjusting scenario configuration for optimal test design.")
        parts.append("")
    
    if has_disk_spike:
        parts.append("• CRITICAL: Disk spike on Load Generators/Controller must be treated as a Key Observations test-validity risk.")
        parts.append("")
    
    if lr_summary:
        parts.append("• LoadRunner analysis shows transaction performance metrics and SLA compliance status.")
        parts.append("")
    
    if comparison_summary:
        if "no significant differences" in comparison_summary.lower() or "accurately reflects" in comparison_summary.lower():
            parts.append("• Steady state analysis accurately reflects overall test performance across the full test duration.")
        else:
            parts.append("• Performance differences detected between steady state period and full test duration, indicating potential issues during ramp-up or ramp-down phases.")
        parts.append("")
    
    if eps_summary:
        if "total errors" in eps_summary.lower():
            parts.append("• Errors per Second analysis reveals error clustering patterns across specific parent transactions with time window correlation.")
        elif "no errors found" in eps_summary.lower():
            parts.append("• No errors detected in ErrorsPerSecond analysis - error handling is stable.")
        else:
            parts.append("• Errors per second analysis completed with detailed transaction and timing breakdown.")
        parts.append("")
    
    if http_summary:
        if "5xx" in http_summary or "server error" in http_summary.lower():
            error_count = "multiple" if "error" in http_summary.lower() else "several"
            parts.append(f"• HTTP response errors detected with {error_count} server (5xx) and client (4xx) errors impacting backend services.")
        else:
            parts.append("• HTTP response error analysis completed with status code distribution reviewed.")
        parts.append("")
    
    if dt_summary:
        if ">80" in dt_summary or "high" in dt_summary.lower() or "bottleneck" in dt_summary.lower():
            parts.append("• Resource utilization shows elevated CPU and/or memory usage on specific services indicating potential infrastructure bottlenecks.")
        else:
            parts.append("• Resource utilization monitored across all services with CPU and memory metrics within expected ranges.")
        parts.append("")
    else:
        parts.append("• Resource utilization metrics were not provided; no conclusions can be drawn about infrastructure bottlenecks.")
        parts.append("")

    # Add mandatory scope disclaimer for Load Generator metrics (moved to ensure it appears)
    if has_connection_metrics:
        parts.append("• These metrics are ONLY from Load Generators/Controller, not application servers. Any high resource usage on these machines can affect test validity, not server performance.")
        parts.append("")

    if connection_summary:
        if "critical" in connection_summary.lower() and "disk" in connection_summary.lower():
            parts.append("• Load Generator/Controller analysis shows critical disk spike risk (including potential 100% utilization), which can inflate response times due to client-side machine contention.")
        elif "warning" in connection_summary.lower() or "sustained" in connection_summary.lower():
            parts.append("• Load Generator/Controller analysis shows sustained CPU/memory pressure above warning thresholds, indicating client-side performance influence.")
        else:
            parts.append("• Load Generator/Controller connection-resource analysis completed; no major sustained threshold breaches were highlighted.")
        parts.append("")

    if azure_summary:
        if "throttle" in azure_summary.lower() or "RU" in azure_summary:
            parts.append("• Azure Cosmos DB metrics indicate potential database throttling or high request unit consumption affecting query performance.")
        else:
            parts.append("• Azure Cosmos DB performance metrics reviewed with database operations and throughput assessed.")
        parts.append("")
    else:
        parts.append("• Database and Azure performance metrics were not provided; no conclusions can be drawn about database performance.")
        parts.append("")
    
    parts.append("• System stability assessment complete with recommendations provided below.")
    parts.append("")
    
    parts.append("## Recommended Actions:")
    parts.append("")
    
    # Add TPS optimization recommendation first if applicable
    if has_tps_optimization:
        parts.append("• Adjust scenario configuration to optimize test design - current TPS settings may not reflect realistic load patterns.")
        parts.append("")
    
    if sla_status == "Not Met":
        parts.append("• Address critical performance bottlenecks identified in detailed analysis sections before production deployment.")
        parts.append("")
        parts.append("• Investigate and resolve SLA failures in specific transactions with immediate action required.")
        parts.append("")
        parts.append("• Review infrastructure resource utilization and scale services experiencing >80% CPU or memory usage.")
        parts.append("")
        if http_summary and "5xx" in http_summary:
            parts.append("• Resolve server errors (5xx) in backend services and implement error handling improvements.")
            parts.append("")
        if eps_summary and "errors" in eps_summary.lower():
            parts.append("• Analyze error clustering patterns and implement targeted fixes for high-frequency error types.")
            parts.append("")
        if connection_summary and ("disk" in connection_summary.lower() or "sustained" in connection_summary.lower()):
            parts.append("• Stabilize Load Generator/Controller hosts (CPU/memory sustained thresholds and disk spikes) to avoid client-side skew in performance conclusions.")
            parts.append("")
        parts.append("• Monitor performance metrics continuously and implement capacity planning for sustained production load.")
    else:
        parts.append("• Continue monitoring performance metrics for any degradation trends over time.")
        parts.append("")
        parts.append("• Maintain current system configuration and resource allocation aligned with test results.")
        parts.append("")
        parts.append("• Implement log aggregation and alerts for early detection of performance issues in production.")
        parts.append("")
        parts.append("• If TPS significantly exceeded targets (50%+ buffer), consider adjusting scenario throughput settings for optimal test design.")
        parts.append("")
        if connection_summary:
            parts.append("• Maintain monitoring for LG/controller threshold breaches (CPU >70%, Memory >80% sustained, and disk spikes >=95%).")
            parts.append("")
        parts.append("• Schedule regular performance testing to validate system stability under production-like conditions.")
    
    parts.append("")
    parts.append("---")
    parts.append("*For detailed metrics, charts, and data tables, please refer to the analysis sections below.*")
    
    return "\n".join(parts)



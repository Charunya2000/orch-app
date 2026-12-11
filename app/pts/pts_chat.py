# pts_chat.py

#from app.pts.pts_memory import get_session_state
from langchain_core.messages import SystemMessage, HumanMessage
from app.pts._llm import get_llm
import logging
import re

logger = logging.getLogger(__name__)

def handle_sla_adjustment_chat(user_message: str, sla_data: dict) -> tuple:
    """
    Handle SLA adjustment requests using LLM.
    LLM analyzes the request and returns updated SLA data.
    
    Args:
        user_message: User's adjustment request
        sla_data: Current SLA data with response_time_sla and tps dictionaries
        
    Returns:
        Tuple of (llm_response_text, updated_sla_data_dict)
    """
    from copy import deepcopy
    import json
    
    response_time_sla = sla_data.get("response_time_sla", {})
    success_rate_sla = sla_data.get("success_rate_sla", {})
    tps_dict = sla_data.get("tps", {})
    url_dict = sla_data.get("url", {})
    
    # Build context about current SLA values
    sla_context_parts = []
    sla_context_parts.append("Current SLA Configuration:")
    sla_context_parts.append("\nTransaction Name | Expected TPS | Response Time SLA (sec) | Transaction Success Rate SLA (%) | URL")
    sla_context_parts.append("-" * 100)
    
    all_txns = set(response_time_sla.keys()) | set(success_rate_sla.keys()) | set(tps_dict.keys()) | set(url_dict.keys())
    for txn in sorted(all_txns):
        tps = tps_dict.get(txn, "N/A")
        rt_sla = response_time_sla.get(txn, "N/A")
        success_rate = success_rate_sla.get(txn, "N/A")
        url = url_dict.get(txn, "N/A")
        sla_context_parts.append(f"{txn} | {tps} | {rt_sla} | {success_rate} | {url}")
    
    sla_context = "\n".join(sla_context_parts)
    
    prompt = f"""{sla_context}

User Request: {user_message}

Instructions:
1. Analyze the user's request and identify which transactions need adjustment
2. Use partial name matching to find transactions (e.g., "VVE_01" matches all transactions starting with "VVE_01")
3. Return ONLY the CHANGED values in this JSON structure:
{{
    "changes": {{
        "response_time_sla": {{"TransactionName": new_value, ...}},
        "success_rate_sla": {{"TransactionName": new_value, ...}},
        "tps": {{"TransactionName": new_value, ...}},
        "url": {{"TransactionName": "new_url", ...}}
    }},
    "message": "Brief confirmation of changes made"
}}

IMPORTANT: 
- Only include the fields that are being changed (e.g., if only changing TPS, only include "tps" in changes)
- Only include transactions that are being modified
- Do NOT return the entire dataset, only the changes"""
    
    system_message = """You are an SLA configuration assistant. You help users adjust SLA values for performance testing transactions.

Your task:
1. Parse the user's natural language request
2. Identify which transaction(s) they want to modify using partial name matching
3. Determine if they want to change TPS, Response Time SLA, Transaction Success Rate SLA, or URL
4. Extract the new value they want to set
5. Return ONLY the changes as valid JSON

Be intelligent about partial matches - if user says "VVE_01", match ALL transactions starting with "VVE_01".
If user says "all Clinical Directory", match transactions containing "Clinical".

CRITICAL: Return ONLY the CHANGED transactions and fields, not the entire dataset. This saves tokens and prevents truncation.

IMPORTANT: Return ONLY valid JSON, no additional text or explanation."""

    llm_instance = get_llm()
    if not llm_instance:
        return ("Unable to process SLA adjustment: LLM service unavailable.", sla_data)

    messages = [
        SystemMessage(content=system_message),
        HumanMessage(content=prompt)
    ]

    try:
        response = llm_instance.invoke(messages)
        llm_response = response.content.strip()
        
        # Try to parse JSON from LLM response
        # Sometimes LLM wraps in ```json, so clean it
        if llm_response.startswith("```"):
            # Remove code fence
            lines = llm_response.split("\n")
            llm_response = "\n".join(lines[1:-1]) if len(lines) > 2 else llm_response
            llm_response = llm_response.replace("```json", "").replace("```", "").strip()
        
        # Additional cleaning: remove trailing commas before closing braces/brackets
        llm_response = re.sub(r',\s*}', '}', llm_response)  # Remove trailing commas before }
        llm_response = re.sub(r',\s*]', ']', llm_response)  # Remove trailing commas before ]
        
        # Try to extract JSON if LLM added extra text
        # Look for the first { and last }
        start_idx = llm_response.find('{')
        end_idx = llm_response.rfind('}')
        if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
            llm_response = llm_response[start_idx:end_idx+1]
        
        updated_data = json.loads(llm_response)
        
        # Extract message and changes
        llm_message = updated_data.pop("message", "SLA values updated")
        changes = updated_data.get("changes", {})
        
        # Apply changes to current SLA data
        from copy import deepcopy
        updated_sla_data = deepcopy(sla_data)
        
        # Apply response_time_sla changes
        if "response_time_sla" in changes:
            if "response_time_sla" not in updated_sla_data:
                updated_sla_data["response_time_sla"] = {}
            updated_sla_data["response_time_sla"].update(changes["response_time_sla"])

        if "success_rate_sla" in changes:
            if "success_rate_sla" not in updated_sla_data:
                updated_sla_data["success_rate_sla"] = {}
            updated_sla_data["success_rate_sla"].update(changes["success_rate_sla"])
        
        # Apply TPS changes
        if "tps" in changes:
            if "tps" not in updated_sla_data:
                updated_sla_data["tps"] = {}
            updated_sla_data["tps"].update(changes["tps"])
        
        # Apply URL changes
        if "url" in changes:
            if "url" not in updated_sla_data:
                updated_sla_data["url"] = {}
            updated_sla_data["url"].update(changes["url"])
        
        # Check if any changes were made
        if updated_sla_data != sla_data:
            logger.info(f"SLA data updated via LLM: {llm_message}")
            return (llm_message, updated_sla_data)
        else:
            return ("No changes were made to SLA values.", sla_data)
            
    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse LLM JSON response: {e}")
        logger.error(f"LLM response length: {len(llm_response)} chars")
        logger.error(f"LLM response (first 500 chars): {llm_response[:500]}")
        logger.error(f"LLM response (last 500 chars): {llm_response[-500:]}")
        logger.error(f"Error at position: {e.pos}")
        return ("Failed to parse SLA adjustments. Please try rephrasing your request.", sla_data)
    except Exception as e:
        logger.error(f"Error in SLA adjustment chat: {e}")
        return ("Sorry, there was an error processing your SLA adjustment request.", sla_data)



def chat_with_context(session_id: str, user_message: str) -> str:
    """
    Retrieve context for a session and query the LLM with user_message.
    """
    session = 'test01' #get_session_state(session_id)
    if not session:
        return "No analysis/session context found. Please analyze a session first."

    # Prepare chat context
    context_parts = []
    if session.get("summary"):
        context_parts.append("Summary:\n" + session["summary"])
    if session.get("recommendation"):
        context_parts.append("Recommendation:\n" + session["recommendation"])
    if session.get("report"):
        context_parts.append("Full Report:\n" + session["report"])

    chat_context = "\n\n".join(context_parts)
    summary_prompt = (
        f"""Session Context for Performance Analysis:
{chat_context}

User Question: {user_message}
---
Answer as a helpful AI assistant with deep subject expertise."""
    )

    llm_instance = get_llm()
    if not llm_instance:
        return "Unable to answer: LLM/AI service unavailable."

    messages = [
        SystemMessage(content="You are an expert performance analysis assistant. Use the session analysis context below."),
        HumanMessage(content=summary_prompt)
    ]

    try:
        response = llm_instance.invoke(messages)
        return response.content
    except Exception as e:
        logger.error(f"Error querying LLM: {e}")
        return "Sorry, there was an error generating a response from AI."


def chat_with_analysis_context(user_message: str, context: dict) -> str:
    """
    Chat with LLM using analysis context from LangGraph state.
    Can also handle SLA adjustments when context contains sla_data.
    
    Args:
        user_message: User's question or SLA adjustment request
        context: Dict containing summary, recommendation, report, analysis_result, or sla_data
        
    Returns:
        LLM response
    """
    # Check if this is SLA adjustment mode
    if context.get("sla_adjustment_mode") and context.get("sla_data"):
        return handle_sla_adjustment_chat(user_message, context["sla_data"])
    
    # Prepare chat context from analysis results
    context_parts = []
    
    if context.get("summary"):
        context_parts.append(f"Summary:\n{context['summary']}")
    
    if context.get("recommendation"):
        recs = context["recommendation"]
        if isinstance(recs, list):
            context_parts.append(f"Recommendations:\n" + "\n".join(f"- {r}" for r in recs))
        else:
            context_parts.append(f"Recommendations:\n{recs}")
    
    if context.get("report"):
        context_parts.append(f"Full Report:\n{context['report']}")
    
    # Add detailed analysis results
    analysis_result = context.get("analysis_result", {})
    if analysis_result:
        analysis_details = []
        
        # LoadRunner detailed data
        if "loadrunner" in analysis_result:
            lr_data = analysis_result["loadrunner"]
            if isinstance(lr_data, dict) and "summary_table" in lr_data:
                lr_table = lr_data["summary_table"]
                analysis_details.append(f"\nLoadRunner Transaction Performance ({len(lr_table)} transactions):")
                
                # Detect available percentile columns dynamically
                import re
                percentile_cols = []
                if lr_table and len(lr_table) > 0:
                    sample_txn = lr_table[0]
                    for key in sample_txn.keys():
                        if 'percent' in str(key).lower() or 'percentile' in str(key).lower():
                            match = re.search(r'(\\d+)', str(key))
                            if match:
                                percentile_cols.append((key, int(match.group(1))))
                    percentile_cols.sort(key=lambda x: x[1])  # Sort by percentile value
                
                for txn in lr_table:
                    txn_name = txn.get("Transaction", "Unknown")
                    avg = txn.get("Average", 0)
                    
                    # Build percentile display dynamically
                    percentile_str = ""
                    for col_name, col_num in percentile_cols:
                        val = txn.get(col_name, 0)
                        percentile_str += f", P{col_num}={val}s"
                    
                    analysis_details.append(f"  • {txn_name}: Avg={avg}s{percentile_str}")
        
        # Dynatrace detailed data  
        if "dynatrace" in analysis_result:
            dt_data = analysis_result["dynatrace"]
            if isinstance(dt_data, dict):
                resource_report = dt_data.get("resource_utilization_report", {})
                table_data = resource_report.get("table_data", [])
                if table_data:
                    analysis_details.append(f"\nDynatrace Resource Utilization ({len(table_data)} services):")
                    for service in table_data:
                        svc_name = service.get("Service Name", "Unknown")
                        instances = service.get("Instance Count", 0)
                        cpu_avg = service.get("CPU Avg (%)", 0)
                        cpu_max = service.get("CPU Max (%)", 0)
                        mem_avg = service.get("Memory Avg (%)", 0)
                        mem_max = service.get("Memory Max (%)", 0)
                        analysis_details.append(
                            f"  • {svc_name} ({instances} instances): "
                            f"CPU avg={cpu_avg:.1f}% max={cpu_max:.1f}%, "
                            f"Memory avg={mem_avg:.1f}% max={mem_max:.1f}%"
                        )
                    
                    # Add summary stats
                    stats = resource_report.get("summary_stats", {})
                    if stats:
                        analysis_details.append(f"\nOverall Statistics:")
                        analysis_details.append(f"  • Total Services: {stats.get('total_services', 0)}")
                        analysis_details.append(f"  • Avg CPU Utilization: {stats.get('avg_cpu_utilization_percent', 0):.1f}%")
                        analysis_details.append(f"  • Max CPU Utilization: {stats.get('max_cpu_utilization_percent', 0):.1f}%")
                        analysis_details.append(f"  • Avg Memory Utilization: {stats.get('avg_memory_utilization_percent', 0):.1f}%")
                        analysis_details.append(f"  • Max Memory Utilization: {stats.get('max_memory_utilization_percent', 0):.1f}%")
        
        # HTTP Response Error detailed data (NEW)
        if "http_responses" in analysis_result:
            http_data = analysis_result["http_responses"]
            if isinstance(http_data, dict):
                error_count = http_data.get("error_count", 0)
                aggregated_errors = http_data.get("aggregated_errors", [])
                
                if error_count > 0 and aggregated_errors:
                    # Count severity breakdown
                    critical_5xx = [e for e in aggregated_errors if e.get("Error_Type", "").startswith("5")]
                    client_4xx = [e for e in aggregated_errors if e.get("Error_Type", "").startswith("4")]
                    
                    analysis_details.append(f"\nHTTP Response Errors ({error_count} total errors):")
                    analysis_details.append(f"  • Server Errors (5xx): {len(critical_5xx)} error types detected")
                    analysis_details.append(f"  • Client Errors (4xx): {len(client_4xx)} error types detected")
                    
                    # Add top errors
                    analysis_details.append(f"\n  Top HTTP Errors:")
                    for error in aggregated_errors[:10]:  # Show top 10 errors
                        script_name = error.get("Script_Name", "Unknown")
                        error_type = error.get("Error_Type", "Unknown")
                        error_count_val = error.get("Error_Count", 0)
                        hosts = error.get("Host_Names", "")
                        avg_time = error.get("Avg_Elapsed_Time", 0)
                        
                        # Truncate long host lists for readability
                        if len(hosts) > 60:
                            hosts = hosts[:57] + "..."
                        
                        analysis_details.append(
                            f"    - {script_name}: {error_type} ({error_count_val} times) on {hosts}, "
                            f"Avg elapsed: {avg_time:.2f}s"
                        )
                    
                    # Add LLM summary if available
                    if http_data.get("summary"):
                        analysis_details.append(f"\n  HTTP Error Analysis Summary:")
                        # Extract first 2 lines of summary for context
                        summary_lines = http_data["summary"].split("\n")[:3]
                        for line in summary_lines:
                            if line.strip():
                                analysis_details.append(f"    {line.strip()}")
        
        if analysis_details:
            context_parts.append("Detailed Analysis Results:" + "\n".join(analysis_details))
    
    # Determine if we have analysis data or not
    has_analysis = len(context_parts) > 0
    
    if has_analysis:
        chat_context = "\n\n".join(context_parts)
        prompt = f"""Performance Analysis Session Context:
{chat_context}

User Question: {user_message}
---
Provide a helpful, detailed answer based on the analysis data above."""
        
        system_message = """You are an expert performance testing and analysis assistant. 
You have access to detailed LoadRunner transaction metrics (response times, percentiles), Dynatrace resource utilization data (CPU, memory usage per service and instance), and HTTP response error analysis.

When answering questions:
- Reference specific transaction names, response times, and percentiles from LoadRunner data
- Reference specific service names, CPU/memory percentages, and instance counts from Dynatrace data
- Reference specific HTTP error types (4xx, 5xx), affected scripts, and error counts when discussing HTTP errors
- Compare metrics across different transactions or services when relevant
- Identify performance bottlenecks or concerning metrics
- Correlate HTTP errors with transaction failures or resource constraints when applicable
- Provide actionable insights based on the actual data shown

When discussing HTTP errors:
- 5xx errors indicate server-side failures (critical priority)
- 4xx errors indicate client-side issues (validation, authentication, permissions)
- Correlate HTTP errors with LoadRunner transaction failures
- Consider infrastructure issues from Dynatrace when explaining 5xx errors

IMPORTANT: Format your response using markdown for readability:
- Use **bold** for key terms and metrics
- Use numbered lists (1., 2., 3.) for sequential points
- Use bullet points (-) for sub-items
- Use section headers (##, ###) for major topics
- Break long text into paragraphs with blank lines
- Keep the response well-structured and easy to scan

Use the exact data provided in the context to give precise, data-driven answers."""
    else:
        # No analysis data - use general chat
        prompt = user_message
        system_message = """You are a helpful performance testing and analysis assistant. 
While no performance analysis data is currently available for this session, you can still help answer general questions about:
- Performance testing concepts and best practices
- LoadRunner and Dynatrace tools
- How to interpret performance metrics
- Performance testing methodology
- Troubleshooting performance issues

IMPORTANT: Format your response using markdown for readability:
- Use **bold** for key terms
- Use numbered lists (1., 2., 3.) for sequential points
- Use bullet points (-) for sub-items
- Use section headers (##, ###) for major topics
- Break long text into paragraphs with blank lines

Provide helpful, informative responses based on your knowledge."""
    
    llm_instance = get_llm()
    if not llm_instance:
        return "Unable to answer: LLM/AI service unavailable."
    
    messages = [
        SystemMessage(content=system_message),
        HumanMessage(content=prompt)
    ]
    
    try:
        response = llm_instance.invoke(messages)
        return response.content
    except Exception as e:
        logger.error(f"Error querying LLM: {e}")
        return "Sorry, there was an error generating a response from AI."

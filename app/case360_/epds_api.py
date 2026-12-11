import os
import sys
import json
from mcp import ClientSession, StdioServerParameters
from mcp.server.fastmcp import FastMCP
from mcp.client.stdio import stdio_client

from typing import Any, List, Optional

# Ensure project root is on sys.path so both app.* and direct imports work
# whether this file is run as a subprocess or imported as a module.
base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if base_dir not in sys.path:
    sys.path.insert(0, base_dir)

from app.case360_._mcp_tools import load_mcp_tools
from app.case360_._formathelpers import _rows_to_html_table

sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr
)

mcp = FastMCP("epds")

# Update server parameters with environment variables
def create_server_params(script_path):
   env = os.environ.copy()
   existing = env.get("PYTHONPATH", "")
   env["PYTHONPATH"] = f"{base_dir}{os.pathsep}{existing}" if existing else base_dir
   python_cmd = env.get("PYTHON_EXECUTABLE") or sys.executable or "python3"
   return StdioServerParameters(command=python_cmd, args=[script_path], env=env)

server_path = os.path.join(base_dir,"app/case360_/workflow_server.py")
if not os.path.exists(server_path):
    logging.error(
        "[EPDS] Startup failed: workflow server script not found at path: %s",
        server_path
    )
    raise FileNotFoundError(f"workflow_server.py not found: {server_path}")

server_params = create_server_params(server_path)


def _to_csv(value: Optional[List[str] | str]) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    cleaned = [str(v).strip() for v in value if str(v).strip()]
    return ",".join(cleaned)


def _normalize_to_rows(result, log_prefix: str) -> list:
    """Normalize an MCP tool result to a list of dicts. Returns empty list on failure."""
    if not result:
        logging.info(f"[{log_prefix}] returned empty result")
        return []
    if isinstance(result, list):
        return result
    if isinstance(result, dict):
        return [result]
    if isinstance(result, str):
        try:
            parsed = json.loads(result)
            return parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            logging.error(f"[{log_prefix}] Failed to parse response as JSON")
            return []
    logging.warning(f"[{log_prefix}] Unexpected result type: {type(result)}")
    return []


async def _invoke_workflow_tool(tool_name: str, payload: dict[str, Any]) -> Any:
    """Open a workflow MCP session, resolve tool by name, and invoke it."""
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await load_mcp_tools(session)
            tool_map = {t.name: t for t in tools}
            epds_tool = tool_map.get(tool_name)
            if epds_tool is None:
                available = ", ".join(sorted(tool_map.keys()))
                raise RuntimeError(
                    f"{tool_name} tool not found. Available tools: {available}"
                )
            return await epds_tool.ainvoke(payload)


@mcp.tool()
async def epds_base_sql_tool(
    background_id: str = "",
    exchange_subscriber_id: str = "",
    policy_id: str = "",
    exchange: str = "",
    coverage_year: Optional[List[str]] = None,
    start_file_receive_date: str = "",
    end_file_receive_date: str = "",
    file_types: Optional[List[str]] = None,
) -> str:
    try:
        coverage_year_csv = _to_csv(coverage_year)   # "2024" or "2024,2025"
        file_types_csv = _to_csv(file_types)         # "834" or "834,IC834"

        logging.info(f"[EPDS_BASE_SQL] background_id={background_id} invoking epds file data")
        result = await _invoke_workflow_tool(
            "epds_base_data",
            {
                "background_id": background_id,
                "exchange_subscriber_id": exchange_subscriber_id,
                "policy_id": policy_id,
                "exchange": exchange,
                "coverage_year": coverage_year_csv,
                "start_file_receive_date": start_file_receive_date,
                "end_file_receive_date": end_file_receive_date,
                "file_types": file_types_csv,
            },
        )

        rows = _normalize_to_rows(result, "EPDS_BASE_SQL")
    except Exception as e:
        logging.error(f"[EPDS_BASE_SQL] Error: {e}", exc_info=True)
        return _rows_to_html_table([], f"EPDS Files for Subscriber {exchange_subscriber_id} or Policy ID {policy_id} with coverage year(s) {coverage_year_csv} and file types {file_types_csv} for start date {start_file_receive_date} and end date {end_file_receive_date}")

    logging.info(f"[EPDS_BASE_SQL] background_id={background_id} epds file data returned {len(rows)} rows")
    return _rows_to_html_table(rows, f"EPDS Files for Subscriber {exchange_subscriber_id} or Policy ID {policy_id} with coverage year(s) {coverage_year_csv} and file types {file_types_csv} for start date {start_file_receive_date} and end date {end_file_receive_date}")


@mcp.tool()
async def epds_demographics_sql_tool(
    background_id: str = "",
    exchange_subscriber_id: str = "",
    policy_id: str = "",
    exchange: str = "",
    coverage_year: Optional[List[str]] = None,
    start_file_receive_date: str = "",
    end_file_receive_date: str = "",
    file_types: Optional[List[str]] = None,
) -> str:
    try:
        coverage_year_csv = _to_csv(coverage_year)   # "2024" or "2024,2025"
        file_types_csv = _to_csv(file_types)         # "834" or "834,IC834"

        logging.info(f"[EPDS_DEMOGRAPHICS] background_id={background_id} invoking epds demographics data")
        result = await _invoke_workflow_tool(
            "epds_demographics_data",
            {
                "background_id": background_id,
                "exchange_subscriber_id": exchange_subscriber_id,
                "policy_id": policy_id,
                "exchange": exchange,
                "coverage_year": coverage_year_csv,
                "start_file_receive_date": start_file_receive_date,
                "end_file_receive_date": end_file_receive_date,
                "file_types": file_types_csv,
            },
        )

        rows = _normalize_to_rows(result, "EPDS_DEMOGRAPHICS")
    except Exception as e:
        logging.error(f"[EPDS_DEMOGRAPHICS] Error: {e}", exc_info=True)
        return _rows_to_html_table([], f"EPDS Demographics for Subscriber {exchange_subscriber_id} or Policy ID {policy_id} with coverage year(s) {coverage_year_csv} and file types {file_types_csv} for start date {start_file_receive_date} and end date {end_file_receive_date}")

    logging.info(f"[EPDS_DEMOGRAPHICS] background_id={background_id} epds demographics data returned {len(rows)} rows")
    return _rows_to_html_table(rows, f"EPDS Demographics for Subscriber {exchange_subscriber_id} or Policy ID {policy_id} with coverage year(s) {coverage_year_csv} and file types {file_types_csv} for start date {start_file_receive_date} and end date {end_file_receive_date}")


@mcp.tool()
async def epds_financials_sql_tool(
    background_id: str = "",
    exchange_subscriber_id: str = "",
    policy_id: str = "",
    exchange: str = "",
    coverage_year: Optional[List[str]] = None,
    start_file_receive_date: str = "",
    end_file_receive_date: str = "",
    file_types: Optional[List[str]] = None,
) -> str:
    try:
        coverage_year_csv = _to_csv(coverage_year)   # "2024" or "2024,2025"
        file_types_csv = _to_csv(file_types)         # "834" or "834,IC834"

        logging.info(f"[EPDS_FINANCE] background_id={background_id} invoking epds financial data")
        result = await _invoke_workflow_tool(
            "epds_financial_data",
            {
                "background_id": background_id,
                "exchange_subscriber_id": exchange_subscriber_id,
                "policy_id": policy_id,
                "exchange": exchange,
                "coverage_year": coverage_year_csv,
                "start_file_receive_date": start_file_receive_date,
                "end_file_receive_date": end_file_receive_date,
                "file_types": file_types_csv,
            },
        )

        rows = _normalize_to_rows(result, "EPDS_FINANCE")
    except Exception as e:
        logging.error(f"[EPDS_FINANCE] Error: {e}", exc_info=True)
        return _rows_to_html_table([], f"EPDS Financials for Subscriber {exchange_subscriber_id} or Policy ID {policy_id} with coverage year(s) {coverage_year_csv} and file types {file_types_csv} for start date {start_file_receive_date} and end date {end_file_receive_date}")

    logging.info(f"[EPDS_FINANCE] background_id={background_id} epds financial data returned {len(rows)} rows")
    return _rows_to_html_table(rows, f"EPDS Financials for Subscriber {exchange_subscriber_id} or Policy ID {policy_id} with coverage year(s) {coverage_year_csv} and file types {file_types_csv} for start date {start_file_receive_date} and end date {end_file_receive_date}")

@mcp.tool()
async def epds_find_mrn_sql_tool(
    background_id: str = "",
    exchange_subscriber_id: str = "",
    policy_id: str = "",    
) -> str:
    try:
        result = await _invoke_workflow_tool(
            "epds_find_mrn_data",
            {
                "background_id": background_id,
                "exchange_subscriber_id": exchange_subscriber_id,
                "policy_id": policy_id,
            },
        )

        rows = _normalize_to_rows(result, "EPDS_FIND_MRN")
    except Exception as e:
        logging.error(f"[EPDS_FIND_MRN] Error: {e}", exc_info=True)
        return json.dumps([])

    logging.info(f"[EPDS_FIND_MRN] background_id={background_id} epds find mrn data returned {len(rows)} rows")
    return json.dumps(rows)

if __name__ == "__main__":
    logging.info("Starting MCP Server for EPDS...")
    mcp.run(transport="stdio")


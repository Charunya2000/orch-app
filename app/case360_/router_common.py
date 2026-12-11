from typing import Optional
from app.config import Config
import logging
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.case360_._mcp_tools import load_mcp_tools
from app.case360_.chatlogger import log_background_job_status

_global_config = Config()

def infer_data_env_from_payload(query_data: dict) -> Optional[str]:
    """Allow DATA_ENV=perf only in dev runtime; otherwise use default routing."""
    current_env = (getattr(_global_config, "ENV", "") or "").strip().lower()
    if current_env != "dev":
        return None

    raw_value = query_data.get("DATA_ENV")
    if not isinstance(raw_value, str):
        return None

    return "perf" if raw_value.strip().lower() == "perf" else None


def _fast_path_intent(query: str) -> Optional[str]:
    """Return a likely EPDS intent label for obvious queries, else None."""
    if not query:
        return None

    q = query.lower()

    compare_keywords = (
        "compare", "comparison", " versus ", " vs ", "tapmem", "tap mem",
    )
    if any(k in q for k in compare_keywords):
        return "compare"

    finance_keywords = (
        "finance", "financial", "premium", "aptc", "subsidy",
        "gross premium", "net premium",
    )
    if any(k in q for k in finance_keywords):
        return "finance"

    demographic_keywords = (
        "demographic", "demographics", "member details", "person details",
        "dob", "date of birth", "address", "phone", "email", "gender",
    )
    if any(k in q for k in demographic_keywords):
        return "demographics"

    file_keywords = (
        "epds file", "file status", "file details", "file type", "file receive",
        "retrieve file", "file lookup",
    )
    if any(k in q for k in file_keywords):
        return "epds_file"

    return None


def emit_background_status(
    *,
    background_id: str,
    smart_note_id: str,
    user_id: str,
    assistant_name: str,
    team_name: str,
    parent_id: str,
    message: str,
    status: str = "PROCESSING",
    app_name: str = "SmartNotes",
) -> bool:
    try:
        emitted = log_background_job_status(
            background_id=background_id,
            smart_note_id=smart_note_id,
            user_id=user_id,
            created_by=user_id,
            status=status,
            message=message,
            assistant_name=assistant_name,
            team_name=team_name,
            parent_id=parent_id,
            app=app_name,
        )
        if emitted:
            logging.info("[ROUTER][BACKGROUND_STATUS][EMIT_SUCCESS] background_id=%s status=%s", background_id, status)
        else:
            logging.warning("[ROUTER][BACKGROUND_STATUS][EMIT_FAILED] background_id=%s status=%s", background_id, status)
        return bool(emitted)
    except Exception:
        logging.warning("[ROUTER] Failed to emit background status update", exc_info=True)
        return False


async def _invoke_mcp_tool(
    server_params: StdioServerParameters,
    tool_name: str,
    payload: dict,
):
    """Initialize an MCP session, resolve the tool by name, and invoke it with payload."""
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await load_mcp_tools(session)
            tool = next((t for t in tools if t.name == tool_name), None)
            if not tool:
                raise RuntimeError(f"{tool_name} not found")
            return await tool.ainvoke(payload)

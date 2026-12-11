"""
FastAPI client for the qTest v2 MCP server.

Exposes two layers:
  1. Direct REST endpoints — deterministic, call one utility each, no LLM.
     Use these from the UI for structured interactions.

  2. POST /query — natural-language LLM-powered search.
     The LLM reads the user's question, picks the right MCP tools,
     calls them, then synthesises a structured JSON answer.

Endpoints
---------
POST  /query                     LLM-powered natural-language search
GET   /tools                     List all available MCP tools
GET   /status                    MCP connection status
POST  /connect                   Manually connect to MCP server
POST  /disconnect                Disconnect

Direct (no LLM)
GET   /direct/projects           All projects
GET   /direct/project/{id}       Modules + counts for project
GET   /direct/modules/{id}       Module names for project
GET   /direct/browse             Test cases in a module
GET   /direct/search             Name/description search (scoped or broad)
GET   /direct/search-module      Test cases by module name
GET   /direct/find/{identifier}  Lookup by pid or qtestId
GET   /direct/stats/{id}         Project statistics
GET   /direct/list               Paginated listing
"""

import json
import logging
import os
from contextlib import AsyncExitStack
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_openai import AzureChatOpenAI
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import BaseModel

from app.config import Config

logger = logging.getLogger(__name__)

MAX_LLM_ITERATIONS = 4

qtest_mcp_router = APIRouter()
global_config = Config()

llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    temperature=0.1,
    max_tokens=4000,
)

# ── MCP client state ──────────────────────────────────────────────────────

class _MCPState:
    def __init__(self):
        self.connected: bool = False
        self.session: Optional[ClientSession] = None
        self.exit_stack: AsyncExitStack = AsyncExitStack()
        self.server_path: Optional[str] = None
        self.available_tools: List[str] = []

    def reset(self):
        self.connected = False
        self.session = None
        self.exit_stack = AsyncExitStack()
        self.server_path = None
        self.available_tools = []


_state = _MCPState()


# ── Pydantic models ───────────────────────────────────────────────────────

class QTestQueryRequest(BaseModel):
    query: str
    project_ids: Optional[List[str]] = None   # None = all projects user can access
    context: Optional[str] = None             # extra context from the UI


class QTestQueryResponse(BaseModel):
    answer: str
    tool_calls: Optional[List[Dict[str, Any]]] = None
    raw_results: Optional[Any] = None
    error: Optional[str] = None


class ConnectionStatus(BaseModel):
    connected: bool
    server_path: Optional[str] = None
    available_tools: Optional[List[str]] = None
    error: Optional[str] = None


# ── connection helpers ────────────────────────────────────────────────────

async def _connect(server_path: str) -> ConnectionStatus:
    if _state.session:
        await _state.exit_stack.aclose()
        _state.exit_stack = AsyncExitStack()
        _state.session = None
        _state.connected = False

    try:
        if not os.path.exists(server_path):
            return ConnectionStatus(connected=False, error=f"Server not found: {server_path}")

        params = StdioServerParameters(command="python", args=[server_path], env=None)
        transport = await _state.exit_stack.enter_async_context(stdio_client(params))
        stdio, write = transport
        session = await _state.exit_stack.enter_async_context(ClientSession(stdio, write))
        await session.initialize()

        tools_resp = await session.list_tools()
        _state.session = session
        _state.connected = True
        _state.server_path = server_path
        _state.available_tools = [t.name for t in tools_resp.tools]

        logger.info(f"qTest MCP connected. Tools: {_state.available_tools}")
        return ConnectionStatus(
            connected=True,
            server_path=server_path,
            available_tools=_state.available_tools,
        )
    except Exception as e:
        logger.error(f"MCP connect failed: {e}")
        return ConnectionStatus(connected=False, error=str(e))


async def _ensure_connected() -> ClientSession:
    if not _state.connected or not _state.session:
        server_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_server.py")
        result = await _connect(server_path)
        if not result.connected:
            raise HTTPException(status_code=503, detail=f"MCP server unavailable: {result.error}")
    return _state.session


# ── LLM query processing ─────────────────────────────────────────────────

_SYSTEM_PROMPT = """You are an expert qTest data analyst helping software testers find and explore test cases.
You have access to a qTest MongoDB database via MCP tools.

TOOL SELECTION RULES
--------------------
- list_projects            → user doesn't know project IDs, or asks "what projects do I have"
- get_project_hierarchy    → user wants to see modules / structure of a project
- get_module_names         → user wants autocomplete or list of module names
- browse_module            → user picks a specific module to see its test cases
- search_in_project_tool   → keyword search scoped to one project
- search_across_projects_tool → keyword search across MULTIPLE or ALL projects (pass project_ids="" for all)
- search_by_module_name_tool  → user mentions a module name like "Clinician" or "Webservices"
- find_by_id               → user gives a pid like "TC-378" or numeric ID like "793197"
- get_testcase_detail      → user wants FULL detail (preconditions + ALL test steps) for ONE test case
- get_project_stats_tool   → user wants coverage summary / stats per module
- list_testcases_tool      → browse/sample without a search term

CRITICAL OUTPUT RULES
---------------------
1. When returning test cases (any quantity), ALWAYS include these fields for each:
   - pid (e.g. TC-378)
   - name
   - moduleName
   - projectName
   - description (truncated to 200 chars if long)

2. When a SINGLE specific test case is requested (by ID or name), you MUST call
   get_testcase_detail to fetch ALL test steps and return them in full.
   Format steps as a numbered list: Step N: [description] → Expected: [expected]

3. When returning MULTIPLE test cases from a search, return them as a structured list.
   Do NOT call get_testcase_detail for each result in a bulk search — that is too slow.

4. Format your final answer in clean readable text using markdown.
   Use tables or bullet lists for multiple results.
   Never return raw JSON in your answer.

STRATEGY
--------
1. Unknown project → list_projects first, then search
2. Broad search → search_across_projects_tool with project_ids=""
3. Module keyword → search_by_module_name_tool
4. Specific ID → find_by_id, then get_testcase_detail for full steps
5. Always be helpful and complete — testers rely on you to surface all relevant information."""


async def _call_tool(session: ClientSession, tool_name: str, tool_args: dict) -> str:
    """Call an MCP tool and return result as a string."""
    result = await session.call_tool(tool_name, tool_args)
    return (
        "".join(str(i) for i in result.content)
        if isinstance(result.content, list)
        else str(result.content)
    )


async def _process_query(
    query: str,
    project_ids: Optional[List[str]],
    context: Optional[str],
    session: ClientSession,
) -> QTestQueryResponse:
    tools_resp = await session.list_tools()
    tools_schema = [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.inputSchema,
            },
        }
        for t in tools_resp.tools
    ]

    # Build initial user message
    scope_hint = ""
    if project_ids:
        scope_hint = f"\nUser's accessible projects: {', '.join(project_ids)}"
    if context:
        scope_hint += f"\nContext: {context}"

    # Use LangChain message objects — required for correct tool-call threading
    messages = [
        SystemMessage(content=_SYSTEM_PROMPT),
        HumanMessage(content=f"{query}{scope_hint}"),
    ]

    tool_records: List[Dict[str, Any]] = []
    all_raw: List[Any] = []
    final_answer = ""

    for iteration in range(MAX_LLM_ITERATIONS):
        llm_resp = llm.invoke(messages, tools=tools_schema)
        tool_calls = getattr(llm_resp, "tool_calls", None)

        if not tool_calls:
            # No tool calls → direct answer
            final_answer = getattr(llm_resp, "content", "") or ""
            break

        # Append assistant message (with tool_calls) to conversation
        messages.append(llm_resp)

        # Execute every requested tool and append ToolMessage for each
        for tc in tool_calls:
            tool_name = tc.get("name") or tc.get("function", {}).get("name", "")
            tool_args = tc.get("args") or tc.get("function", {}).get("arguments", {})
            tool_call_id = tc.get("id", f"call_{tool_name}_{iteration}")

            if isinstance(tool_args, str):
                try:
                    tool_args = json.loads(tool_args)
                except Exception:
                    tool_args = {}

            logger.info(f"[qtest-mcp] iter={iteration} {tool_name}({tool_args})")
            content_str = await _call_tool(session, tool_name, tool_args)

            try:
                parsed = json.loads(content_str)
                all_raw.append({"tool": tool_name, "result": parsed})
            except Exception:
                all_raw.append({"tool": tool_name, "result": content_str})

            tool_records.append({
                "tool": tool_name,
                "args": tool_args,
                "preview": content_str[:400],
            })

            # ToolMessage (role="tool") — correct format for Azure OpenAI
            messages.append(ToolMessage(content=content_str, tool_call_id=tool_call_id))

        # On the final iteration force a text-only answer
        if iteration == MAX_LLM_ITERATIONS - 1:
            messages.append(HumanMessage(
                content=(
                    "Provide your final structured answer now. "
                    "Do NOT call any more tools. "
                    "Include all test case details (pid, name, module, project, description, "
                    "and full test steps if a specific test case was requested)."
                )
            ))
            final_resp = llm.invoke(messages)
            final_answer = getattr(final_resp, "content", "") or ""
        # Otherwise check if LLM gave a text answer without more tool calls
        elif getattr(llm_resp, "content", ""):
            final_answer = llm_resp.content
            # Continue loop only if answer is empty (LLM used tools without text)

    return QTestQueryResponse(
        answer=final_answer or "No results found.",
        tool_calls=tool_records or None,
        raw_results=all_raw or None,
    )


# ── MCP management endpoints ──────────────────────────────────────────────

@qtest_mcp_router.get("/status", response_model=ConnectionStatus)
async def mcp_status():
    """MCP server connection status and available tools."""
    return ConnectionStatus(
        connected=_state.connected,
        server_path=_state.server_path,
        available_tools=_state.available_tools,
    )


@qtest_mcp_router.post("/connect", response_model=ConnectionStatus)
async def mcp_connect():
    """Manually connect to the qTest MCP server."""
    server_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_server.py")
    return await _connect(server_path)


@qtest_mcp_router.post("/disconnect")
async def mcp_disconnect():
    """Disconnect from the MCP server."""
    try:
        if _state.session:
            await _state.exit_stack.aclose()
            _state.reset()
        return {"success": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@qtest_mcp_router.get("/tools")
async def list_mcp_tools():
    """List all available MCP tools with their descriptions."""
    session = await _ensure_connected()
    resp = await session.list_tools()
    return {
        "total": len(resp.tools),
        "tools": [
            {"name": t.name, "description": t.description, "schema": t.inputSchema}
            for t in resp.tools
        ],
    }


# ── LLM-powered query endpoint ────────────────────────────────────────────

@qtest_mcp_router.post("/query", response_model=QTestQueryResponse)
async def intelligent_query(request: QTestQueryRequest):
    """
    Natural-language search powered by LLM + MCP tools.

    The LLM reads the query, decides which tools to call, fetches data
    from MongoDB, and returns a synthesised human-readable answer.

    Examples:
      {"query": "Find all Clinician-related test cases"}
      {"query": "Show me test cases in the Webservices module of project 484", "project_ids": ["484"]}
      {"query": "List all projects I can access"}
      {"query": "Give me the full steps for TC-378", "project_ids": ["484"]}
      {"query": "How many test cases does project 484 have per module?"}
    """
    try:
        session = await _ensure_connected()
        return await _process_query(
            request.query,
            request.project_ids,
            request.context,
            session,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"query error: {e}")
        return QTestQueryResponse(answer="", error=str(e))


# ── Direct (no-LLM) endpoints ─────────────────────────────────────────────

@qtest_mcp_router.get("/direct/projects")
async def direct_projects():
    """All qTest projects."""
    session = await _ensure_connected()
    result = await session.call_tool("list_projects", {})
    return json.loads("".join(str(i) for i in result.content) if isinstance(result.content, list) else str(result.content))


@qtest_mcp_router.get("/direct/project/{project_id}")
async def direct_project_hierarchy(project_id: str):
    """Module hierarchy + test-case counts for a project."""
    session = await _ensure_connected()
    result = await session.call_tool("get_project_hierarchy", {"project_id": project_id})
    return json.loads("".join(str(i) for i in result.content) if isinstance(result.content, list) else str(result.content))


@qtest_mcp_router.get("/direct/modules/{project_id}")
async def direct_module_names(project_id: str):
    """Distinct module names for a project."""
    session = await _ensure_connected()
    result = await session.call_tool("get_module_names", {"project_id": project_id})
    return json.loads("".join(str(i) for i in result.content) if isinstance(result.content, list) else str(result.content))


@qtest_mcp_router.get("/direct/browse")
async def direct_browse_module(
    module_id: str = Query(...),
    project_id: str = Query(...),
    limit: int = Query(20, ge=1, le=200),
):
    """Test cases inside a specific module."""
    session = await _ensure_connected()
    result = await session.call_tool("browse_module", {"module_id": module_id, "project_id": project_id, "limit": limit})
    return json.loads("".join(str(i) for i in result.content) if isinstance(result.content, list) else str(result.content))


@qtest_mcp_router.get("/direct/search")
async def direct_search(
    q: str = Query(..., description="Search term"),
    project_ids: Optional[str] = Query(None, description="Comma-separated project IDs; omit for all projects"),
    limit: int = Query(20, ge=1, le=100),
):
    """
    Search test cases by name/description.
    Provide project_ids to scope, or omit to search ALL projects.
    """
    session = await _ensure_connected()
    if project_ids:
        result = await session.call_tool("search_in_project_tool", {
            "query": q,
            "project_id": project_ids.split(",")[0].strip(),
            "limit": limit,
        }) if "," not in project_ids else await session.call_tool("search_across_projects_tool", {
            "query": q, "project_ids": project_ids, "limit": limit,
        })
    else:
        result = await session.call_tool("search_across_projects_tool", {"query": q, "project_ids": "", "limit": limit})
    return json.loads("".join(str(i) for i in result.content) if isinstance(result.content, list) else str(result.content))


@qtest_mcp_router.get("/direct/search-module")
async def direct_search_by_module(
    module_name: str = Query(..., description="Partial module name"),
    project_id: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
):
    """Find test cases by module name (partial match)."""
    session = await _ensure_connected()
    result = await session.call_tool("search_by_module_name_tool", {
        "module_name": module_name,
        "project_id": project_id or "",
        "limit": limit,
    })
    return json.loads("".join(str(i) for i in result.content) if isinstance(result.content, list) else str(result.content))


@qtest_mcp_router.get("/direct/find/{identifier}")
async def direct_find(
    identifier: str,
    project_id: Optional[str] = Query(None),
):
    """Find test case by pid (TC-378) or numeric qtestId."""
    session = await _ensure_connected()
    result = await session.call_tool("find_by_id", {
        "identifier": identifier,
        "project_id": project_id or "",
    })
    return json.loads("".join(str(i) for i in result.content) if isinstance(result.content, list) else str(result.content))


@qtest_mcp_router.get("/direct/detail/{identifier}")
async def direct_detail(
    identifier: str,
    project_id: str = Query(..., description="qTest project ID"),
):
    """Full test case detail with all test steps."""
    session = await _ensure_connected()
    result = await session.call_tool("get_testcase_detail", {
        "identifier": identifier,
        "project_id": project_id,
    })
    return json.loads("".join(str(i) for i in result.content) if isinstance(result.content, list) else str(result.content))


@qtest_mcp_router.get("/direct/stats/{project_id}")
async def direct_stats(project_id: str):
    """Aggregated test coverage statistics for a project."""
    session = await _ensure_connected()
    result = await session.call_tool("get_project_stats_tool", {"project_id": project_id})
    return json.loads("".join(str(i) for i in result.content) if isinstance(result.content, list) else str(result.content))


@qtest_mcp_router.get("/direct/list")
async def direct_list(
    project_id: str = Query(...),
    module_id: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
):
    """Paginated listing of test cases (no text filter)."""
    session = await _ensure_connected()
    result = await session.call_tool("list_testcases_tool", {
        "project_id": project_id,
        "module_id": module_id or "",
        "limit": limit,
    })
    return json.loads("".join(str(i) for i in result.content) if isinstance(result.content, list) else str(result.content))

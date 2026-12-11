"""
FastAPI Client for CI/CD Assistant MCP Server.
Provides /api/cicd/query endpoint that:
1. Connects to the CI/CD MCP server (stdio)
2. Uses O3 LLM to decide which tools to call
3. Fetches build data via MCP tools
4. Analyzes failures and returns diagnosis + fixes
"""

import json
import logging
import os
from contextlib import AsyncExitStack
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from langchain_openai import AzureChatOpenAI
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import BaseModel

from app.config import Config

logger = logging.getLogger(__name__)

# Constants
MAX_LLM_ITERATIONS = 3

# Router
mcp_cicd_router = APIRouter()

# Config
global_config = Config()

# Initialize Azure OpenAI (O3 for reasoning, via langchain for tool calling)
llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    temperature=0.2,
    max_tokens=4000,
)


# ============================================================================
# MCP Client State
# ============================================================================

class MCPClientState:
    """Manages MCP client connection state."""

    def __init__(self):
        self.connected: bool = False
        self.session: Optional[ClientSession] = None
        self.exit_stack: AsyncExitStack = AsyncExitStack()
        self.server_path: Optional[str] = None
        self.available_tools: List[str] = []

    def reset(self) -> None:
        self.connected = False
        self.session = None
        self.exit_stack = AsyncExitStack()
        self.server_path = None
        self.available_tools = []


client_state = MCPClientState()


# ============================================================================
# Request / Response Models
# ============================================================================

class CICDQueryRequest(BaseModel):
    """User query for CI/CD investigation."""
    url: str                            # GitHub Actions URL (required)
    query: Optional[str] = None         # User question (optional - can be specific or null)
    nuid: Optional[str] = None


class CICDQueryResponse(BaseModel):
    """Response with analysis."""
    response: str
    tool_calls: Optional[List[Dict[str, Any]]] = None
    sources: Optional[List[str]] = None
    error: Optional[str] = None


class ConnectionStatus(BaseModel):
    connected: bool
    server_path: Optional[str] = None
    available_tools: Optional[List[str]] = None
    error: Optional[str] = None


# ============================================================================
# MCP Connection
# ============================================================================

async def connect_to_server(server_path: str) -> ConnectionStatus:
    """Connect to the CI/CD MCP server."""
    if client_state.session:
        await client_state.exit_stack.aclose()
        client_state.exit_stack = AsyncExitStack()
        client_state.session = None
        client_state.connected = False

    try:
        if not os.path.exists(server_path):
            return ConnectionStatus(connected=False, error=f"Server not found: {server_path}")

        server_params = StdioServerParameters(
            command="python", args=[server_path], env=None
        )

        stdio_transport = await client_state.exit_stack.enter_async_context(
            stdio_client(server_params)
        )
        stdio, write = stdio_transport
        session = await client_state.exit_stack.enter_async_context(
            ClientSession(stdio, write)
        )

        await session.initialize()

        response = await session.list_tools()
        available_tools = [tool.name for tool in response.tools]

        client_state.session = session
        client_state.connected = True
        client_state.server_path = server_path
        client_state.available_tools = available_tools

        logger.info(f"Connected to CI/CD MCP server. Tools: {available_tools}")
        return ConnectionStatus(
            connected=True,
            server_path=server_path,
            available_tools=available_tools,
        )

    except Exception as e:
        logger.error(f"MCP connection failed: {str(e)}")
        return ConnectionStatus(connected=False, error=f"Connection error: {str(e)}")


async def ensure_connected() -> ClientSession:
    """Auto-connect to MCP server if not already connected."""
    if not client_state.connected or not client_state.session:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        server_path = os.path.join(script_dir, "mcp_server.py")
        result = await connect_to_server(server_path)
        if not result.connected:
            raise HTTPException(status_code=503, detail=f"MCP server connection failed: {result.error}")
    return client_state.session


# ============================================================================
# Query Processing
# ============================================================================

async def process_cicd_query(
    url: str,
    query: Optional[str],
    session: ClientSession,
) -> CICDQueryResponse:
    """
    Process a CI/CD investigation query:
    1. LLM reads user URL + query
    2. LLM picks MCP tools to call (get_build_summary, get_failed_steps, etc.)
    3. Tool results come back
    4. LLM synthesizes final analysis with root cause + fixes
    """
    # Get available tools
    response = await session.list_tools()
    available_tools = [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.inputSchema,
            },
        }
        for tool in response.tools
    ]

    # Build the user message
    if query and query.strip():
        user_content = (
            f"Investigate this GitHub Actions build:\n"
            f"URL: {url}\n\n"
            f"User's question: {query}\n\n"
            f"Use the available tools to fetch build data, then analyze the failure and answer the question."
        )
    else:
        user_content = (
            f"Investigate this GitHub Actions build:\n"
            f"URL: {url}\n\n"
            f"Use the available tools to fetch build data. "
            f"Identify the root cause of any failures, explain what happened, and suggest fixes."
        )

    system_prompt = (
        "You are a senior CI/CD engineer investigating GitHub Actions build failures. "
        "You have MCP tools available to fetch build data from GitHub Enterprise.\n\n"
        "Available tools:\n"
        "- get_build_summary(url): Get run overview with job statuses\n"
        "- get_failed_steps(url): Get details of failed jobs and steps\n"
        "- get_job_error_logs(url): Get error log excerpts from failed jobs\n"
        "- get_full_build_context(url): Get comprehensive failure report (use for deep analysis)\n"
        "- list_workflow_runs(owner, repo, branch, status): List recent runs\n\n"
        "Strategy:\n"
        "1. Start with get_full_build_context to get the complete picture\n"
        "2. If you need more detail on specific logs, use get_job_error_logs\n"
        "3. Analyze the data and provide:\n"
        "   - Root cause (clear 1-2 sentence summary)\n"
        "   - Detailed analysis with log references\n"
        "   - Actionable fix steps\n"
        "   - Classification (type + severity)\n\n"
        "Use markdown formatting in your response. Be specific and actionable."
    )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]

    # LLM call with tools
    llm_response = llm.invoke(messages, tools=available_tools)

    tool_call_records = []
    sources_used = set()
    final_text = []
    iteration = 0

    while iteration < MAX_LLM_ITERATIONS:
        iteration += 1
        tool_calls = getattr(llm_response, "tool_calls", None)

        if tool_calls:
            for tool_call in tool_calls:
                function_info = tool_call.function if hasattr(tool_call, "function") else tool_call
                tool_name = (
                    function_info.name if hasattr(function_info, "name") else tool_call.get("name")
                )
                tool_args = (
                    function_info.arguments
                    if hasattr(function_info, "arguments")
                    else tool_call.get("args", {})
                )

                if isinstance(tool_args, str):
                    tool_args = json.loads(tool_args)

                sources_used.add(tool_name)
                logger.info(f"Calling MCP tool: {tool_name}({tool_args})")

                # Call MCP tool
                result = await session.call_tool(tool_name, tool_args)

                content_str = (
                    "".join([str(item) for item in result.content])
                    if isinstance(result.content, list)
                    else str(result.content)
                )

                tool_call_records.append({
                    "tool": tool_name,
                    "args": tool_args,
                    "result_preview": content_str[:500],
                })

                messages.append({
                    "role": "function",
                    "name": tool_name,
                    "content": content_str,
                })

            # Ask LLM to synthesize
            if iteration < MAX_LLM_ITERATIONS:
                messages.append({
                    "role": "user",
                    "content": (
                        "Based on the tool results above, provide your analysis. "
                        "Include root cause, detailed explanation, and recommended fixes. "
                        "Do not call tools again."
                    ),
                })

            llm_response = llm.invoke(messages, tools=available_tools)

            if hasattr(llm_response, "content") and llm_response.content:
                final_text.append(llm_response.content)
                break
        else:
            # No tool calls — direct response
            if hasattr(llm_response, "content") and llm_response.content:
                final_text.append(llm_response.content)
            break

    return CICDQueryResponse(
        response="\n".join(final_text) if final_text else "Unable to analyze build.",
        tool_calls=tool_call_records if tool_call_records else None,
        sources=list(sources_used) if sources_used else None,
    )


# ============================================================================
# FastAPI Endpoints
# ============================================================================

@mcp_cicd_router.post("/query", response_model=CICDQueryResponse)
async def query_endpoint(request: CICDQueryRequest) -> CICDQueryResponse:
    """
    Main CI/CD investigation endpoint.
    Provide a GitHub Actions URL and optional question.
    Uses MCP tools + LLM to analyze the build and return diagnosis.

    Examples:
      - {"url": "https://github.kp.org/HPTS/orchestration-app-api/actions/runs/2382729/job/18508998"}
      - {"url": "...", "query": "why did the version check fail?"}
      - {"url": "...", "query": "what version should I bump to?"}
    """
    try:
        logger.info(f"CI/CD query - URL: {request.url}, Query: {request.query}")

        session = await ensure_connected()

        result = await process_cicd_query(
            url=request.url,
            query=request.query,
            session=session,
        )

        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Query endpoint error: {str(e)}")
        return CICDQueryResponse(response=f"Error: {str(e)}")


@mcp_cicd_router.get("/status", response_model=ConnectionStatus)
async def status_endpoint() -> ConnectionStatus:
    """Get MCP connection status."""
    return ConnectionStatus(
        connected=client_state.connected,
        server_path=client_state.server_path,
        available_tools=client_state.available_tools,
    )


@mcp_cicd_router.post("/auto-connect", response_model=ConnectionStatus)
async def auto_connect_endpoint() -> ConnectionStatus:
    """Manually trigger connection to CI/CD MCP server."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    server_path = os.path.join(script_dir, "mcp_server.py")
    return await connect_to_server(server_path)


@mcp_cicd_router.post("/disconnect")
async def disconnect_endpoint() -> Dict:
    """Disconnect from MCP server."""
    try:
        if client_state.session:
            await client_state.exit_stack.aclose()
            client_state.reset()
        return {"success": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

import asyncio
import os
import sys
import json
from typing import Optional, Dict, Any, List
from contextlib import AsyncExitStack
from pydantic import BaseModel
from fastapi import APIRouter, HTTPException, BackgroundTasks, Depends

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from langchain_openai import AzureChatOpenAI
from app.config import Config

# Create router with prefix and tags
mcp_client_router = APIRouter(
    prefix="/api/mcp/client",
    tags=["mcp-client"],
)

# Configuration
global_config = Config()

# Initialize Azure OpenAI
llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    temperature=0.3,
    max_tokens=1000
)

# Global client state
client_state = {
    "connected": False,
    "session": None,
    "exit_stack": AsyncExitStack(),
    "server_path": None,
    "available_tools": []
}

# Request/Response Models
class MathQuery(BaseModel):
    query: str

class MathResponse(BaseModel):
    response: str
    tool_calls: Optional[List[Dict[str, Any]]] = None

class ConnectionRequest(BaseModel):
    server_path: str

class ConnectionStatus(BaseModel):
    connected: bool
    server_path: Optional[str] = None
    available_tools: Optional[List[str]] = None
    error: Optional[str] = None

# Helper Functions
async def ensure_connected():
    """Ensure that client is connected to the MCP server"""
    if not client_state["connected"] or not client_state["session"]:
        raise HTTPException(
            status_code=503, 
            detail="MCP server connection not established. Call /connect endpoint first."
        )
    return client_state["session"]

async def connect_to_server(server_path: str) -> ConnectionStatus:
    """Connect to an MCP server using stdio transport"""
    # Clean up any existing connection
    if client_state["session"]:
        await client_state["exit_stack"].aclose()
        client_state["exit_stack"] = AsyncExitStack()
        client_state["session"] = None
        client_state["connected"] = False
    
    try:
        # Validate server script
        is_python = server_path.endswith('.py')
        if not is_python:
            return ConnectionStatus(
                connected=False, 
                error="Server script must be a .py file"
            )
        
        # Check if file exists
        if not os.path.exists(server_path):
            return ConnectionStatus(
                connected=False, 
                error=f"Server script not found at: {server_path}"
            )
            
        # Set up connection
        server_params = StdioServerParameters(
            command="python",
            args=[server_path],
            env=None
        )
        
        # Connect to the server
        stdio_transport = await client_state["exit_stack"].enter_async_context(
            stdio_client(server_params)
        )
        stdio, write = stdio_transport
        session = await client_state["exit_stack"].enter_async_context(
            ClientSession(stdio, write)
        )
        
        # Initialize the session
        await session.initialize()
        
        # List available tools
        response = await session.list_tools()
        tools = response.tools
        available_tools = [tool.name for tool in tools]
        
        # Update client state
        client_state["session"] = session
        client_state["connected"] = True
        client_state["server_path"] = server_path
        client_state["available_tools"] = available_tools
        
        return ConnectionStatus(
            connected=True,
            server_path=server_path,
            available_tools=available_tools
        )
        
    except Exception as e:
        return ConnectionStatus(
            connected=False,
            error=f"Connection error: {str(e)}"
        )

async def process_query(query: str, session: ClientSession) -> MathResponse:
    """Process a math query using the MCP server"""
    messages = [
        {
            "role": "user",
            "content": query
        }
    ]

    # Get available tools
    response = await session.list_tools()
    available_tools = [{
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.inputSchema
        }
    } for tool in response.tools]
    
    # Initial LLM call
    llm_response = llm.invoke(messages, tools=available_tools)
    
    # Track tool calls for response
    tool_call_records = []
    final_text = []

    # Process the response and handle tool calls
    while True:
        # If the model wants to call a tool/function
        tool_calls = getattr(llm_response, "tool_calls", None)
        if tool_calls:
            for tool_call in tool_calls:
                function_info = tool_call.function if hasattr(tool_call, "function") else tool_call
                
                tool_name = function_info.name if hasattr(function_info, "name") else tool_call.get("name")
                tool_args = function_info.arguments if hasattr(function_info, "arguments") else tool_call.get("args", {})
                
                # If args is a string, parse it as JSON
                if isinstance(tool_args, str):
                    tool_args = json.loads(tool_args)
                
                # Call the tool
                result = await session.call_tool(tool_name, tool_args)
                
                # Record tool call for response
                tool_call_records.append({
                    "tool": tool_name,
                    "args": tool_args,
                    "result": result.content
                })
                
                # Add tool result to messages
                content_str = (
                    "".join([str(item) for item in result.content])
                    if isinstance(result.content, list)
                    else str(result.content)
                )
                messages.append({
                    "role": "function",
                    "name": tool_name,
                    "content": content_str
                })
            
            # Re-invoke the model with updated messages
            llm_response = llm.invoke(messages, tools=available_tools)
            # If the new response is just text, break and return it
            if hasattr(llm_response, "content") and llm_response.content:
                final_text.append(llm_response.content)
                break
        else:
            # If the response is just text, return it
            if hasattr(llm_response, "content") and llm_response.content:
                final_text.append(llm_response.content)
            break

    return MathResponse(
        response="\n".join(final_text),
        tool_calls=tool_call_records
    )

# FastAPI Endpoints
@mcp_client_router.post("/connect", response_model=ConnectionStatus)
async def connect_endpoint(request: ConnectionRequest) -> ConnectionStatus:
    """
    Connect to the MCP server specified by the path.
    
    The server script must be a Python file (.py) implementing MCP server protocol.
    """
    return await connect_to_server(request.server_path)

@mcp_client_router.post("/math", response_model=MathResponse)
async def math_query_endpoint(query: MathQuery) -> MathResponse:
    """
    Process a natural language math query using the MCP server.
    
    Examples:
    - "What is 25 plus 75?"
    - "Calculate the BMI for someone who is 175cm tall and weighs 70kg"
    
    Note: Automatically connects to the MCP server if not already connected.
    """
    try:
        # Check if we're already connected
        if not client_state["connected"] or not client_state["session"]:
            # Auto-connect to the server
            script_dir = os.path.dirname(os.path.abspath(__file__))
            server_path = os.path.join(script_dir, "server_poc.py")
            
            connection_result = await connect_to_server(server_path)
            if not connection_result.connected:
                raise HTTPException(
                    status_code=503,
                    detail=f"Failed to auto-connect to MCP server: {connection_result.error}"
                )
                
            print(f"Auto-connected to MCP server at: {server_path}")
            
        # Now we're sure we have a session
        session = client_state["session"]
        return await process_query(query.query, session)
    except HTTPException:
        # Re-raise HTTP exceptions as-is
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Error processing query: {str(e)}"
        )

@mcp_client_router.get("/status", response_model=ConnectionStatus)
async def status_endpoint() -> ConnectionStatus:
    """
    Get the current connection status of the MCP client.
    """
    return ConnectionStatus(
        connected=client_state["connected"],
        server_path=client_state["server_path"],
        available_tools=client_state["available_tools"]
    )

@mcp_client_router.post("/disconnect")
async def disconnect_endpoint() -> Dict[str, bool]:
    """
    Disconnect from the current MCP server.
    """
    try:
        if client_state["session"]:
            await client_state["exit_stack"].aclose()
            client_state["exit_stack"] = AsyncExitStack()
            client_state["session"] = None
            client_state["connected"] = False
            client_state["server_path"] = None
            client_state["available_tools"] = []
        return {"success": True}
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Error during disconnect: {str(e)}"
        )

# Auto-connect helper endpoint (provides the full server path for convenience)
@mcp_client_router.post("/auto-connect", response_model=ConnectionStatus) 
async def auto_connect_endpoint() -> ConnectionStatus:
    """
    Connect to the default MCP server in this project.
    """
    script_dir = os.path.dirname(os.path.abspath(__file__))
    server_path = os.path.join(script_dir, "server_poc.py")
    return await connect_to_server(server_path)

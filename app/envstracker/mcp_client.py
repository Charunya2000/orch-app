"""
FastAPI Client for Environment Tracker MCP Server
Integrates with FastAPI to provide /api/envtracker/query endpointUses MCP tools that intelligently call APIs based on keywords."""

import asyncio
import os
import json
from typing import Optional, Dict, Any, List, Set
from contextlib import AsyncExitStack
from pydantic import BaseModel
from fastapi import APIRouter, HTTPException
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from langchain_openai import AzureChatOpenAI
import httpx
import logging
from datetime import datetime
from app.config import Config
from app.envstracker.utils import MongoDBUtils

# Configure logging
logger = logging.getLogger(__name__)


def _extract_tool_call(tool_call):
    """Normalize a langchain/OpenAI tool call into (id, name, args dict)."""
    function_info = tool_call.function if hasattr(tool_call, "function") else tool_call
    call_id = tool_call.id if hasattr(tool_call, "id") else tool_call.get("id")
    name = function_info.name if hasattr(function_info, "name") else tool_call.get("name")
    args = function_info.arguments if hasattr(function_info, "arguments") else tool_call.get("args", {})
    if isinstance(args, str):
        args = json.loads(args)
    return call_id, name, args


# Create router
mcp_envtracker_router = APIRouter()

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

# ============================================================================
# MongoDB Chat History Helpers
# ============================================================================

def get_mongo_chat():
    """Get MongoDB connection for chat history"""
    try:
        mongo_utils = MongoDBUtils()
        db = mongo_utils.db  # Direct access to db property
        collection = db.chat_history
        logger.info(f"MongoDB chat_history collection connected: {collection.name}")
        return collection
    except Exception as e:
        logger.error(f"Failed to connect to MongoDB chat_history: {str(e)}")
        raise

def save_chat_history(session_id: str, nuid: str, user_message: str, assistant_message: str):
    """
    Save chat history to MongoDB.
    Maintains last 3 interactions (6 messages) per session.
    
    Args:
        session_id: Session identifier
        nuid: User identifier
        user_message: User's query
        assistant_message: Assistant's response
    """
    try:
        logger.info(f"💾 Attempting to save chat history for session: {session_id}")
        collection = get_mongo_chat()
        now = datetime.utcnow().isoformat()
        
        # Find existing session
        session_doc = collection.find_one({"session_id": session_id})
        logger.info(f"Existing session found: {session_doc is not None}")
        
        if session_doc:
            # Update existing session
            messages = session_doc.get("messages", [])
            logger.info(f"Current message count: {len(messages)}")
            
            # Add new interaction
            messages.append({"role": "user", "content": user_message, "timestamp": now})
            messages.append({"role": "assistant", "content": assistant_message, "timestamp": now})
            
            # Keep only last 6 messages (3 interactions)
            if len(messages) > 6:
                messages = messages[-6:]
                logger.info(f"Applied rolling window, kept last 6 messages")
            
            result = collection.update_one(
                {"session_id": session_id},
                {
                    "$set": {
                        "messages": messages,
                        "updated_at": now,
                        "metadata.last_query": user_message
                    }
                }
            )
            logger.info(f"✅ Updated chat history for session: {session_id}, modified: {result.modified_count}, messages: {len(messages)}")
        else:
            # Create new session
            new_doc = {
                "session_id": session_id,
                "nuid": nuid,
                "created_at": now,
                "updated_at": now,
                "messages": [
                    {"role": "user", "content": user_message, "timestamp": now},
                    {"role": "assistant", "content": assistant_message, "timestamp": now}
                ],
                "metadata": {"last_query": user_message}
            }
            result = collection.insert_one(new_doc)
            logger.info(f"✅ Created new chat history for session: {session_id}, inserted_id: {result.inserted_id}")
            
    except Exception as e:
        logger.error(f"❌ Error saving chat history for session {session_id}: {str(e)}", exc_info=True)

def get_chat_history(session_id: str) -> List[Dict[str, Any]]:
    """
    Retrieve chat history for a session.
    
    Args:
        session_id: Session identifier
        
    Returns:
        List of message dictionaries with role, content, timestamp
    """
    try:
        logger.info(f"📖 Attempting to retrieve chat history for session: {session_id}")
        collection = get_mongo_chat()
        session_doc = collection.find_one({"session_id": session_id})
        
        if session_doc:
            messages = session_doc.get("messages", [])
            logger.info(f"✅ Retrieved {len(messages)} messages for session: {session_id}")
            # Log message preview
            for i, msg in enumerate(messages[:2]):  # Show first 2 for debugging
                logger.info(f"  Message {i+1}: {msg['role']} - {msg['content'][:50]}...")
            return messages
        else:
            logger.warning(f"⚠️  No chat history found for session: {session_id}")
            return []
            
    except Exception as e:
        logger.error(f"❌ Error retrieving chat history for session {session_id}: {str(e)}", exc_info=True)
        return []

# Request/Response Models
class QueryRequest(BaseModel):
    """User query request"""
    query: str
    nuid: Optional[str] = None
    session_id: Optional[str] = None

class QueryResponse(BaseModel):
    """Query response"""
    response: str
    tool_calls: Optional[List[Dict[str, Any]]] = None
    sources: Optional[List[str]] = None
    history: Optional[List[Dict[str, Any]]] = []

class ConnectionStatus(BaseModel):
    """Connection status"""
    connected: bool
    server_path: Optional[str] = None
    available_tools: Optional[List[str]] = None
    error: Optional[str] = None

# ============================================================================
# Query Intent Router
# ============================================================================

def classify_query_intent(query: str, has_history: bool) -> str:
    """
    Classify user query intent to route appropriately.
    
    Returns:
        - 'history_only': User asking about previous conversation
        - 'mcp_only': User asking for fresh data
        - 'hybrid': User needs both context and new data
    """
    query_lower = query.lower().strip()
    
    # Patterns for history-only queries (follow-ups, clarifications)
    history_patterns = [
        "summarize", "summary", "what did", "you said", "you mentioned",
        "earlier", "previous", "before", "last time", "remind me",
        "what was", "tell me again", "repeat", "clarify", "explain that",
        "more details", "elaborate", "expand on", "tell me more about that",
        "what about the", "regarding the", "about that", "that information",
        "the one you", "can you elaborate"
    ]
    
    # Patterns for fresh data queries (specific system/date requests)
    mcp_patterns = [
        "epic", "kphc", "health connect", "kpcc", "claims", "kpmc", "kp.org",
        "dtmobile", "mobile", "membership", "legacy", "vve", "foundation",
        "release", "deployment", "go live", "golive", "install", "regression",
        "dry run", "ots", "dor", "market", "environment", "when", "schedule",
        "upcoming", "next", "this month", "this week", "january", "february",
        "march", "april", "may", "june", "july", "august", "september",
        "october", "november", "december", "2025", "2026", "2027"
    ]
    
    # Check for history-only intent
    if has_history:
        history_matches = sum(1 for pattern in history_patterns if pattern in query_lower)
        mcp_matches = sum(1 for pattern in mcp_patterns if pattern in query_lower)
        
        # Strong history signal with no specific data keywords
        if history_matches > 0 and mcp_matches == 0:
            return 'history_only'
        
        # Both signals present = hybrid
        if history_matches > 0 and mcp_matches > 0:
            return 'hybrid'
    
    # Default to MCP for specific data queries
    return 'mcp_only'

async def process_with_history(query: str, history: List[Dict[str, Any]]) -> QueryResponse:
    """
    Process query using only chat history (no MCP call).
    Used for follow-up questions, clarifications, summaries.
    """
    try:
        # Build context from history
        context_messages = [{"role": "system", "content": "You are a helpful assistant. Answer based on the conversation history provided."}]
        
        # Add history messages
        for msg in history:
            context_messages.append({
                "role": msg["role"],
                "content": msg["content"]
            })
        
        # Add current query
        context_messages.append({"role": "user", "content": query})
        
        # Get response from LLM using history only
        response = llm.invoke(context_messages)
        
        return QueryResponse(
            response=response.content if hasattr(response, 'content') else str(response),
            tool_calls=None,
            sources=["chat_history"],
            history=history
        )
    except Exception as e:
        logger.error(f"Error processing with history: {str(e)}")
        return QueryResponse(
            response=f"Error processing history: {str(e)}",
            history=history
        )

async def process_with_mcp_and_history(query: str, session: ClientSession, history: List[Dict[str, Any]]) -> QueryResponse:
    """
    Process query using both chat history and MCP tools.
    Used when user references previous conversation but needs new data.
    """
    try:
        # Get available tools from MCP server
        response = await session.list_tools()
        available_tools = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.inputSchema
                }
            }
            for tool in response.tools
        ]
        
        # Build messages with history context
        messages = [
            {"role": "system", "content": (
                "You are an expert release planning assistant. "
                "Use chat history for context but fetch fresh data using tools. "
                "Answer concisely and professionally."
            )}
        ]
        
        # Add recent history for context (last 2 interactions)
        if history:
            for msg in history[-4:]:
                messages.append({"role": msg["role"], "content": msg["content"]})
        
        # Add current query
        messages.append({"role": "user", "content": query})
        
        # Call LLM with tools
        llm_response = llm.invoke(messages, tools=available_tools)
        
        tool_call_records = []
        sources_used = set(["chat_history"])
        
        # Handle tool calls
        tool_calls = getattr(llm_response, "tool_calls", None)
        if tool_calls:
            parsed_calls = [_extract_tool_call(tc) for tc in tool_calls]

            # The assistant's tool-call message must precede the tool result messages
            messages.append({
                "role": "assistant",
                "content": llm_response.content or "",
                "tool_calls": [
                    {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                    for call_id, name, args in parsed_calls
                ]
            })

            for call_id, tool_name, tool_args in parsed_calls:
                sources_used.add(tool_name)
                
                # Call the tool
                result = await session.call_tool(tool_name, tool_args)
                
                tool_call_records.append({
                    "tool": tool_name,
                    "args": tool_args,
                    "result": result.content
                })
                
                content_str = (
                    "".join([str(item) for item in result.content])
                    if isinstance(result.content, list)
                    else str(result.content)
                )
                messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": content_str
                })
            
            # Final synthesis
            messages.append({
                "role": "user",
                "content": "Based on the tool results and conversation history, provide a clear, concise response."
            })
            llm_response = llm.invoke(messages)
        
        return QueryResponse(
            response=llm_response.content if hasattr(llm_response, 'content') else str(llm_response),
            tool_calls=tool_call_records if tool_call_records else None,
            sources=list(sources_used),
            history=history
        )
        
    except Exception as e:
        logger.error(f"Error processing hybrid query: {str(e)}")
        return QueryResponse(
            response=f"Error: {str(e)}",
            history=history
        )

# Helper Functions

class QueryResponse(BaseModel):
    """Query response"""
    response: str
    tool_calls: Optional[List[Dict[str, Any]]] = None
    sources: Optional[List[str]] = None
    history: Optional[List[Dict[str, Any]]] = []

class ConnectionStatus(BaseModel):
    """Connection status"""
    connected: bool
    server_path: Optional[str] = None
    available_tools: Optional[List[str]] = None
    error: Optional[str] = None

# Helper Functions
async def connect_to_server(server_path: str) -> ConnectionStatus:
    """Connect to MCP server using stdio transport"""
    if client_state["session"]:
        await client_state["exit_stack"].aclose()
        client_state["exit_stack"] = AsyncExitStack()
        client_state["session"] = None
        client_state["connected"] = False

    try:
        if not server_path.endswith('.py'):
            return ConnectionStatus(connected=False, error="Server must be a .py file")

        if not os.path.exists(server_path):
            return ConnectionStatus(connected=False, error=f"Server not found: {server_path}")

        server_params = StdioServerParameters(command="python", args=[server_path], env=None)

        stdio_transport = await client_state["exit_stack"].enter_async_context(
            stdio_client(server_params)
        )
        stdio, write = stdio_transport
        session = await client_state["exit_stack"].enter_async_context(
            ClientSession(stdio, write)
        )

        await session.initialize()

        response = await session.list_tools()
        tools = response.tools
        available_tools = [tool.name for tool in tools]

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
        return ConnectionStatus(connected=False, error=f"Connection error: {str(e)}")

async def extract_context_from_apis(query: str) -> Dict[str, Any]:
    """
    Extract context from existing API endpoints based on keywords in the query.
    """
    keyword_map = {
        "kphc": "kphc",
        "epic": "kphc",
        "health connect": "kphc",
        "kpcc": "kpcc",
        "kpmc": "kpmc",
        "kporg": "kporg",
        "kp.org": "kporg",
        "dtmobile": "kporg",
        "mobile": "kporg",
        "membership": "membership",
        "legacy": "membership",
        "claims": "claims",
        "claims calendar": "claims"
    }
    found: Set[str] = set()
    query_lower = query.lower()
    for key in keyword_map:
        if key in query_lower:
            found.add(key)

    # If no keyword found, pull all
    if not found:
        found = set(keyword_map.keys())

    context = {}
    async with httpx.AsyncClient() as client:
        for key in found:
            try:
                url = f"http://localhost:8000/api/envtracker/{keyword_map[key]}"
                resp = await client.get(url, timeout=10)
                if resp.status_code == 200:
                    context[key] = resp.json()
                else:
                    context[key] = f"Error: {resp.status_code}"
            except Exception as e:
                context[key] = f"Error: {str(e)}"
    return context

async def process_query(query: str, session: ClientSession) -> QueryResponse:
    """
    Process query using MCP server tools that call APIs intelligently.
    LLM decides which tools to call based on keywords in the query.
    """
    messages = [{"role": "user", "content": query}]

    # Get available tools from MCP server
    response = await session.list_tools()
    available_tools = [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.inputSchema
            }
        }
        for tool in response.tools
    ]

    # System prompt for executive/tester/manager audience
    system_prompt = (
        "You are an expert release planning assistant. "
        "Answer concisely and professionally for executives, testers, and managers. "
        "Use the available tools to fetch relevant data based on the query. "
        "Based on keywords in the query, intelligently call the appropriate tools:\n"
        "- For KPHC, Epic Health Connect, Epic queries: call get_kphc_data()\n"
        "- For KPCC queries: call get_kpcc_data()\n"
        "- For KPMC queries: call get_kpmc_data()\n"
        "- For KP.Org, DTMobile, Mobile, Web queries: call get_kporg_data()\n"
        "- For Membership, Legacy Membership queries: call get_membership_data()\n"
        "- For Claims, Claims Calendar, Claims Releases queries: call get_claims_data()\n"
        "- For general analysis or all activity: call get_all_systems_data()\n"
        "After fetching data, provide a clear, professional answer based on the results."
        "Make sure response are concise targeted to being dispaled in *chat widget** and reactive to user's query"
        "Unless explicityly requested by user, response must be concise, summarized, and less verbose"
    )

    messages.insert(0, {"role": "system", "content": system_prompt})

    # Initial LLM call to determine which tools to use
    llm_response = llm.invoke(messages, tools=available_tools)

    tool_call_records = []
    final_text = []
    sources_used = set()
    max_iterations = 3  # Prevent infinite loops
    iteration = 0

    # Handle tool calls
    while iteration < max_iterations:
        iteration += 1
        tool_calls = getattr(llm_response, "tool_calls", None)
        
        if tool_calls:
            parsed_calls = [_extract_tool_call(tc) for tc in tool_calls]

            # The assistant's tool-call message must precede the tool result messages
            messages.append({
                "role": "assistant",
                "content": llm_response.content or "",
                "tool_calls": [
                    {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                    for call_id, name, args in parsed_calls
                ]
            })

            for call_id, tool_name, tool_args in parsed_calls:
                sources_used.add(tool_name)

                # Call the tool
                result = await session.call_tool(tool_name, tool_args)

                # Record tool call
                tool_call_records.append({
                    "tool": tool_name,
                    "args": tool_args,
                    "result": result.content
                })

                # Add result to messages
                content_str = (
                    "".join([str(item) for item in result.content])
                    if isinstance(result.content, list)
                    else str(result.content)
                )
                messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": content_str
                })

            # Re-invoke LLM with synthesis instruction
            if iteration < max_iterations:
                messages.append({
                    "role": "user",
                    "content": "Based on the tool results above, provide a clear, concise response. Do not call tools again."
                })
            
            llm_response = llm.invoke(messages, tools=available_tools)
            if hasattr(llm_response, "content") and llm_response.content:
                final_text.append(llm_response.content)
                break
        else:
            if hasattr(llm_response, "content") and llm_response.content:
                final_text.append(llm_response.content)
            break

    return QueryResponse(
        response="\n".join(final_text) if final_text else "Unable to process query.",
        tool_calls=tool_call_records if tool_call_records else None,
        sources=list(sources_used) if sources_used else None,
        history=[]
    )

# ============================================================================
# FastAPI Endpoints
# ============================================================================

@mcp_envtracker_router.post("/query", response_model=QueryResponse)
async def query_endpoint(request: QueryRequest) -> QueryResponse:
    """
    Main entry point: Query environment tracker data.
    Intelligently routes based on query intent:
    - History-only: Follow-up questions, summaries, clarifications
    - MCP-only: Fresh data queries
    - Hybrid: Contextual queries needing both history and new data
    """
    try:
        # Log request
        #logger.info(f"Query received - nuid: {request.nuid}, session_id: {request.session_id}")
        #logger.info(f"Query: {request.query}")
        
        # Retrieve chat history if session_id provided
        history = []
        if request.session_id:
            history = get_chat_history(request.session_id)
            logger.info(f"Retrieved {len(history)} messages from history")
        
        # Classify query intent
        intent = classify_query_intent(request.query, has_history=len(history) > 0)
        logger.info(f"Query intent classified as: {intent}")
        
        # Route based on intent
        if intent == 'history_only':
            # Process using only chat history (no MCP call)
            logger.info("Routing to history-only processing")
            result = await process_with_history(request.query, history)
            
        elif intent == 'hybrid':
            # Process using both history and MCP tools
            logger.info("Routing to hybrid processing (history + MCP)")
            
            # Auto-connect if needed
            if not client_state["connected"] or not client_state["session"]:
                script_dir = os.path.dirname(os.path.abspath(__file__))
                server_path = os.path.join(script_dir, "mcp_server.py")
                connection_result = await connect_to_server(server_path)
                if not connection_result.connected:
                    raise HTTPException(
                        status_code=503,
                        detail=f"Failed to connect: {connection_result.error}"
                    )
            
            session = client_state["session"]
            result = await process_with_mcp_and_history(request.query, session, history)
            
        else:  # mcp_only
            # Process using only MCP tools (standard flow)
            logger.info("Routing to MCP-only processing")
            
            # Auto-connect if needed
            if not client_state["connected"] or not client_state["session"]:
                script_dir = os.path.dirname(os.path.abspath(__file__))
                server_path = os.path.join(script_dir, "mcp_server.py")
                connection_result = await connect_to_server(server_path)
                if not connection_result.connected:
                    raise HTTPException(
                        status_code=503,
                        detail=f"Failed to connect: {connection_result.error}"
                    )
            
            session = client_state["session"]
            result = await process_query(request.query, session)
            result.history = history
        
        # Save chat history if session_id provided
        if request.session_id and request.nuid:
            save_chat_history(
                session_id=request.session_id,
                nuid=request.nuid,
                user_message=request.query,
                assistant_message=result.response
            )
        
        # Return response
        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in query_endpoint: {str(e)}")
        return QueryResponse(response=f"Error: {str(e)}", history=[])

@mcp_envtracker_router.get("/status", response_model=ConnectionStatus)
async def status_endpoint() -> ConnectionStatus:
    """Get current MCP connection status"""
    return ConnectionStatus(
        connected=client_state["connected"],
        server_path=client_state["server_path"],
        available_tools=client_state["available_tools"]
    )

@mcp_envtracker_router.post("/connect")
async def connect_endpoint(server_path: str) -> ConnectionStatus:
    """Connect to custom MCP server path"""
    return await connect_to_server(server_path)

@mcp_envtracker_router.post("/auto-connect", response_model=ConnectionStatus)
async def auto_connect_endpoint() -> ConnectionStatus:
    """Auto-connect to default env tracker MCP server"""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    server_path = os.path.join(script_dir, "mcp_server.py")
    return await connect_to_server(server_path)

@mcp_envtracker_router.post("/disconnect")
async def disconnect_endpoint() -> Dict[str, bool]:
    """Disconnect from MCP server"""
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
        raise HTTPException(status_code=500, detail=f"Error: {str(e)}")

@mcp_envtracker_router.get("/tools")
async def list_tools_endpoint() -> Dict[str, List[str]]:
    """List available tools"""
    if not client_state["connected"]:
        raise HTTPException(status_code=503, detail="Not connected to MCP server")
    return {"tools": client_state["available_tools"]}

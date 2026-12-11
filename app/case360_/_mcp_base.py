"""
MCP (Model Context Protocol) Base Utilities Module
===================================================
Provides core MCP functionality for the case360 project:
- MCP client session management
- Tool loading and registry
- Async tool invocation wrappers
- Error handling and logging

Author: Sri (MCP Migration)
Date: March 2, 2026
"""

import json
import asyncio
import sys
from typing import Any, Callable, Dict, List, Optional, Union, TypedDict
from dataclasses import dataclass

# Configure logging
import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr
)

# Import native MCP components (no langchain adapters!)
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import Tool  # Native MCP Tool type

# ==================== JSON-RPC Message Types (MCP Protocol) ====================

@dataclass
class JSONRPCRequest:
    """JSON-RPC 2.0 Request - Part of MCP base protocol"""
    jsonrpc: str = "2.0"
    method: str = ""
    params: Dict[str, Any] = None
    id: Union[str, int, None] = None

    def to_dict(self) -> Dict[str, Any]:
        result = {"jsonrpc": self.jsonrpc, "method": self.method}
        if self.params:
            result["params"] = self.params
        if self.id is not None:
            result["id"] = self.id
        return result

    def to_json(self) -> str:
        return json.dumps(self.to_dict())


@dataclass
class JSONRPCResponse:
    """JSON-RPC 2.0 Response - Part of MCP base protocol"""
    jsonrpc: str = "2.0"
    result: Optional[Dict[str, Any]] = None
    error: Optional[Dict[str, Any]] = None
    id: Union[str, int, None] = None

    def to_dict(self) -> Dict[str, Any]:
        result = {"jsonrpc": self.jsonrpc}
        if self.result is not None:
            result["result"] = self.result
        if self.error is not None:
            result["error"] = self.error
        if self.id is not None:
            result["id"] = self.id
        return result

    def to_json(self) -> str:
        return json.dumps(self.to_dict())


# ==================== MCP Tool Types ====================

class MCPToolInput(TypedDict, total=False):
    """MCP Tool input parameter container"""
    pass


@dataclass
class MCPTool:
    """MCP Tool definition"""
    name: str
    description: str
    inputSchema: Dict[str, Any]
    handler: Callable = None
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.inputSchema
        }


# ==================== MCP Tool Registry ====================

class MCPToolRegistry:
    """Central registry for MCP tools"""
    
    def __init__(self):
        self.tools: Dict[str, MCPTool] = {}
        self.handlers: Dict[str, Callable] = {}
        self.logger = logging.getLogger(__name__)
    
    def register(self, tool: MCPTool) -> None:
        """Register a new MCP tool"""
        self.tools[tool.name] = tool
        if tool.handler:
            self.handlers[tool.name] = tool.handler
        self.logger.info(f"Registered MCP tool: {tool.name}")
    
    def register_handler(self, tool_name: str, handler: Callable) -> None:
        """Register a handler for an existing tool"""
        if tool_name not in self.tools:
            self.logger.warning(f"Tool {tool_name} not registered yet")
        self.handlers[tool_name] = handler
        self.logger.info(f"Registered handler for tool: {tool_name}")
    
    def get_tool(self, tool_name: str) -> Optional[MCPTool]:
        """Get tool by name"""
        return self.tools.get(tool_name)
    
    def get_handler(self, tool_name: str) -> Optional[Callable]:
        """Get handler by tool name"""
        return self.handlers.get(tool_name)
    
    def list_tools(self) -> List[Dict[str, Any]]:
        """List all registered tools"""
        return [tool.to_dict() for tool in self.tools.values()]
    
    async def invoke_tool(self, tool_name: str, params: Dict[str, Any]) -> Any:
        """Invoke a tool handler"""
        handler = self.get_handler(tool_name)
        if not handler:
            raise ValueError(f"No handler found for tool: {tool_name}")
        
        try:
            if asyncio.iscoroutinefunction(handler):
                result = await handler(**params)
            else:
                result = handler(**params)
            return result
        except Exception as e:
            self.logger.error(f"Error invoking tool {tool_name}: {e}", exc_info=True)
            raise


# ==================== MCP Server Utilities ====================

class MCPServer:
    """Base MCP Server implementation"""
    
    def __init__(self, name: str):
        self.name = name
        self.registry = MCPToolRegistry()
        self.logger = logging.getLogger(f"MCPServer:{name}")
        self.logger.info(f"Initializing MCP Server: {name}")
    
    def register_tool(self, 
                      tool_name: str, 
                      description: str,
                      input_schema: Dict[str, Any],
                      handler: Callable) -> None:
        """Register a new tool with handler"""
        tool = MCPTool(
            name=tool_name,
            description=description,
            inputSchema=input_schema,
            handler=handler
        )
        self.registry.register(tool)
    
    async def handle_request(self, request_data: str) -> str:
        """Handle incoming JSON-RPC request"""
        try:
            request_dict = json.loads(request_data)
            request = JSONRPCRequest(**request_dict)
            
            self.logger.info(f"Received request: {request.method}")
            
            if request.method == "tools/list":
                result = {"tools": self.registry.list_tools()}
                response = JSONRPCResponse(
                    result=result,
                    id=request.id
                )
            elif request.method == "tools/call":
                tool_name = request.params.get("name") if request.params else None
                tool_params = request.params.get("arguments", {}) if request.params else {}
                
                result = await self.registry.invoke_tool(tool_name, tool_params)
                response = JSONRPCResponse(
                    result={"content": [{"type": "text", "text": str(result)}]},
                    id=request.id
                )
            else:
                response = JSONRPCResponse(
                    error={"code": -32601, "message": f"Method not found: {request.method}"},
                    id=request.id
                )
            
            return response.to_json()
        
        except Exception as e:
            self.logger.error(f"Error handling request: {e}", exc_info=True)
            response = JSONRPCResponse(
                error={"code": -32603, "message": f"Internal error: {str(e)}"},
                id=getattr(request, 'id', None)
            )
            return response.to_json()


# ==================== MCP Tool Wrapper ====================

def mcp_tool(name: str = None, description: str = None):
    """Decorator to register a function as an MCP tool"""
    def decorator(func):
        func._mcp_tool = True
        func._mcp_name = name or func.__name__
        func._mcp_description = description or func.__doc__ or ""
        return func
    return decorator


# ==================== Helper Functions ====================

def create_input_schema(params: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
    """
    Create JSON Schema for tool inputs
    
    Example:
        params = {
            "nuid": {"type": "string", "description": "User ID"},
            "mrn": {"type": "string", "description": "Member MRN"}
        }
    """
    properties = {}
    required = []
    
    for param_name, param_info in params.items():
        properties[param_name] = {
            "type": param_info.get("type", "string"),
            "description": param_info.get("description", "")
        }
        if param_info.get("required", True):
            required.append(param_name)
    
    return {
        "type": "object",
        "properties": properties,
        "required": required
    }


def parse_mcp_response(response_text: str) -> Dict[str, Any]:
    """Parse JSON-RPC response"""
    try:
        response_dict = json.loads(response_text)
        return response_dict
    except json.JSONDecodeError as e:
        logging.error(f"Failed to parse MCP response: {e}")
        return {"error": str(e)}


# ==================== MCP Client Utilities ====================

class MCPClient:
    """MCP Client for communicating with MCP servers"""
    
    def __init__(self, name: str):
        self.name = name
        self.logger = logging.getLogger(f"MCPClient:{name}")
        self.request_id = 0
    
    def create_request(self, method: str, params: Dict[str, Any] = None) -> JSONRPCRequest:
        """Create a JSON-RPC request"""
        self.request_id += 1
        return JSONRPCRequest(
            method=method,
            params=params or {},
            id=self.request_id
        )
    
    async def call_tool(self, tool_name: str, **kwargs) -> Any:
        """Call a remote tool"""
        params = {
            "name": tool_name,
            "arguments": kwargs
        }
        request = self.create_request("tools/call", params)
        self.logger.info(f"Calling tool: {tool_name}")
        # This would be implemented with actual transport (stdio, HTTP, etc.)
        return request.to_json()
    
    async def list_tools(self) -> List[Dict[str, Any]]:
        """List available tools from server"""
        request = self.create_request("tools/list")
        self.logger.info("Listing available tools")
        # This would be implemented with actual transport
        return request.to_json()


# ==================== Exception Handling ====================

class MCPError(Exception):
    """Base MCP exception"""
    def __init__(self, code: int, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


class MCPToolNotFound(MCPError):
    def __init__(self, tool_name: str):
        super().__init__(-32601, f"Tool not found: {tool_name}")


class MCPInvalidParams(MCPError):
    def __init__(self, message: str):
        super().__init__(-32602, message)


class MCPInternalError(MCPError):
    def __init__(self, message: str):
        super().__init__(-32603, message)


# ==================== Advanced MCP Utilities ====================

class AsyncToolWrapper:
    """Wraps async/sync functions as MCP-compatible tools"""
    
    def __init__(self, func: Callable, name: str):
        self.func = func
        self.name = name
        self.is_async = asyncio.iscoroutinefunction(func)
    
    async def ainvoke(self, input_data: Dict[str, Any]) -> Any:
        """Async invoke the wrapped function"""
        try:
            if self.is_async:
                return await self.func(input_data)
            else:
                return self.func(input_data)
        except Exception as e:
            logging.error(f"Error in tool '{self.name}': {str(e)}", exc_info=True)
            raise


def create_mcp_tool_wrapper(func: Callable, tool_name: str = None) -> AsyncToolWrapper:
    """Create MCP-compatible tool wrapper from async function"""
    name = tool_name or func.__name__
    return AsyncToolWrapper(func, name)


# ==================== RunnableLambda Drop-in Replacement ====================

class AsyncStep:
    """
    Native async-callable replacement for LangChain's RunnableLambda.

    Usage (identical call-site to RunnableLambda):
        def my_step():
            async def fn(state):
                ...
                return state
            return AsyncStep(fn)   # was: return RunnableLambda(fn)

        step = my_step()
        state = await step.ainvoke(state)  # same call signature
    """

    def __init__(self, func: Callable):
        self.func = func
        self.is_async = asyncio.iscoroutinefunction(func)

    async def ainvoke(self, input_data: Any) -> Any:
        """Async invoke — mirrors RunnableLambda.ainvoke"""
        try:
            if self.is_async:
                return await self.func(input_data)
            else:
                loop = asyncio.get_event_loop()
                return await loop.run_in_executor(None, self.func, input_data)
        except Exception as e:
            logging.error(f"Error in AsyncStep: {e}", exc_info=True)
            raise

    def __call__(self, *args, **kwargs):
        """Synchronous call — delegates to ainvoke via asyncio.run"""
        return asyncio.run(self.ainvoke(*args, **kwargs))


# Alias so files can do:  from app.case360_._mcp_base import RunnableLambda
RunnableLambda = AsyncStep


# ==================== MCP Exception Replacements ====================

class ToolCallError(Exception):
    """
    Native replacement for langchain_core.tools.base.ToolException.
    Raised when an MCP tool call fails.
    """
    pass

# Alias so files can do:  from app.case360_._mcp_base import ToolException
ToolException = ToolCallError


# ==================== MCP Session Manager ====================

class MCPSessionManager:
    """Manages MCP client sessions across the application"""
    
    def __init__(self):
        self.sessions: Dict[str, ClientSession] = {}
        self.tools_cache: Dict[str, List[Any]] = {}
        self.logger = logging.getLogger("MCPSessionManager")
    
    async def create_session(
        self,
        session_name: str,
        server_params: StdioServerParameters
    ) -> Optional[ClientSession]:
        """Create and initialize an MCP session"""
        try:
            read, write = await stdio_client(server_params).__aenter__()
            session = ClientSession(read, write)
            await session.initialize()
            
            self.sessions[session_name] = session
            self.logger.info(f"Created MCP session: {session_name}")
            return session
        except Exception as e:
            self.logger.error(f"Failed to create session '{session_name}': {str(e)}", exc_info=True)
            return None
    
    async def load_tools_for_session(
        self,
        session_name: str
    ) -> Optional[List[Any]]:
        """Load tools for a session using native MCP (no langchain adapters)"""
        session = self.sessions.get(session_name)
        if not session:
            self.logger.warning(f"Session '{session_name}' not found")
            return None
        
        try:
            # Native MCP: list tools then wrap each as MCPToolCaller
            result = await session.list_tools()
            raw_tools = result.tools if hasattr(result, 'tools') else []
            tools = [MCPToolCaller(session, t.name) for t in raw_tools]
            self.tools_cache[session_name] = tools
            self.logger.info(f"Loaded {len(tools)} tools for session '{session_name}'")
            return tools
        except Exception as e:
            self.logger.error(f"Failed to load tools for session '{session_name}': {str(e)}", exc_info=True)
            return None
    
    def get_tool(self, session_name: str, tool_name: str) -> Optional[Any]:
        """Get a specific tool"""
        tools = self.tools_cache.get(session_name, [])
        for tool in tools:
            if tool.name == tool_name:
                return tool
        return None
    
    async def cleanup(self) -> None:
        """Close all sessions"""
        for session_name, session in self.sessions.items():
            try:
                await session.close()
                self.logger.info(f"Closed session: {session_name}")
            except Exception as e:
                self.logger.error(f"Error closing session '{session_name}': {str(e)}")
        
        self.sessions.clear()
        self.tools_cache.clear()


# Global session manager
_session_manager: Optional[MCPSessionManager] = None


def get_mcp_session_manager() -> MCPSessionManager:
    """Get or create global MCP session manager"""
    global _session_manager
    if _session_manager is None:
        _session_manager = MCPSessionManager()
    return _session_manager


# ==================== Tool Registry ====================

class GlobalToolRegistry:
    """Global registry for all MCP tools in the application"""
    
    def __init__(self):
        self.tools: Dict[str, Dict[str, Any]] = {}
        self.logger = logging.getLogger("GlobalToolRegistry")
    
    def register_tool(
        self,
        tool_name: str,
        tool: Any,
        category: str = "default",
        description: str = ""
    ) -> None:
        """Register a tool globally"""
        self.tools[tool_name] = {
            "tool": tool,
            "category": category,
            "description": description
        }
        self.logger.info(f"Registered tool: {tool_name} (category: {category})")
    
    def get_tool(self, tool_name: str) -> Optional[Any]:
        """Get a tool by name"""
        if tool_name in self.tools:
            return self.tools[tool_name]["tool"]
        return None
    
    def list_tools(self, category: str = None) -> List[str]:
        """List all tools, optionally filtered by category"""
        if category:
            return [
                name for name, info in self.tools.items()
                if info["category"] == category
            ]
        return list(self.tools.keys())
    
    def get_summary(self) -> Dict[str, Any]:
        """Get registry summary"""
        categories = {}
        for tool_name, info in self.tools.items():
            cat = info["category"]
            if cat not in categories:
                categories[cat] = []
            categories[cat].append(tool_name)
        
        return {
            "total_tools": len(self.tools),
            "categories": categories
        }


# Global registry
_global_registry = GlobalToolRegistry()


def get_global_tool_registry() -> GlobalToolRegistry:
    """Get global tool registry"""
    return _global_registry


# ==================== Native MCP Tool Loading ====================

async def load_mcp_tool_definitions(session: ClientSession) -> List[Dict[str, Any]]:
    """
    Load available tool definitions from MCP server using native ClientSession.
    
    This is the native MCP way - no langchain adapters needed!
    
    Args:
        session: MCP ClientSession connected to a server
    
    Returns:
        List of tool definitions with metadata
    """
    try:
        result = await session.list_tools()
        tools = result.tools if hasattr(result, 'tools') else []
        logging.info(f"Loaded {len(tools)} tools from MCP server")
        return tools
    except Exception as e:
        logging.error(f"Failed to load tools: {str(e)}", exc_info=True)
        raise


class MCPToolCaller:
    """
    Wrapper to call MCP tools using native ClientSession.
    Provides a consistent async interface similar to langchain adapters.
    """
    
    def __init__(self, session: ClientSession, tool_name: str):
        self.session = session
        self.tool_name = tool_name
        self.name = tool_name
    
    async def ainvoke(self, input_data: Dict[str, Any]) -> Any:
        """
        Invoke the MCP tool with the given arguments.
        
        Args:
            input_data: Dictionary of arguments to pass to the tool
        
        Returns:
                    Tool result (concatenated text from all content blocks) or error message string
        """
        try:
            logging.debug(f"Invoking tool '{self.tool_name}' with input: {input_data}")
            result = await self.session.call_tool(
                name=self.tool_name,
                arguments=input_data
            )
            
            # Extract text content from result - handle all content blocks
            if hasattr(result, 'content') and result.content:
                blocks = [b.text for b in result.content if hasattr(b, 'text') and b.text]

                if len(blocks) == 1:
                    # Single block — return as-is (most common case)
                    return blocks[0]

                if len(blocks) > 1:
                    # Multiple blocks — each is a separate JSON object from a multi-row
                    # Oracle/DB response. Wrap into a JSON array so callers get valid JSON.
                    objects = []
                    for blk in blocks:
                        try:
                            objects.append(json.loads(blk))
                        except json.JSONDecodeError:
                            objects.append(blk)
                    merged = json.dumps(objects)
                    logging.debug(f"Tool '{self.tool_name}' merged {len(blocks)} blocks into JSON array len={len(merged)}")
                    return merged
            
            # No content blocks or no text found - return empty string (not raw result object)
            logging.debug(f"Tool '{self.tool_name}' returned no text content")
            return ""
        except Exception as e:
            error_msg = f"Error executing tool '{self.tool_name}': {str(e)}"
            logging.error(error_msg, exc_info=True)
            # Return error as string instead of raising - this prevents TaskGroup wrapping
            return error_msg


async def load_mcp_tools(session: ClientSession) -> List[Any]:
    """
    Get wrapped MCP tools ready for invocation.
    Delegates to _mcp_tools.load_mcp_tools — single source of truth.
    """
    from app.case360_._mcp_tools import load_mcp_tools as _load
    return await _load(session)


class ManagedMCPConnection:
    """
    Context manager for robust MCP server connections.
    Handles server startup failures and connection cleanup.
    """
    
    def __init__(self, server_params: StdioServerParameters, timeout: float = 10.0):
        self.server_params = server_params
        self.timeout = timeout
        self.read = None
        self.write = None
        self.session = None
        self._stdio_context = None
        self._session_context = None
        logging.info(f"Initializing MCP connection to {server_params.command} {server_params.args}")
    
    async def __aenter__(self):
        try:
            # Create stdio_client context manager
            self._stdio_context = stdio_client(self.server_params)
            self.read, self.write = await self._stdio_context.__aenter__()
            logging.info(f"stdio_client established")
            
            # Create ClientSession context manager
            self._session_context = ClientSession(self.read, self.write)
            self.session = await self._session_context.__aenter__()
            logging.info(f"ClientSession created")
            
            # Initialize with timeout
            try:
                await asyncio.wait_for(self.session.initialize(), timeout=self.timeout)
                logging.info(f"ClientSession initialized successfully")
            except asyncio.TimeoutError:
                logging.error(f"Timeout waiting for server initialization")
                await self._session_context.__aexit__(None, None, None)
                await self._stdio_context.__aexit__(None, None, None)
                raise RuntimeError(f"Server initialization timeout after {self.timeout}s")
            
            return self.session
            
        except Exception as e:
            logging.error(f"Failed to connect to MCP server: {str(e)}", exc_info=True)
            # Clean up any partial connections
            if self._session_context:
                try:
                    await self._session_context.__aexit__(None, None, None)
                except Exception as cleanup_err:
                    logging.warning(f"Error cleaning up session context: {cleanup_err}")
            if self._stdio_context:
                try:
                    await self._stdio_context.__aexit__(None, None, None)
                except Exception as cleanup_err:
                    logging.warning(f"Error cleaning up stdio context: {cleanup_err}")
            raise
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Clean up MCP connection"""
        errors = []
        
        # Close session first
        if self._session_context:
            try:
                await self._session_context.__aexit__(exc_type, exc_val, exc_tb)
            except Exception as e:
                logging.warning(f"Error closing ClientSession: {e}")
                errors.append(e)
        
        # Then close stdio
        if self._stdio_context:
            try:
                await self._stdio_context.__aexit__(exc_type, exc_val, exc_tb)
            except Exception as e:
                logging.warning(f"Error closing stdio_client: {e}")
                errors.append(e)
        
        if errors:
            logging.warning(f"Cleanup completed with {len(errors)} warning(s)")
        
        # Suppress cleanup errors unless they're the original exception
        return exc_type is None


async def connect_mcp_server(server_params: StdioServerParameters, timeout: float = 10.0) -> ManagedMCPConnection:
    """
    Create a robust MCP connection.
    
    Args:
        server_params: StdioServerParameters for the server
        timeout: Timeout for server initialization in seconds
    
    Returns:
        ManagedMCPConnection context manager
    """
    return ManagedMCPConnection(server_params, timeout)


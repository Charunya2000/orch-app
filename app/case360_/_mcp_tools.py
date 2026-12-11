"""
_mcp_tools.py
=============
Zero-dependency MCP tool loader.

Importable by BOTH:
  - FastAPI process  (via _mcp_base.py)
  - Subprocess MCP servers (_eligibility.py, _billing.py, etc.)

No app.* imports — only stdlib + mcp package.
"""

import json


async def load_mcp_tools(session):
    """
    Load tools from an MCP ClientSession and return callable wrappers.

    Each returned tool has:
        tool.name       -> str
        tool.ainvoke(dict) -> str  (always valid JSON or plain text)

    Multi-row Oracle results: FastMCP serialises each row as a separate
    content block.  Joining them with '' produces invalid JSON like
    {row1}{row2}.  This helper detects that and wraps them into a proper
    JSON array [row1, row2, ...] so callers always receive valid JSON.
    """
    result = await session.list_tools()
    tools = result.tools if hasattr(result, "tools") else []

    class _MCPTool:
        def __init__(self, s, name):
            self.session = s
            self.name = name

        async def ainvoke(self, args: dict) -> str:
            r = await self.session.call_tool(self.name, arguments=args)

            if not (hasattr(r, "content") and r.content):
                return ""

            blocks = [b.text for b in r.content if hasattr(b, "text") and b.text]

            if not blocks:
                return ""

            if len(blocks) == 1:
                # Single block — return as-is (string, JSON object, JSON array…)
                return blocks[0]

            # Multiple blocks — FastMCP split a multi-row result into one block
            # per row.  Parse each block and re-wrap as a JSON array.
            objects = []
            for blk in blocks:
                try:
                    objects.append(json.loads(blk))
                except json.JSONDecodeError:
                    objects.append(blk)          # keep raw string if not JSON
            return json.dumps(objects)

    return [_MCPTool(session, t.name) for t in tools]

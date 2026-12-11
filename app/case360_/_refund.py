import os
from typing import List, Optional, TypedDict, Union
import sys

# Ensure project root is on sys.path when running as a subprocess
_base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _base_dir not in sys.path:
    sys.path.insert(0, _base_dir)

sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

from mcp import ClientSession, StdioServerParameters
from mcp.server.fastmcp import FastMCP
from mcp.client.stdio import stdio_client

from app.case360_._mcp_tools import load_mcp_tools


class RunnableLambda:
    """Lightweight RunnableLambda replacement"""
    def __init__(self, func): self.func = func
    async def ainvoke(self, state):
        import asyncio
        if asyncio.iscoroutinefunction(self.func): return await self.func(state)
        return self.func(state)


import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr  # Keep MCP stdio logs off stdout
)

from app.case360_._llm import invoke_llm, HumanMessage, AIMessage, SystemMessage

mcp = FastMCP("refund")

from app.config import Config
global_config = Config()


# Update server parameters with environment variables
def create_server_params(script_path):
    env = os.environ.copy()
    env["PYTHONPATH"] = base_dir
    python_cmd = env.get("PYTHON_EXECUTABLE") or sys.executable or "python3"
    
    return StdioServerParameters(
        command=python_cmd,
        args=[script_path],
        env=env 
    )

# Verify script paths exist before creating server parameters
base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
server_path = os.path.join(base_dir,"app/case360_/workflow_server.py")
server_params = create_server_params(server_path)


class ComplexState(TypedDict, total=False):
    count: int
    refund_json: Optional[str]
    member_found: Optional[bool]
    member_mrn: Optional[str]
    region_code: Optional[str]
    messages: List[Union[HumanMessage, AIMessage]]  
    session_id: str
    nuid: str              
    teamName: str 
    assistantName: str

def extract_member_mrn_region(mrn, region_code):
    async def fn(state: ComplexState):
        state["member_mrn"] = mrn
        state["region_code"] = region_code
        return state
    return RunnableLambda(fn)


def get_refund_data(tool):
    async def fn(state: ComplexState):
        mrn_number = state.get("member_mrn", "")
        region_code = state.get("region_code", "")
        result = await tool.ainvoke({"mrn": mrn_number, "region": region_code})
        state["refund_json"] = result
        return state
    return RunnableLambda(fn)


def extract_refund_data():
    async def fn(state: ComplexState):
        refund_data = state.get("refund_json", "")

        if refund_data == None or refund_data == [] or refund_data == "" or refund_data == "[]":
            state["messages"] = f"No refund data found in the database"
        else:
            prompt = f"""
        Please extract the following details from the provided 'Member Refund Data':

        - Was a refund issued?
        - Refund amount
        - Refund request date
        - Refund approval/processed date
        - Refund status
        - Refund source

        Format your response as a clear, concise, and friendly summary under the heading **'Refund Information'**, appropriate for a third-party consultant.

        Guidelines:
        - Do not make assumptions or guess any missing fields. If a data field is missing, clearly state that it does not exist.
        - If no refund information is available in the data, simply respond:
        **"No refund exists for this member."**
        - If the MRN is set to `None`, `PARSE_ERROR`, `Invalid`, or an empty string, respond with:
        **"Please provide a valid MRN to retrieve refund details."**
        - Respond in raw markdown format. Do not enclose the response in quotes or braces.

        Indicate at the end that this information was retrieved from the ORMB Database.

        Do not include any extra or unrelated information.

        Member Refund Data:
        {refund_data}
    """.strip()
            messages = [
                SystemMessage(content=prompt),
                HumanMessage(content="Summarize refund information.")
            ]

            llm_text = await invoke_llm(
                messages,
                model="gpt-4o-aisvc",
                temperature=0.3,
                max_tokens=16000,
                nuid=state.get("nuid", ""),
                teamName=state.get("teamName", ""),
                assistantName=state.get("assistantName", "Insight360"),
                event="case360_refund",
                sessionId=state.get("session_id", "")
            )
            state["messages"] = llm_text.strip()

        return state
    return RunnableLambda(fn)


async def refund_workflow(nuid: str, 
                          teamName: str,
                          sessionId: str,
                          assistantName: str,
                          query_text: str, 
                          mrn: str, 
                          region_code: str) -> str:
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await load_mcp_tools(session)
            refund_tool = next(t for t in tools if t.name == "refund_data")
            
            # === Initialize state ===
            state: ComplexState = {
                "count": 1,
                "messages": [HumanMessage(content=query_text)],
                "member_mrn": mrn,
                "region_code": region_code,
                "refund_json": None,
                "member_found": None,
                "session_id": sessionId,
                "nuid": nuid,
                "teamName": teamName,
                "assistantName": assistantName or "Insight360"
            }

            logging.info("Starting Refund workflow execution...")

            # Extract member info
            step1_fn = extract_member_mrn_region(mrn, region_code)
            state = await step1_fn.ainvoke(state)

            # Fetch refund data
            step2_fn = get_refund_data(refund_tool)
            state = await step2_fn.ainvoke(state)

            # Extract refund data with LLM
            step3_fn = extract_refund_data()
            state = await step3_fn.ainvoke(state)

            logging.info("Final refund workflow result obtained")
            return state["messages"]
        

@mcp.tool()
async def refund_workflow_tool(nuid: str, 
                            teamName: str, 
                            sessionId: str, 
                            assistantName: str,
                            query: str,
                            mrn: str, 
                            region_code: str) -> str:
    """
    MCP tool wrapping refund workflow.

    Args:
        nuid (str): user id
        query (str): user question text

    Returns:
        str: final refund info message
    """
    return await refund_workflow(nuid, teamName, sessionId, assistantName, query, mrn, region_code)

if __name__ == "__main__":
    logging.info("Starting MCP Server for Refund...")
    mcp.run(transport="stdio")

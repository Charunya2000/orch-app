import os
import sys
from typing import List, Optional, TypedDict, Union

# Ensure project root is on sys.path when running as a subprocess
_base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _base_dir not in sys.path:
    sys.path.insert(0, _base_dir)

from app.case360_._mcp_tools import load_mcp_tools


class RunnableLambda:
    """Lightweight RunnableLambda replacement"""
    def __init__(self, func): self.func = func
    async def ainvoke(self, state):
        import asyncio
        if asyncio.iscoroutinefunction(self.func): return await self.func(state)
        return self.func(state)

from app.case360_._llm import HumanMessage, SystemMessage, AIMessage
import sys
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr  # Keep MCP stdio logs off stdout
)

from mcp import ClientSession, StdioServerParameters
from mcp.server.fastmcp import FastMCP
from mcp.client.stdio import stdio_client
mcp = FastMCP("premium")

from app.case360_._llm import invoke_llm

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
    premium_json: Optional[str]
    premium_source: Optional[str]
    member_found: Optional[bool]
    member_mrn: Optional[str]
    member_rmrn: Optional[str]
    region_code: Optional[str]
    exchange_type: Optional[str]
    messages: List[Union[HumanMessage, AIMessage]]  
    session_id: str
    nuid: str                 
    teamName: str 
    assistantName: str


def extract_member_mrn_region(mrn, rmrn, region_code):
    async def fn(state: ComplexState):
        state["member_mrn"] = mrn
        state["member_rmrn"] = rmrn
        state["region_code"] = region_code
        return state
    return RunnableLambda(fn)



# def get_premium_data(httptool, sqltool):
#     async def fn(state: ComplexState):
#         result = await httptool.ainvoke({
#             "mrn": state.get("member_rmrn", ""),
#             "region": state.get("region_code", "")
#         })

#         try:
#             premium_data = json.loads(result) if isinstance(result, str) else result
#         except json.JSONDecodeError as e:
#             logging.error(f"Error parsing premium_tool result: {e}")
#             state["premium_json"] = await sqltool.ainvoke({"mrn": state.get("member_rmrn", ""), "region_code": state.get("region_code", "")})
#             state["premium_source"] = "sql"
#             return state

#         premiums = premium_data.get("Cm-GetMemberPersonMonthlyPremiumDetailService")

#         if not premiums:
#             logging.warning("No premium data received from API or response format is invalid.")
#             state["premium_json"] = await sqltool.ainvoke({"mrn": state.get("member_rmrn", ""), "region_code": state.get("region_code", "")})
#             state["premium_source"] = "sql"
#             return state

#         has_acctlevelpremium = any("cvgPremInfoList" in p for p in premiums)
#         if not has_acctlevelpremium:
#             logging.warning("Missing 'cvgPremInfoList' in all API records — falling back to SQL.")
#             state["premium_json"] = await sqltool.ainvoke({"mrn": state.get("member_rmrn", ""), "region_code": state.get("region_code", "")})
#             state["premium_source"] = "sql"
#             return state

#         state["premium_json"] = premiums
#         state["premium_source"] = "api"
#         return state
#     return RunnableLambda(fn)

def get_premium_data(httptool, sqltool, ca_indoff_tool=None):
    async def fn(state: ComplexState):
        """Pull premium data from SQL. Uses CA Off-Exchange tool for NCR/SCR off-exchange members."""
        mrn = state.get("member_mrn", "")
        rmrn = state.get("member_rmrn", "")
        region = state.get("region_code", "")
        exchange_type = state.get("exchange_type", "on_exchange")

        try:
            if exchange_type == "off_exchange" and ca_indoff_tool is not None:
                logging.info("[PREMIUM] Off-Exchange member — invoking fallback_sql_for_premium_ca_indoff")
                premium_data = await ca_indoff_tool.ainvoke({"rmrn": rmrn})
                state["premium_json"] = premium_data
                state["premium_source"] = "sql"
            else:
                logging.info(f"[PREMIUM] Invoking fallback_sql_for_premium")
                premium_data = await sqltool.ainvoke({"mrn": mrn, "region_code": region})
                state["premium_json"] = premium_data
                state["premium_source"] = "sql"
        except Exception as e:
            logging.error(f"Error retrieving premium data from SQL: {e}")
            state["premium_json"] = None
            state["premium_source"] = "sql_error"

        return state

    return RunnableLambda(fn)




def extract_premium_data():
    async def fn(state: ComplexState):
        premium_data = state.get("premium_json", "")
        premium_source = state.get("premium_source", "unknown")

        user_id = state.get("nuid", "")
        teamName = state.get("teamName", "")
        sessionId = state.get("session_id", "")
        assistantName = state.get("assistantName", "")

        if not premium_data or premium_data == "[]" or premium_data is None:
            state["messages"] = f"_No premium data found in the database._"
            return state

        prompt_api = f"""
        You are provided member premium data.

        For each **coverage period**, do the following:

        1. Extract and display each item in the `preAmtCatList`:
            - **Coverage Start Date**: `startDate`
            - **Coverage End Date**: `endDate`
            - **Category**: 'premAmtCat'
            - **Monthly Premium Amount**: 'amount'

        2. Present all category-level premiums in a **Markdown table** with the following **exact column headers**:  
        `| Coverage Start Date | Coverage End Date | Category | Monthly Premium |`

        3. After the table for each coverage period, show the **Net Monthly Premium** (sum of all `amount` values for that period) in the following format:  
        `**Net Monthly Premium: $X,XXX.XX**`  
        - Use currency formatting **only if all values are numeric**.
        - Ensure this line comes immediately after the table for that period.

        ---

        ### Output Rules

        - Start the output **directly** with the first Markdown table or `No premium data available.` — no headings or introductions.
        - If no premium data is available, return **exactly**:  
        `No premium data available.`
        - Do **not** add explanations, notes, or styling — just the tables and net total lines.
        - If any value is missing, leave the cell blank.
        - For all premium amounts, always include a dollar sign with the amount. 

        ---

        **Member Premium Data**:
        {premium_data}
        """.strip()

        prompt_sql = f"""
        You are provided premium data fetched directly from a SQL database.

        Each row represents a premium record for a member's coverage. For each unique coverage period (based on start and end date), group the rows and:

        1. Display all records in a **Markdown table** with columns:  
        `| Coverage ID | Coverage Start Date | Coverage End Date | Gross Premium | Federal Subsidy (APTC) | State Subsidy | Tribal Subsidy | Net Premium`

        Rules:
        - Always include the Coverage ID column as the first column.
        - Use currency formatting (commas and two decimal places) only for numeric values.
        - Always include a dollar sign ($) with the premium and subsidy amounts.
        - If any fields are missing, leave them blank.
        - Start output with the first table or `No premium data available.` and nothing else.
        - Do **not** explain or style anything — just the tables.

        Data:
        {premium_data}
        """

        if premium_source == "sql":
            selected_prompt = prompt_sql 
        elif premium_source == "api":
            selected_prompt = prompt_api
        else:
            logging.warning("No premium data retrieved!")
            selected_prompt = "Return: No premium data found"

        messages = [
            SystemMessage(content=selected_prompt),
            HumanMessage(content="Get member premium information.")
        ]

        # Invoke LLM and store output
        llm_text = await invoke_llm(
            messages,
            model="gpt-4o-aisvc",
            temperature=0.3,
            max_tokens=16000,
            nuid=user_id,
            teamName=teamName,
            assistantName=assistantName,
            event="case360_premium",
            sessionId=sessionId
        )
        state["messages"] = llm_text.strip()

        logging.info("Premium workflow tool returning premium details to router.")
        return state
    return RunnableLambda(fn)


# async def premium_workflow(nuid: str, query_text: str, mrn: str, rmrn: str, region_code: str, premium_json: bool) -> str:
#     async with stdio_client(server_params) as (read, write):
#         async with ClientSession(read, write) as session:
#             await session.initialize()

#             tools = await load_mcp_tools(session)
#             premium_tool = next(t for t in tools if t.name == "premium_data")
#             premium_sql_tool = next(t for t in tools if t.name == "fallback_sql_for_premium")

#             config = {"configurable": {"user_id": nuid}}
#             input_msgs = {
#                 "count": 1,
#                 "messages": [HumanMessage(content="Retrieve premium data")]
#             }

#             logging.info("Starting Premium Graph execution...")

#             builder = StateGraph(ComplexState)
#             builder.add_node("extract_member_mrn_region", extract_member_mrn_region(mrn, rmrn, region_code))
#             builder.add_node("fetch_premium", get_premium_data(premium_tool, premium_sql_tool))
#             builder.add_node("extract_premium_data", extract_premium_data())

#             builder.add_edge(START, "extract_member_mrn_region")
#             builder.add_edge("extract_member_mrn_region", "fetch_premium") 
#             builder.add_edge("fetch_premium", "extract_premium_data") 


#             agent = builder.compile()           
#             result = await agent.ainvoke(input_msgs, config)

#             return result["messages"]

async def premium_workflow(nuid: str, 
                           teamName: str,
                           sessionId: str,
                           assistantName: str,
                           query_text: str, 
                           mrn: str, rmrn: str, 
                           region_code: str, 
                           premium_json: bool,
                           exchange_type: str = "on_exchange") -> str:
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await load_mcp_tools(session)
            premium_tool = next(t for t in tools if t.name == "premium_data")
            premium_sql_tool = next(t for t in tools if t.name == "fallback_sql_for_premium")
            premium_sql_ca_indoff_tool = next(t for t in tools if t.name == "fallback_sql_for_premium_ca_indoff")
            
            # === Instead of StateGraph, use direct function calls ===
            state = {
                "count": 1,
                "messages": [HumanMessage(content="Retrieve premium data")],
                "member_mrn": mrn,
                "member_rmrn": rmrn,
                "region_code": region_code,
                "exchange_type": exchange_type,
                "premium_json": None,
                "premium_source": None,
                "nuid": nuid,                
                "teamName": teamName,       
                "session_id": sessionId,
                "assistantName": assistantName or "Insight360"
            }

            logging.info(f"Starting Premium workflow execution... exchange_type={exchange_type}")

            # Extract member info
            extract_fn = extract_member_mrn_region(mrn, rmrn, region_code)
            state = await extract_fn.ainvoke(state)
            # Fetch premium data (routes to CA indoff tool if off_exchange)
            fetch_fn = get_premium_data(premium_tool, premium_sql_tool, ca_indoff_tool=premium_sql_ca_indoff_tool)
            state = await fetch_fn.ainvoke(state)

            # Extract and format premium data
            extract_fn = extract_premium_data()
            state = await extract_fn.ainvoke(state)
            
            return state["messages"]
        

@mcp.tool()
async def premium_workflow_tool(nuid: str, 
                                teamName: str, 
                                sessionId: str,
                                assistantName: str,
                                query: str, 
                                mrn: str, 
                                rmrn: str, 
                                region_code: str, 
                                premium_json: bool,
                                exchange_type: str = "on_exchange") -> str:
    """
    MCP tool wrapping premium workflow.

    Args:
        nuid (str): user id
        query (str): user question text
        exchange_type (str): "off_exchange" for CA NCR/SCR off-exchange members,
                             "on_exchange" (default) for all others

    Returns:
        str: final premium info message
    """
    logging.info(f"Premium workflow started — exchange_type={exchange_type}")
    try:
        return await premium_workflow(
            nuid,
            teamName,
            sessionId,
            assistantName,
            query,
            mrn,
            rmrn,
            region_code,
            premium_json,
            exchange_type,
        )
    except Exception as e:
        logging.error("[PREMIUM_TOOL] premium_workflow_tool failed: %s: %s", type(e).__name__, str(e))
        if hasattr(e, "exceptions"):
            for idx, sub_exc in enumerate(getattr(e, "exceptions", []), start=1):
                logging.error(
                    "[PREMIUM_TOOL] sub-exception %s: %s: %s",
                    idx,
                    type(sub_exc).__name__,
                    str(sub_exc),
                )
        return f"[ERROR] Premium workflow failed: {type(e).__name__}: {str(e)}"

if __name__ == "__main__":
    logging.info("Starting MCP Server for premium...")
    mcp.run(transport="stdio")
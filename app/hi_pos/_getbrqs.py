import logging
import os
import sys

# Add the project root to Python path
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

logging.basicConfig(filename="mcp_debug.log", level=logging.DEBUG)

from langchain.schema import (
    HumanMessage,
    AIMessage
)
from typing import List, Optional, TypedDict, Union

from langgraph.graph import StateGraph, START, END
from langchain_openai import AzureChatOpenAI
from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient
from langchain_core.runnables import RunnableLambda

from typing import List, Dict, Optional, Union
from pydantic import BaseModel

from mcp.server.fastmcp import FastMCP
mcp = FastMCP("getbrqlist")

from app.config import Config
global_config = Config()

search_key = global_config.SEARCH_KEY
search_endpoint = global_config.SEARCH_ENDPOINT

embedding_model_name = global_config.DEPLOYMENT_NAME_EMBED
#excel_index = "hipos-002"
excel_index = "hipos-excel-001"


llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    openai_api_type="azure",
    temperature=0.3
)

class RequirementResponse(BaseModel):
    response: Optional[str] = None



def find_pptx_files(document_list):
    """
    Extract all PowerPoint files (.pptx extension) from a list of documents.
    
    Args:
        document_list (list): List of document filenames
        
    Returns:
        list: List containing only the .pptx files
    """
    pptx_files = []
    
    for document in document_list:
        # Check if document is a string and has .pptx extension
        if isinstance(document, str) and document.lower().endswith('.pptx'):
            pptx_files.append(document)
    
    return pptx_files

def find_xlsx_files(document_list):
    """
    Extract all PowerPoint files (.pptx extension) from a list of documents.
    
    Args:
        document_list (list): List of document filenames
        
    Returns:
        list: List containing only the .pptx files
    """
    xlsx_files = []
    
    for document in document_list:
        # Check if document is a string and has .pptx extension
        if isinstance(document, str) and document.lower().endswith('.xlsx'):
            xlsx_files.append(document)
    
    return xlsx_files



class ComplexState(TypedDict, total=False):
    count: int
    brqlist: Optional[str]
    smartnote_id: Optional[str]
    document_list: Optional[list]
    messages: List[Union[HumanMessage, AIMessage]]  
    session_id: str

def load_state(smartnote_id, documents):
    async def fn(state: ComplexState):
        state["smartnote_id"] = smartnote_id
        state["document_list"] = documents
        return state
    return RunnableLambda(fn)


def search_brq_list():
    async def fn(state: ComplexState):
        smartnote_id = state.get("smartnote_id", "")
        document_list = state.get("document_list", "")

        filter_query = f"smartnote_id eq '{smartnote_id}' and has_it_impact eq 'True'"

        logging.debug(f"Using filter query: {filter_query}")

        print("FIND EXLS DOCUMENT in BRQ: ", find_xlsx_files(document_list))

        credential = AzureKeyCredential(search_key)
        search_client = SearchClient(endpoint=search_endpoint, index_name=excel_index, credential=credential)
        results = search_client.search(search_text="*", filter=filter_query, top=400)

        logging.debug(f"Results obtained: {results}")

        brqs = []
        for result in results:
            doc_name = result.get("document")
            logging.debug(f"DOCUMENT NAME: {doc_name}")
            if not document_list or doc_name in document_list:
                brq = result.get("brq")
                logging.debug(f"BRQ Received: {brq}")
                if brq:
                    brqs.append(brq)
                    logging.debug(f"BRQ NUM FOR THIS DOC: {brq}")

        if brqs:
            response = f"BRQs with IT Impact for documents in '{document_list}': {', '.join(brqs)}"
        else:
            response = f"No BRQs with IT Impact found for documents in '{document_list}'."

        state["messages"] = [AIMessage(content=response)]
        return state

    return RunnableLambda(fn)


async def getbrqlist_workflow(query_text: str, smartnote_id: str, documents: list) -> str:
    input_msgs = {
        "count": 1,
        "messages": [HumanMessage(content=query_text)]
    }

    builder = StateGraph(ComplexState)
    builder.add_node("load_state", load_state(smartnote_id, documents))
    builder.add_node("search_brq_list", search_brq_list())

    builder.add_edge(START, "load_state")
    builder.add_edge("load_state", "search_brq_list")
    builder.add_edge("search_brq_list", END)

    agent = builder.compile()
    result = await agent.ainvoke(input_msgs)

    return result["messages"]
        

# @mcp.tool()
# async def getbrqlist_tool(query: str, smartnote_id: str, documents: list) -> str:
#     """
#     MCP tool wrapping BRQ List workflow.

#     Args:
#         nuid (str): user id
#         smartnote_id (str): smartnote_id

#     Returns:
#         str: final list of impacted BRQs 
#     """
#     return await getbrqlist_workflow(query, smartnote_id, documents)

@mcp.tool()
async def getbrqlist_tool(query: str, smartnote_id: str, documents: list) -> str:
    """
    MCP tool wrapping BRQ List workflow.

    Args:
        query (str): user query
        smartnote_id (str): smartnote_id
        documents (list): list of document names

    Returns:
        str: final list of impacted BRQs 
    """
    messages = await getbrqlist_workflow(query, smartnote_id, documents)

    if isinstance(messages, list):
        return " ".join(m.content for m in messages if hasattr(m, "content"))
    elif hasattr(messages, "content"):
        return messages.content
    else:
        return str(messages)


if __name__ == "__main__":
    print("Starting MCP Server for Retrieving the list of impacted BRQs...")
    mcp.run(transport="stdio")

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
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings
from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient
from langchain_core.runnables import RunnableLambda

from langchain.docstore.document import Document

from typing import List, Dict, Optional, Union
from pydantic import BaseModel

from app.hi_pos.utils import save_to_blob, load_from_blob

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("userstory")

from app.config import Config
global_config = Config()

search_key = global_config.SEARCH_KEY
search_endpoint = global_config.SEARCH_ENDPOINT

embedding_model_name = global_config.DEPLOYMENT_NAME_EMBED


excel_index = "hipos-excel-001" # "hipos-002"

#index_name = "hipos-excel-001"
index_name_pptx = "hipos-pptx-001"

llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    openai_api_type="azure",
    temperature=0.3
)



index_name = "hipos-excel-001"
index_name_pptx = "hipos-pptx-001"



# Embeddings model
embeddings = AzureOpenAIEmbeddings(
    model=global_config.DEPLOYMENT_NAME_EMBED,
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    openai_api_version=global_config.AZURE_OPENAI_API_VERSION, 
)


def debug_print(message):
    """Print to stderr for debugging"""
    print(f"MCP_DEBUG: {message}", file=sys.stderr, flush=True)
    sys.stderr.flush()


async def retrieve_documents(query: str, file_name: str, smartnote_id: str, brq_num: str, top_k = 3) -> List[Document]:
    """
    Retrieve docs: RAG 
    """
    filter_query = f"smartnote_id eq '{smartnote_id}' and document eq '{file_name}'"
    query_embedding = embeddings.embed_query(query)
    credential = AzureKeyCredential(search_key)
    search_client = SearchClient(endpoint=search_endpoint, index_name=index_name_pptx, credential=credential)
    vector_query = {
        "kind" : "vector",
        "vector": query_embedding,
        "fields": "content_vector", 
        "k": top_k,
    }
    results = search_client.search(
        search_text=brq_num,  
        filter=filter_query,
        vector_queries=[vector_query]
    )
    docs = []
    for result in results:
        docs.append({"slide": result.get("slide"), "content": result.get("content")})

    return docs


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


class RequirementResponse(BaseModel):
    response: Optional[str] = None



class ComplexState(TypedDict, total=False):
    count: int
    nuid: Optional[str]
    userquery: Optional[str]
    brqnum: Optional[str]
    brqcontent: Optional[str]
    smartnote_id: Optional[str]
    document_list: Optional[list]
    messages: List[Union[HumanMessage, AIMessage]]  


def load_state(nuid, query, smartnote_id, documents):
    async def fn(state: ComplexState):
        state["userquery"] = query
        state["nuid"] = nuid
        state["smartnote_id"] = smartnote_id
        state["document_list"] = documents
        return state
    return RunnableLambda(fn)


def extract_brq_num_from_query():
    async def fn(state: ComplexState):
        query = state.get("userquery", "")
        user_id = state.get("nuid", "")
        extract_brq_prompt = f"""Please extract BRQ number from the user query and return as plain text. 
        User query: {query}

        Only return the number. Do not include extra text, characters or whitespaces. Do not enclose in single or double quotes.
        """
        llm_response = await llm.ainvoke(extract_brq_prompt)
        selected_brq = llm_response.content.strip()

        state["brqnum"] = selected_brq
        save_to_blob(user_id, selected_brq, blob_prefix="hipos/selected_brq")
        
        return state

    return RunnableLambda(fn)


def generate_story(include_pptx=True):
    async def fn(state: ComplexState):
        smartnote_id = state.get("smartnote_id", "")
        document_list = state.get("document_list", "")
        brq_num = state.get("brqnum", "")
        query = state.get("userquery", "")
        brq_content = None

        debug_print(f"BRQ NUMBER: {brq_num}")
        filter_query = f"smartnote_id eq '{smartnote_id}' and brq eq '{brq_num}'"

        logging.debug(f"Using filter query: {filter_query}")


        credential = AzureKeyCredential(search_key)
        search_client = SearchClient(endpoint=search_endpoint, index_name=excel_index, credential=credential)
        results = search_client.search(search_text="*", filter=filter_query, top=1)

        #slide_content = await retrieve_documents(query='', smartnote_id=smartnote_id, file_name=find_pptx_files(document_list)[0])

        logging.debug(f"Results obtained: {results}")

        #debug_print(document_list)

        for result in results:
            doc_name = result.get("document")
            #debug_print(doc_name)
            logging.debug(f"DOCUMENT NAME: {doc_name}")
            if not document_list or doc_name in document_list:
                brq_content = result.get("content")
                logging.debug(f"BRQ Content Received: {brq_content}")
                
  

        if brq_content:
            # GET PPTX MATCH 
            slide_content = ''
            file_name_pptxs=find_pptx_files(document_list)
            if file_name_pptxs and include_pptx:
                file_name_pptx = file_name_pptxs[0]
                slide_content = await retrieve_documents(query=brq_content, smartnote_id=smartnote_id, brq_num=brq_num, file_name=file_name_pptx)

            user_story_prompt = f"""Generate a user story based on the following Business Requirement (BRQ) content:
            BRQ Content (PRIMARY SOURCE of INFORMATION):
            {brq_content}

            SLIDE Content: 
            {slide_content}
            Important: The BRQ content is the primary source of information. Only use the slide content as supplementary context (optional, empty if pptx document not provided) if it aligns with the BRQ. If the slide content contradicts the BRQ, prioritize the BRQ content.
            

            Ensure that the user story aligns with the intent and context of the following user query:
            User Query:
            {query}
            The output should clearly reflect the functionality or goal described in the BRQ, tailored to satisfy the user's request.
            """

            logging.debug(f"USER STORY PROMPT: {user_story_prompt}")
            llm_response = await llm.ainvoke(user_story_prompt)
            user_story = llm_response.content.strip()
            logging.debug(f"USER STORY: {user_story}")

        else:
            user_story = f"No data found for the BRQ {brq_num} in the following documents: '{document_list}'."

        state["messages"] = [AIMessage(content=user_story)]
        return state

    return RunnableLambda(fn)


async def generate_user_story(nuid: str, query_text: str, smartnote_id: str, documents: list) -> str:
    input_msgs = {
        "count": 1,
        "messages": [HumanMessage(content=query_text)]
    }

    builder = StateGraph(ComplexState)
    builder.add_node("load_state", load_state(nuid, query_text, smartnote_id, documents))
    builder.add_node("extract_brq_num_from_query", extract_brq_num_from_query())
    builder.add_node("generate_story", generate_story())

    builder.add_edge(START, "load_state")
    builder.add_edge("load_state", "extract_brq_num_from_query")
    builder.add_edge("extract_brq_num_from_query", "generate_story"),
    builder.add_edge("generate_story", END),

    agent = builder.compile()
    result = await agent.ainvoke(input_msgs)

    return result["messages"]
        

@mcp.tool()
async def user_story_tool(nuid: str, query: str, smartnote_id: str, documents: list) -> str:
    """
    MCP tool wrapping user story workflow.

    Args:
        nuid (str): user id
        smartnote_id (str): smartnote_id

    Returns:
        str: user story 
    """
    result = await generate_user_story(nuid, query, smartnote_id, documents)

    if isinstance(result, list):
        return " ".join(m.content for m in result if hasattr(m, "content"))
    elif hasattr(result, "content"):
        return result.content
    else:
        return str(result)
    

if __name__ == "__main__":
    print("Starting MCP Server for Generating User Story...")
    mcp.run(transport="stdio")

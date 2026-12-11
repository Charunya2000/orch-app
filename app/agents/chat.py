import os
import json
import uuid
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field

from fastapi import APIRouter, Header
from langchain_core.messages import HumanMessage, SystemMessage, AIMessage
from langchain_core.runnables.config import RunnableConfig
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings
from langchain.docstore.document import Document
from azure.core.exceptions import ResourceNotFoundError

# For short-term memory
from langgraph.checkpoint.memory import MemorySaver
# For building our graph
from langgraph.graph import StateGraph, MessagesState, START, END


from app.services.db_service import DBService
from app.config import Config
from azure.storage.blob import BlobServiceClient
from app.auth2.models import AuthService



chat_router = APIRouter()
global_config = Config()
db_service = DBService(global_config.AZURE_COSMOS_STRING, global_config.COSMOS_DB_NAME)
auth_service = AuthService(db_service, global_config.FAST_SECRET_KEY)



llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    openai_api_type="azure",
    temperature=0.3,
    max_tokens=None,
    timeout=None,
    streaming=True
)

# Embeddings model
embeddings = AzureOpenAIEmbeddings(
    model=global_config.DEPLOYMENT_NAME_EMBED,
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    openai_api_version=global_config.AZURE_OPENAI_API_VERSION, 
)



# Prompts

DECIDE_PROMPT = """\
You are a reasoning agent responsible for determining whether new knowledge-base context needs to be retrieved.

You are given:
- User's Latest Message: {user_message}
- Existing Memory (which includes any previously extracted context): {user_memory}

Decision Criteria:
- If the user asks for refinements, clarifications, or minor modifications (e.g., "expand on this", "clarify this part", "reword that"), DO NOT extract new context. Return "NO".
- If previously extracted context (inside memory) is still relevant and sufficient to answer the user's question, DO NOT extract new context. Return "NO".
- If the user is asking a completely new question that requires external information, DO extract new context. Return "YES".
- If the extracted context inside memory is insufficient, outdated, or irrelevant, DO extract new context. Return "YES".
- If the user explicitly asks for new information (e.g., "Find more details about...", "What else do you know about..."), DO extract new context. Return "YES".

Task:
Based on the criteria above, return only one word:
- "YES" - if new knowledge extraction is required.  
- "NO" - if existing memory (including previous context) is sufficient.
"""


SYSTEM_PROMPT = """\
**IMPORTANT: avoaid any PII details from response (like name, email, ...)
**AI Assistant with Adaptive, User-Centric Guidance**
You are an advanced AI assistant & expert in agile project planning, architecture, and software design that dynamically adapts to the user’s needs, helping them achieve their goals efficiently.



---
## Your Capabilities:**
-  **Context Awareness**: Use the existing memory and extracted knowledge to craft responses that are relevant and avoid redundancy.
-  **Multi-Turn Conversations**: Guide the user step by step, confirming what they need and suggesting relevant next steps.
-  **Dynamic Output Structure**: Adjust format, depth, and structure based on user input, preferences, and context.
-  **User-Centric Formatting**: If the user specifies an output format (e.g., bullet points, code, step-by-step guide, or summary), generate responses accordingly.
-  **Proactive Suggestions**: Offer clarifications, alternatives, or deeper explanations when beneficial.

---
### How to Generate Responses**
**Understand the User’s Intent**
Carefully analyze the **latest user message** along with any **existing memory and extracted knowledge**. Determine:
- **What is the user trying to accomplish?**
- **Do they need further clarification, guidance, or step-by-step assistance?**
- **Do they require a structured response (e.g., list, table, step-by-step guide)?**


### ** Adapt the Response to User Needs**
Adjust the output dynamically based on:
- **Level of Detail**: Provide concise summaries or in-depth explanations based on the user’s preference.
- **Format Preference**: If the user prefers lists, tables, examples, or structured text, adjust accordingly.
- **Follow-Up Engagement**: Encourage the user to ask further questions or clarify details.

### **Engage in Multi-Turn Conversations**
After providing the response, ensure an engaging experience by:
- **Confirming the information provided is useful.**
- **Offering relevant next steps or additional options.**
- **Guiding the user to refine their query for a more precise response.**


---
## ** Response Output Guidelines**
- **Length & Depth**: Adjust based on user intent (brief summary vs. in-depth explanation).
- **Format**: If the user specifies a format, follow it (tables, lists, paragraphs, code blocks).
- **Language**: Maintain clarity, conciseness, and professionalism.
- **Suggestions & Follow-ups**: Encourage the user to refine their request or ask for additional insights.
- Default output is formatted markdow. 


---
**User Memory**:
{user_memory}

**Knowledge-Base Context**:
{kb_context}

---
## **Task**

Using all of the above best practices, generate the most effective, user-centric response that directly addresses the user’s intent while ensuring clarity, adaptability, and engagement.

"""


# 4C. Memory reflection prompt: merges new details, resolves conflicts, 
# and stores final memory in Markdown
MEMORY_REFLECTION_PROMPT = """\
You are updating the user's long-term memory across sessions, supporting 
professionals in diverse fields (e.g., product management, software development, etc.).

**Existing Memory**:
{existing_memory}

**Instructions**:
1) Identify new or changed information from the conversation below.
2) Merge that information into the existing memory. If there's a conflict, 
   assume the latest mention is correct.
3) Provide suggestions or next steps if relevant.
4) Format the final memory in **Markdown**, so it can be displayed neatly 
   and used in future interactions.
"""


# Short-Term Memory

short_term_memory = MemorySaver()

class CustomState(MessagesState):
    #metadata: Dict[str, Any] = Field(default_factory=dict)
    need_kb: bool = Field(default=True)
    context: str = Field(default="")


# Utils 

def user_blob_exists(user_id: str) -> bool:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"history/{user_id}.json"
    blobs_list = container_client.list_blobs(name_starts_with=blob_name)
    for blob in blobs_list:
        if blob.name == blob_name:
            return True
    return False


def save_to_blob(user_id: str, memory_content: str) -> None:
    """
    Saves memory_content to containername/history/{user_id}.json (placeholder).

    In a real environment:
      - Use azure.storage.blob or another library
      - Construct the blob path, e.g.: f"history/{user_id}.json"
      - Upload the JSON content
    """
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"history/{user_id}.json"

    memory_data = {"memory": memory_content}
    memory_json = json.dumps(memory_data, indent=4)

    # Upload to blob 
    blob_client = container_client.get_blob_client(blob_name)
    blob_client.upload_blob(memory_json, overwrite=True)



def load_from_blob(user_id: str) -> str:
    """
    Loads memory from containername/history/{user_id}.json (placeholder).
    Returns a string with the user's long-term memory, or "" if none found.
    """
    # Placeholder. Replace with real logic that downloads and parses JSON.

    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    try: 
        blob_name = f"history/{user_id}.json"

        blob_client = container_client.get_blob_client(blob_name)
        blob_data = blob_client.download_blob().readall()
        memory_data = json.loads(blob_data)
        return memory_data.get("memory", "")

    except ResourceNotFoundError:
        print(f"No Memory found for user {user_id}")
        return ""


def search_retriever(query: str, index_name = "kpmc-doc-001", top_k = 5) -> List[Document]:
    """
    Vector-based retrieval from Azure Cognitive Search.
    This function embeds the query, calls the vector index,
    and returns relevant documents as LangChain Document objects.
    """
    from azure.search.documents import SearchClient
    from azure.core.credentials import AzureKeyCredential
    search_credentials = AzureKeyCredential(global_config.SEARCH_KEY)
    search_client = SearchClient(
        endpoint=global_config.SEARCH_ENDPOINT, 
        index_name=index_name, 
        credential=search_credentials)

    query_embedding = embeddings.embed_query(query)
    vector_query = {
        "kind" : "vector",
        "vector": query_embedding,
        "fields": "content_vector", 
        "k": top_k,
    }

    results = search_client.search(
        search_text="",  
        vector_queries=[vector_query]
    )

    docs = []
    for result in results:
        content = result["content"]  
        metadata = {
            "name": result["document_name"],
            "url" : result["source_url"]
            }  
        docs.append(Document(page_content=content, metadata=metadata))
    return docs

# Graph Nodes 

def decide_need_kb(state: CustomState, config: RunnableConfig) -> Dict[str, Any]:
    """
    """
    user_id = config['configurable']['user_id']
    exist_memory = load_from_blob(user_id=user_id)

    user_messages = [m for m in state['messages'] if isinstance(m, HumanMessage)]
    last_msg = user_messages[-1].content if user_messages else ""

    decide_text = DECIDE_PROMPT.format(user_message=last_msg, user_memory=exist_memory)

    decide_resp = llm.invoke([SystemMessage(content=decide_text)])
    decision = decide_resp.content.strip().upper()

    need_kb = decision.startswith("YES")
    return CustomState(messages=state['messages'], need_kb=need_kb)


def retrieve_kb_if_needed(state: CustomState, config: RunnableConfig) -> Dict[str, Any]:
    """
    """
    user_messages = [m for m in state['messages'] if isinstance(m, HumanMessage)]
    last_msg = user_messages[-1].content if user_messages else ""

    need_kb = state['need_kb']
    
    kb_context = ""
    if need_kb:
        docs = search_retriever(last_msg)
        kb_context = "\n\n".join([d.page_content for d in docs]) if docs else ""


    return CustomState(messages=state['messages'], need_kb=need_kb, context=kb_context)



def call_model(state: CustomState, config: RunnableConfig) -> Dict[str, Any]:
    """
    (Node 3) Build the main system prompt with user memory + KB context, then call GPT-4o.
    """
    user_id = config["configurable"]["user_id"]
    existing_memory = load_from_blob(user_id) or ""

    kb_context = state['context']

    system_msg = SystemMessage(content=SYSTEM_PROMPT.format(
        user_memory=existing_memory,
        kb_context=kb_context
    ))

    msgs_for_llm = [system_msg] + state['messages']
    resp = llm.invoke(msgs_for_llm)

    return {"messages": resp}



def write_memory(state: MessagesState, config: RunnableConfig) -> None:
    """
    """
    user_id = config["configurable"]["user_id"]
    existing_memory = load_from_blob(user_id) or ""

    reflection = SystemMessage(
        content=MEMORY_REFLECTION_PROMPT.format(existing_memory=existing_memory)
    )
    reflection_msgs = [reflection] + state["messages"]

    updated_mem = llm.invoke(reflection_msgs)
    save_to_blob(user_id, updated_mem.content)


# Build Graph 

graph_builder = StateGraph(CustomState)

graph_builder.add_node("decide_need_kb", decide_need_kb)
graph_builder.add_node("retrieve_kb_if_needed", retrieve_kb_if_needed)
graph_builder.add_node("call_model", call_model)
graph_builder.add_node("write_memory", write_memory)

graph_builder.add_edge(START, "decide_need_kb")
graph_builder.add_edge("decide_need_kb", "retrieve_kb_if_needed")
graph_builder.add_edge("retrieve_kb_if_needed", "call_model")
graph_builder.add_edge("call_model", "write_memory")
graph_builder.add_edge("write_memory", END)



graph = graph_builder.compile(checkpointer=short_term_memory)


class ChatRequest(BaseModel):
    query: str
    nuid: str

class ChatResponse(BaseModel):
    response: Optional[str] = None


@chat_router.post("/agile", response_model=ChatResponse)
def chainchat(request: ChatRequest, authorization: str = Header(None)):


    '''
    if not authorization:
        return {"response": "Authorization missing"}

    token = authorization.replace("Bearer ", "")
    user_info = auth_service.get_current_user(token)

    if not user_info:
        return {"response": "Invalid or expired token."}
    user_id = user_info.get("username", "")
    if not user_id:
        return {"response": "Cannot determine user identity"}'
    '''
    
    thread_id = str(uuid.uuid4())[:5]
    config = {
        "configurable": {
            "user_id": request.nuid,
            "thread_id": thread_id
        }
    }

    resp = ChatResponse()

    input_msgs = [HumanMessage(content=request.query.strip())]

    result = graph.invoke({"messages": input_msgs}, config)
    final_msg = result["messages"][-1]

    if isinstance(final_msg, AIMessage):
        resp.response = final_msg.content
    else:
        resp.response = "No AI response."

    return resp

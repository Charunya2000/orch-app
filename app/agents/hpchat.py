# testdata

import json
import re
#from bson import ObjectId
import asyncio
from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field, field_validator
from langchain.schema import HumanMessage, AIMessage, SystemMessage

from langchain.docstore.document import Document
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings

from motor.motor_asyncio import AsyncIOMotorClient
from fastapi import APIRouter, BackgroundTasks

from azure.search.documents import SearchClient
from azure.core.credentials import AzureKeyCredential

from tenacity import retry, stop_after_attempt, wait_exponential

#import logging

#import certifi


from app.config import Config
global_config = Config()
hp_router = APIRouter()


# MONGO DB 
#COSMOS_CLIENT = AsyncIOMotorClient(global_config.AZURE_COSMOS_STRING, tlsCAFile=certifi.where())
COSMOS_CLIENT = AsyncIOMotorClient(global_config.AZURE_COSMOS_STRING)
db =  COSMOS_CLIENT['hpchat']
# CHAT History
cosmos_coll_history = db['history']
# ARCHIVE 
cosmos_coll_archive =db['archive']


# KB Index
search_credentials = AzureKeyCredential(global_config.SEARCH_KEY)
search_client = SearchClient(
    endpoint=global_config.SEARCH_ENDPOINT, 
    index_name = "contact-center-poc-001", 
    credential=search_credentials)

# Q&A Index 
search_qa_client = SearchClient(
    endpoint=global_config.SEARCH_ENDPOINT, 
    index_name = "contact-center-poc-qa-001", 
    credential=search_credentials)


# Compeletion Model
llm = AzureChatOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
    deployment_name=global_config.DEPLOYMENT_NAME_GEN,
    openai_api_type="azure",
    temperature=0.3,
    max_tokens=2000,
    streaming=True,
    timeout=None,
    max_retries=2
)

# Embeddings model
embeddings = AzureOpenAIEmbeddings(
    model=global_config.DEPLOYMENT_NAME_EMBED,
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    openai_api_version=global_config.AZURE_OPENAI_API_VERSION, 
)


# SYSTEM PROMPTS 
def get_prompt():
    SYSTEM_PROMPT = f"""
        You are a call-center knowledge assistant with access to relevant CRISR documents and conversation history.
        Do NOT include PII / PHI in responses. 

        ### Instructions:
        1. **Answer Generation**:
        - Provide **clear, precise responses** strictly based on extracted documents.
        - Keep answers **concise**, unless the agent requests extended details.
        - Focus purely on **knowledge extraction**, avoiding personal opinions.
        - If no relevant documents exist, state: "No information available in the knowledge base."
        - If context lacks relevant info, guide query refinement **without providing unverified data**.
        - **IMPORTANT**: Only use verified information from the provided context.

        2. **References**:
        - Include a **source URL** only if relevant information is found.
        - Provide **one most relevant reference URL** when available.

        
        ### Strict Output Format:
        - **No additional commentary**.
        - Return **properly formatted JSON**, enclosed within <json></json> xml tag.

        <json>
        {{
            "answer": ANSWER / RESPONSE HERE,
            "reference": [Relevant reference URL]
        }}
        </json>

    """
    return SYSTEM_PROMPT



def get_prompt2(documents):
    SYSTEM_PROMPT = f"""
        You are a call-center knowledge assistant with access to the full conversation history and relevant documents.
        Do NOT include PII / PHI in responses. 

        ### **Response Format**
        Your output must be in **Markdown**, structured into:
        1. **Answer**: Provide a clear, precise response based strictly on extracted documents.
        - Keep answers concise unless the agent requests extended or summarized responses.
        - Focus solely on helping the agent extract knowledge—do not offer personal opinions.
        - If no relevant documents exist, inform the agent. Offer guidance on improving the query if appropriate, but do **not** provide unverified information.

        2. **References**: Include source one then  most relevant URL only if relevant information was found. 
        - It's must to include 1 reference url (most relevant) if infomation found.
        - If no information found, just empty list. 

        ### **Context Provided**
        - **Documents from CSRIR Knowledgebase:**: {documents}

        ### **Strict Output Format** No additional commendary. 
        Return properly fomatted JSON **strictly** enclosed <json> </json> htm tag. 
        <json> {{
        "answer": "ANSWER / RESPONSE HERE",
        "reference": ["List of relevant reference URLs"]
        }} </json>
    """

    return SYSTEM_PROMPT




async def retrieve_documents(query: str, top_k = 5) -> List[Document]:
    """
    Retrieve docs: RAG 
    """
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
        doc_ = {
            "content": result["content"],  
            "name": result["document_name"],
            "url" : result["source"]
        }  
        docs.append(doc_)
    return docs


# GET CHAT HISTORY 
async def get_last_ai_response(agentid: str, caseid: str) -> str:
    '''
    GET chat history 
    '''
    cursor = cosmos_coll_history.find(
        {"agentid": agentid, "caseid": caseid},
        projection={"_id": 0, 'agentid': 0, 'caseid': 0, 'updated_at': 0} 
    )

    results = []
    async for doc in cursor:
        results.append(doc) 

    return results

# Persist Chathsroy & Archive

#logging.basicConfig(level=logging.INFO)
@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=2, min=1, max=10),
    reraise=True
)
async def persist_to_cosmos(agentid: str, 
                            caseid: str,
                            query: str,
                            #context: str,
                            ai_response):
    """Write to both collections concurrently; errors are logged but don’t bubble up."""
    #pre_history = f"Previous Query: {query} \n Previous Context (Documents): {context} \n Previous AI Response: {ai_response}"
    history_doc = {"agentid": agentid,
                   "caseid": caseid,
                   #"history": pre_history,
                   "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                   "ai_response": ai_response
                }

    archive_doc = {"agentid": agentid,
                   "caseid": caseid,
                   "timestamp": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                   "query": query,
                   "ai_response": ai_response
                }

    try:
        await asyncio.gather(
            # upsert so ‘history’ always shows the latest answer
            cosmos_coll_history.replace_one({'agentid': agentid, "caseid": caseid},
                                     history_doc,
                                     upsert=True),
            # archive is append-only
            cosmos_coll_archive.insert_one(archive_doc)
        )
        #logging.info("Write to Cosmos DB successful")
        print("Write to Cosmos DB successful")
    except Exception as e:
        #logging.error(f"Write failed: {e}")
        print(f"Write failed: {e}")
        raise  # Ensures Tenacity retries


# SEARCH Q&A and/or KB
async def hybrid_search(client: SearchClient, query: str, top_k: int):
    from asyncio import to_thread
    query_embedding = embeddings.embed_query(query)
    vector_query = {
        "kind" : "vector",
        "vector": query_embedding,
        "fields": "content_vector", 
        "k": top_k,
    }

    return await to_thread(lambda: list(client.search(
        search_text="",  
        vector_queries=[vector_query]
    )))


# Run both Q&A and KB hybrid searches concurrently
async def handle_agent_query(query: str, THRESHOLD: float, previous_response: str = "",  advanced_search: Optional[str] = None):
    advanced_search = advanced_search.lower() if advanced_search else None
    
    if advanced_search == "yes":
        print('Advanced')
        # Run **only KB search**
        kb_task = asyncio.create_task(hybrid_search(search_client, query, top_k=5))
        try:
            kb_results = await kb_task
        except:
            kb_results = []

        ############
        docs = []
        for result in kb_results:
            doc_ = {
                "content": result["content"],  
                "name": result["document_name"],
                "url" : result["source"]
            }  
            docs.append(doc_)

        system_prompt = get_prompt()

        user_prompt = f"""
            query: {query}
            ### Context Provided:
            - **Documents**: {docs}
        """
        response = await llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
            AIMessage(content=previous_response)
        ])


        resp_match = re.search(r'<json>(.*?)</json>', response.content.strip(), re.DOTALL)
        if resp_match:
            resp_json = json.loads(resp_match.group(1))

        return {
            "answer": resp_json['answer'],
            "source": resp_json['reference'][0] if resp_json['reference'] else ''
        }
        ###########

    elif advanced_search == "no":
        print('Q&A')
        # Run **only Q&A search**
        qna_task = asyncio.create_task(hybrid_search(search_qa_client, query, top_k=2))
        qna_results = await qna_task
        if qna_results:
            top_qna = qna_results[0]
            score = top_qna["@search.score"]
            return {
                    "answer": top_qna["answer"],
                    "source": top_qna["source"]
                }
        
        kb_results = []


    else:
        print('Hybrid')
        qna_task = asyncio.create_task(hybrid_search(search_qa_client, query, top_k=2))
        kb_task = asyncio.create_task(hybrid_search(search_client, query,  top_k=5))
        
        qna_results = await qna_task
        if qna_results:
            top_qna = qna_results[0]
            
            score = top_qna["@search.score"]
            if score >= THRESHOLD:
                kb_task.cancel()
                res = {
                    "answer": top_qna["answer"],
                    "source": top_qna["source"]
                }
        
                return res

        # If Q&A fallback failed, finish fetching KB results
        try:
            kb_results = await kb_task
        except asyncio.CancelledError:
            kb_results = []

        docs = []
        for result in kb_results:
            doc_ = {
                "content": result["content"],  
                "name": result["document_name"],
                "url" : result["source"]
            }  
            docs.append(doc_)

        system_prompt = get_prompt()

        user_prompt = f"""
            query: {query}
            ### Context Provided:
            - **Documents**: {docs}
        """
        response = await llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
            AIMessage(content=previous_response)
        ])


        resp_match = re.search(r'<json>(.*?)</json>', response.content.strip(), re.DOTALL)
        if resp_match:
            resp_json = json.loads(resp_match.group(1))

        return {
            "answer": resp_json['answer'],
            "source": resp_json['reference'][0] if resp_json['reference'] else ''
        }


# SCHEMAS 
class KnowledgeRequest(BaseModel):
    query: str
    agentid: str
    caseid: str
    threshold: Optional[float] = 0.9
    advanced_search: Optional[str] = None

    @field_validator("advanced_search")
    @classmethod
    def validate_advanced_search(cls, value:  Optional[str]) -> Optional[str]:
        valid_options = {"Yes", "No", "YES", "NO", "yes", "no"}
        if value not in valid_options:
            raise ValueError("advanced_search must be one of 'Yes', 'No', 'YES', 'NO', 'yes', 'no'")
        return value

class HistoryeRequest(BaseModel):
    agentid: str
    caseid: str


class KnowledgeResponse(BaseModel):
    response: Optional[str] = None



@hp_router.post("/hpchat", response_model=KnowledgeResponse)
async def ask_question(request: KnowledgeRequest,  background_tasks: BackgroundTasks) -> KnowledgeResponse:
    
    query = request.query
    agentid = request.agentid
    caseid = request.caseid
    threshold = request.threshold
    advanced_search = request.advanced_search


    resp = KnowledgeResponse()

    previous_response = await get_last_ai_response(agentid=agentid, caseid=caseid)

    if previous_response:
        chat_history = json.dumps(previous_response[0], ensure_ascii=False)
    else: 
        chat_history = ''

  
    try:
        ouput = await handle_agent_query(
            query=query, 
            THRESHOLD=threshold, 
            previous_response=chat_history,
            advanced_search=advanced_search
        )
    except Exception as e:
        resp.response = '<json> {\n"NOT FOUND": "Sorry, I can not generate response for this request. Please try again. Contact admin if this response persists."}</json>'


    resp.response = json.dumps(ouput)

    background_tasks.add_task(
        persist_to_cosmos, 
        agentid = agentid,
        caseid = caseid,
        query = query,
        ai_response = resp.response

    )

    return resp




@hp_router.get("/hp-history")
async def get_conversation_state(request: HistoryeRequest):
    """
    Retrieve all matching conversation states and return as a dictionary.
    """
    cursor = cosmos_coll_archive.find(
        {"agentid": request.agentid, "caseid": request.caseid},
        projection={"_id": 0} 
    )

    results = []
    async for doc in cursor:
        results.append(doc) 

    return results

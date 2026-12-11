# testdata

import json
import re
import requests
from typing import List, Dict, Optional
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from app.services.db_service import DBService
from app.auth2.models import AuthService
from app.config import Config

from azure.storage.blob import BlobServiceClient

from langchain.schema import (
    BaseMessage,
    HumanMessage,
    AIMessage,
    SystemMessage
)
from langchain.docstore.document import Document
from langchain.prompts import PromptTemplate
from langchain.chains.llm import LLMChain
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings

testdata_router = APIRouter()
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
)

# Embeddings model
embeddings = AzureOpenAIEmbeddings(
    model=global_config.DEPLOYMENT_NAME_EMBED,
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    openai_api_version=global_config.AZURE_OPENAI_API_VERSION, 
)
#  Classification Prompts

test_data_intent_template_newuser = PromptTemplate(
    input_variables=["query"],
    template=(
        "You are a classifier that determines how a user wants to generate test data from the text below.\n"
        "Since this user has NO prior conversation to refine, your possible outcomes are ONLY:\n"
        "1. The user clearly provided instructions and acceptance criteria\n"
        "2. The user provided a Jira ID or key\n"
        "3. The user provided insufficient or ambiguous info\n\n"
        "Respond with exactly one number: 1, 2, or 3 (no extra text).\n\n"
        "User query:\n"
        "\"{query}\""
    )
)

test_data_intent_template_existinguser = PromptTemplate(
    input_variables=["query"],
    template=(
        "You are a classifier that determines how a user wants to generate test data from the text below.\n"
        "Since this user HAS prior conversation, your possible outcomes are:\n"
        "1. The user clearly provided instructions and acceptance criteria\n"
        "2. The user provided a Jira ID or key\n"
        "3. The user provided insufficient or ambiguous info\n"
        "4. The user wants to refine previous output. User might ask refinment in various ways. For example, add more deatils, expand section..., remove somthing... Very IMPORTANT to understand user intention to refine (don't label such request as ambigous)\n\n"
        "Respond with exactly one number: 1, 2, 3, or 4 (no extra text).\n\n"
        "User query:\n"
        "\"{query}\""
    )
)

# rewriting & extracting acceptance criteria from user text

test_data_rewrite_template = PromptTemplate(
    input_variables=["query"],
    template=(
        "Rewrite the following user instructions to be more concise and clear, without changing meaning.\n\n"
        "User instructions:\n{query}\n\n"
        "Output the rewritten instructions only, with no extra text."
    )
)

test_data_extract_query_template = PromptTemplate(
    input_variables=["rewritten_instructions"],
    template=(
        "From the text below, extract the **essential** acceptance criteria or test data needs.\n"
        "If it's too long, summarize the crucial points. Output only that crucial text.\n\n"
        "{rewritten_instructions}\n"
    )
)

jira_key_extraction_template = PromptTemplate(
    input_variables=["user_query"],
    template=(
        "You are a parser that extracts a JIRA issue key from the text below.\n"
        "A valid JIRA key might look like 'ABC-123' or something similar.\n\n"
        "If you find no valid key, respond with 'NONE'.\n\n"
        "User text:\n"
        "{user_query}"
    )
)


#  Test Data Generation Templates (Option1 / Option2)

test_data_generation_template_opt1 = PromptTemplate(
    input_variables=["user_query", "search_context"],
    template=(
        "You are an expert at generating comprehensive **CSV / tables** test data.\n\n"
        "User's direct instructions:\n{user_query}\n\n"
        "Relevant context from knowledge base:\n{search_context}\n\n"
        "Combine both to produce thorough test data scenarios in CSV / tables. "
        "Generate only the data in requested formatt. No extra commentary. For example, if CSV, you should include only the data (table)"
    )
)

test_data_generation_template_opt2 = PromptTemplate(
    input_variables=["jira_text", "search_context"],
    template=(
        "You are an expert at generating comprehensive **Markdown** test data.\n\n"
        "JIRA details:\n{jira_text}\n\n"
        "Relevant context from knowledge base:\n{search_context}\n\n"
        "Combine these details to produce thorough test data scenarios in Markdown. "
        "Use headings, bullet points, or tables as needed. No extra commentary."
    )
)


#  Refinement Template
refine_test_data_template = PromptTemplate(
    input_variables=["previous_output", "new_request"],
    template=(
        "Below is previously generated test data in Markdown:\n"
        "{previous_output}\n\n"
        "Now the user has new or updated instructions:\n"
        "{new_request}\n\n"
        "Refine or update the original test data, in **Markdown** format, "
        "incorporating the new instructions. Keep relevant original details."
    )
)


#  Constants / Messages

INSUFFICIENT_INFO_MSG = (
    "It seems we don’t have enough information to generate test data. "
    "Please provide more details or a valid Jira ID."
)

# Document Handlers 


# JIRA 
def get_jira_data(jira_key: str) -> Dict:

    url = f'{global_config.JIRA_BASE_URL}/search'
    headers = {
        "Authorization": f"Bearer {global_config.JIRA_TOKEN}",
        "Accept": "application/json",
        "Content-Type": "application/json" 
    }
    payload = json.dumps( {
        "fields": [
            "summary",
            "issuetype",
            "description",
            "customfield_10332",    
            "customfield_36400",    
            "key",
            "status",
            "labels",
            "customfield_10101",   
            "created",  
            "updated",  
            "customfield_13900",    
            "issuelinks",
            "customfield_10114",    
        ],
        "jql": f'key = "{jira_key}"',
        "maxResults": 5
        } )
    
    
    jira_response = requests.request(
    "POST",
    url,
    data=payload,
    headers=headers
    )

    issue_response = jira_response.json()["issues"][0]["fields"]
    issue_response["issuelinks"]
    issue_response = {
        "key" : jira_key,
        "type" : issue_response["issuetype"]["name"],
        "status" : issue_response["status"]["name"] if issue_response["status"] else "",
        "label" : "|".join(issue_response["labels"]),
        "epic_link" : issue_response["customfield_10101"] if issue_response["customfield_10101"]  else "",
        "parent_link" : issue_response["customfield_10114"] if issue_response["customfield_10114"] else "",
        "created_date" : issue_response["created"],
        "updated_date" : issue_response["updated"],
        "value_stream" : issue_response['customfield_13900'][0]["value"] if issue_response['customfield_13900'] else "",
        "program_increment" : issue_response['customfield_36400']["value"] if issue_response['customfield_36400'] else "",
        "summary" : issue_response['summary'],
        "acceptance_criteria" : issue_response['customfield_10332'],
        "description" : issue_response["description"]
    }
    return issue_response



# Search 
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



# Blob 

def user_blob_exists(user_id: str) -> bool:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"history/{user_id}.json"
    blobs_list = container_client.list_blobs(name_starts_with=blob_name)
    for blob in blobs_list:
        if blob.name == blob_name:
            return True
    return False

# Load from memory 
def load_user_from_blob(user_id: str):
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"history/{user_id}.json"
    blob_client = container_client.get_blob_client(blob_name)

    blob_data = blob_client.download_blob().readall()
    history_dict = json.loads(blob_data)

    msgs = []
    for m in history_dict.get("messages", []):
        sender = m["sender"]
        content = m["content"]
        if sender == "human":
            msgs.append(HumanMessage(content=content))
        elif sender == "ai":
            msgs.append(AIMessage(content=content))
        else:
            msgs.append(SystemMessage(content=content))

    original_query = history_dict.get("query", "")
    return (msgs, original_query)


# Save to memory 
def save_user_to_blob(user_id: str, query: str, messages: List[BaseMessage]):
    data = []
    for m in messages:
        role = "human"
        if isinstance(m, AIMessage):
            role = "ai"
        elif isinstance(m, SystemMessage):
            role = "system"
        data.append({"sender": role, "content": m.content})

    user_history = {
        "_id": user_id,
        "query": query,
        "messages": data
    }
    json_data = json.dumps(user_history, indent=4)

    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"history/{user_id}.json"
    blob_client = container_client.get_blob_client(blob_name)
    blob_client.upload_blob(json_data, overwrite=True)



#  Schemas 
class TestDataRequest(BaseModel):
    query: str

class TestDataResponse(BaseModel):
    option: int
    original_query: str
    response: Optional[str] = None



#  Endpoint
@testdata_router.post("/testdata", response_model=TestDataResponse)
def test_data_chat_endpoint(request: TestDataRequest, authorization: str = Header(None)):
    """
      - Option 1 => direct instructions
      - Option 2 => JIRA-based
      - Option 3 => insufficient
      - Option 4 => refine
    """
    
    if not authorization:
        return {"response": "Authorization missing"}

    token = authorization.replace("Bearer ", "")
    user_info = auth_service.get_current_user(token)
    if not user_info:
        return {"response": "Invalid or expired token."}
    user_id = user_info.get("username", "")
    if not user_id:
        return {"response": "Cannot determine user identity"}
    user_query = request.query.strip()

    
    # Check if known user 
    user_known = user_blob_exists(user_id)

    # Classification
    if user_known:
        chain = LLMChain(llm=llm, prompt=test_data_intent_template_existinguser)
    else:
        chain = LLMChain(llm=llm, prompt=test_data_intent_template_newuser)


    classification = str(chain.invoke({"query": user_query})['text'])


    if user_known and classification not in ["1","2","3","4"]:
        classification = "3"
    elif not user_known and classification not in ["1","2","3"]:
        classification = "3"

    resp = TestDataResponse(option=int(classification), original_query=user_query)

    messages: List[BaseMessage] = []

    if user_known:
        # load existing conversation
        msgs, _ = load_user_from_blob(user_id)
        messages_ = msgs

    if classification == "1":
        rewrite_chain = LLMChain(llm=llm, prompt=test_data_rewrite_template)
        rewritten_text = rewrite_chain.invoke({"query": user_query})#.strip()
        rewritten_text = rewritten_text['text']

        extract_chain = LLMChain(llm=llm, prompt=test_data_extract_query_template)
        short_query = extract_chain.run({"rewritten_instructions": rewritten_text}).strip()
        #resp.search_query = short_query

        docs = search_retriever(short_query)
        # Concat them into one big string for the next prompt
        search_context = "\n\n".join([d.page_content for d in docs]) if docs else ""

        gen_chain = LLMChain(llm=llm, prompt=test_data_generation_template_opt1)
        final_markdown = gen_chain.run({
            "user_query": short_query,
            "search_context": search_context
        }).strip()

        resp.response = final_markdown

        # update memory
        messages.append(HumanMessage(content=user_query))
        messages.append(AIMessage(content=final_markdown))
        # save memory to blob
        save_user_to_blob(user_id, user_query, messages)

    elif classification == "2":
        # Option 2 => JIRA key
        jira_extract_chain = LLMChain(llm=llm, prompt=jira_key_extraction_template)
        extracted_jira_key = jira_extract_chain.run({"user_query": user_query}).strip()

        if extracted_jira_key.upper() == "NONE":
            resp.option = 3
            resp.response = "Could not detect a valid JIRA key."
        else:
            # fetch JIRA
            jira_info = get_jira_data(extracted_jira_key)

            # combine JIRA text
            jira_text = (
                f"Summary: {jira_info.get('summary')}\n"
                f"Description: {jira_info.get('description')}\n"
                f"Acceptance: {jira_info.get('acceptance_criteria')}"
            )

            # Get Context (combine with user upload - future)
            docs = search_retriever(jira_text)
            search_context = "\n\n".join([d.page_content for d in docs]) if docs else ""

            # Option 2
            gen_chain_2 = LLMChain(llm=llm, prompt=test_data_generation_template_opt2)
            final_markdown = gen_chain_2.run({
                "jira_text": jira_text,
                "search_context": search_context
            }).strip()

            resp.response = final_markdown

            messages.append(HumanMessage(content=user_query))
            messages.append(AIMessage(content=final_markdown))
            save_user_to_blob(user_id, user_query, messages)

    elif classification == "3":
        # insufficient
        resp.response = INSUFFICIENT_INFO_MSG

    elif classification == "4":
        # refine
        previous_ai_output = ""
        for m in reversed(messages):
            if isinstance(m, AIMessage):
                previous_ai_output = m.content
                break
        if not previous_ai_output:
            # cannot refine
            resp.option = 3
            resp.response = "No previous data found to refine."
        else:
            refine_chain = LLMChain(llm=llm, prompt=refine_test_data_template)
            new_markdown = refine_chain.run({
                "previous_output": previous_ai_output,
                "new_request": user_query
            }).strip()

            resp.response = new_markdown
            messages.append(HumanMessage(content=f"[Refine request] {user_query}"))
            messages.append(AIMessage(content=new_markdown))
            save_user_to_blob(user_id, user_query, messages)

    return resp
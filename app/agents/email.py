# Email Generation 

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

email_router = APIRouter()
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


# Prompts 

email_intent_template = PromptTemplate(
    input_variables=["query", "has_previous_email"],
    template=(
        "You are an email-generation intent classifier. Determine if the user wants "
        "to create a new email from scratch or refine the last email draft.\n\n"
        "If 'has_previous_email' is False, there's no existing email. Respond with '1'.\n"
        "Possible outcomes:\n"
        "1. Start a new email.\n"
        "2. Refine existing email.\n\n"
        "has_previous_email = {has_previous_email}\n"
        "User query:\n\"{query}\"\n\n"
        "Respond with exactly one digit: 1 or 2 (no extra text). "
        "If has_previous_email=False, always respond '1'."
    )
)


email_intent_template = PromptTemplate(
    input_variables=["query", "has_previous_email"],
    template=(
        "You are an email-generation intent classifier. label query as request or feedback"
    )
)



email_generation_template = PromptTemplate(
    input_variables=["user_query"],
    template=(
        "You are an expert in writing professional emails. The user provided the detailes below.\n"
        "(User provide deatils about the content and structure of the email. User might also provide sample template)\n"
        "\"{user_query}\"\n\n"
        "Write a professional email in **Markdown** with the following structure:\n"
        "Subject = \n"
        "Content:\n"
        "\n\n"
        "Focus on clarity, correctness, and professional tone."
    )
)

email_refine_template = PromptTemplate(
    input_variables=["previous_email", "new_request"],
    template=(
        "Below is the previously generated email in **Markdown**:\n\n"
        "{previous_email}\n\n"
        "The user now wants to refine or enhance it based on:\n"
        "\"{new_request}\"\n\n"
        "Refine the email and output the updated version in **Markdown**.\n\n"
        "Structure:\n"
        "Subject = \n"
        "Content:\n"
        ""
    )
)


# Memory 

def user_blob_exists(user_id: str) -> bool:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"history/email/{user_id}.json"
    blobs_list = container_client.list_blobs(name_starts_with=blob_name)
    for blob in blobs_list:
        if blob.name == blob_name:
            return True
    return False


# Load Memory 
def load_user_from_blob(user_id: str):
    """
    Load the user's email conversation history from blob. 
    Return a list of messages + the last AI-generated email content.
    """
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"history/email/{user_id}.json"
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


    last_email = history_dict.get("last_email", "")
    return msgs, last_email


# Save to memory 
def save_user_to_blob(user_id: str, messages: List[BaseMessage], last_email: str):
    """
    Save the conversation (list of BaseMessages) and last email to blob storage.
    """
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
        "messages": data,
        "last_email": last_email
    }
    json_data = json.dumps(user_history, indent=4)

    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"history/email/{user_id}.json"
    blob_client = container_client.get_blob_client(blob_name)
    blob_client.upload_blob(json_data, overwrite=True)



# Schemas 
class EmailRequest(BaseModel):
    query: str

class EmailResponse(BaseModel):
    option: int 
    original_query: str
    response: str




@email_router.post("/genemail", response_model=EmailResponse)
def generate_email(request: EmailRequest, authorization: str = Header(None)):

    if not authorization:
        raise HTTPException(status_code=401, detail="Authorization missing")

    token = authorization.replace("Bearer ", "")
    user_info = auth_service.get_current_user(token)
    if not user_info:
        raise HTTPException(status_code=401, detail="Invalid or expired token.")

    user_id = user_info.get("username", "")
    if not user_id:
        raise HTTPException(status_code=401, detail="Cannot determine user identity")

    user_query = request.query.strip()

    '''
    user_known = user_blob_exists(user_id)
    has_previous_email = "True" if user_known else "False"

    # Load conversation if exists 
    messages: List[BaseMessage] = []
    last_email_content = ""
    if user_known:
        msgs, prev_email = load_user_from_blob(user_id)
        messages = msgs
        last_email_content = prev_email

    # Classify Intent 
    classification_chain = LLMChain(llm=llm, prompt=email_intent_template)
    classification = classification_chain.run({
        "query": user_query,
        "has_previous_email": has_previous_email
    }).strip()
    

    classification = '2'

    if not user_known:
        classification = "1"
    '''
    messages: List[BaseMessage] = []
    classification = "1" # No refining 

    response_payload = EmailResponse(
        option=int(classification),
        original_query=user_query,
        response=""
    )

    # New Email
    if classification == "1":
        gen_chain = LLMChain(llm=llm, prompt=email_generation_template)
        final_email = gen_chain.run({"user_query": user_query}).strip()

        response_payload.response = final_email
        messages.append(HumanMessage(content=user_query))
        messages.append(AIMessage(content=final_email))
        save_user_to_blob(user_id, messages, final_email)

    '''
    # Refine Existing Email
    elif classification == "2":
        if not last_email_content:
            # Fallback to new if nothing to refine
            response_payload.option = 1
            gen_chain = LLMChain(llm=llm, prompt=email_generation_template)
            final_email = gen_chain.run({"user_query": user_query}).strip()

            response_payload.response = final_email
            messages.append(HumanMessage(content=user_query))
            messages.append(AIMessage(content=final_email))
            save_user_to_blob(user_id, messages, final_email)
        else:
            refine_chain = LLMChain(llm=llm, prompt=email_refine_template)
            refined_email = refine_chain.run({
                "previous_email": last_email_content,
                "new_request": user_query
            }).strip()

            response_payload.response = refined_email
            messages.append(HumanMessage(content=f"[Refine request] {user_query}"))
            messages.append(AIMessage(content=refined_email))
            save_user_to_blob(user_id, messages, refined_email)
    '''

    return response_payload




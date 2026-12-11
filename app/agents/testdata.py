import pandas as pd
import sys 
import json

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

hpdm_router = APIRouter()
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




def unique_values_map(df):
    unique_values= {}
    for col in df.columns:
        ucount = df[col].nunique(dropna=True)
        if ucount < 20:
            unique_values[col] = df[col].dropna().unique().tolist()
    
    with open('data/co_npdm_unque_cols.json', 'w') as file:
        json.dump(unique_values, file, indent=4)



def user_blob_exists(user_id: str) -> bool:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"hpdm/history/testdata/{user_id}.json"
    blobs_list = container_client.list_blobs(name_starts_with=blob_name)
    for blob in blobs_list:
        if blob.name == blob_name:
            return True
    return False


# Load from memory 
def load_user_from_blob(user_id: str):
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"hpdm/history/testdata/{user_id}.json"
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
    blob_name = f"hpdm/history/testdata/{user_id}.json"
    blob_client = container_client.get_blob_client(blob_name)
    blob_client.upload_blob(json_data, overwrite=True)



# prompts.py

CLASSIFY_PROMPT =  PromptTemplate(
    input_variables=["user_query"],
    template=(
            "Analyze the user query below. If the user is requesting new test data, respond with '1'."
            "If the user is requesting modifications to previously generated data, respond with '2'."
            "Output only the number, with no additional text."

            "User Query: {user_query}"
    )
)



GENERAT_DATA = PromptTemplate(
    input_variables=["user_query", "field_mapping"],
    template=(
            "You are an expert in analyzing test data for a Health Plan Platform, with deep knowledge of data mapping and healthcare data." 
            "Ensure the generated test data is robust and sufficiently comprehensive, reflecting realistic healthcare constraints while following the user's instructions."

            "Use the field mapping below to generate the new test data. Return the result in JSON format unless the user requests a table or plain text."
            "You should Generate multiple samples. It  is very important to generate sufficient amount and variation of data."
            "the field name and the data as list "

            "Field Mapping:"
            "{field_mapping}"

            "User Query: {user_query}"


            "Output only the json data (or other requested format), with no additional text / commentary."
    )
)


MODIFY_PROMPT = PromptTemplate(
    input_variables=["user_query", "previous_data"],
    template=(
        "Here is the previously generated data:"
        "{previous_data}"

        "Modify it according to the user request below. Return the result in the same format as previous data."

        "User request : {user_query}"
    )
)


def get_context():
    with open('assets/co_empdm_field_mapping.json', 'r') as file:
        field_scenarios = json.load(file)

    return field_scenarios



#  Schemas 
class TestDataRequest(BaseModel):
    query: str

class TestDataResponse(BaseModel):
    response: Optional[str] = None



#  Endpoint
@hpdm_router.post("/testdata", response_model=TestDataResponse)
def test_data__endpoint(request: TestDataRequest, authorization: str = Header(None)):
    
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

    field_mapping = get_context()
    resp = TestDataResponse()

    # Check if known user 
    user_known = user_blob_exists(user_id)


    if user_known:
        classify_chain = LLMChain(llm=llm, prompt=CLASSIFY_PROMPT)
        classification = str(classify_chain.invoke({"user_query": user_query})['text'])
    else:
        classification = '1'

    if classification not in ["1","2"]:
        classification = "1"


    if user_known:
        # load existing conversation
         messages_, _ = load_user_from_blob(user_id)

    messages: List[BaseMessage] = []
    

    if classification == '1':
        gen_chain = LLMChain(llm=llm, prompt=GENERAT_DATA)
        final_resp = gen_chain.run({
            "user_query": user_query,
            "field_mapping": field_mapping
        }).strip()

        resp.response = final_resp

        # update memory
        messages.append(HumanMessage(content=user_query))
        messages.append(AIMessage(content=final_resp))
        # save memory to blob
        save_user_to_blob(user_id, user_query, messages)


    elif classification == '2':

        previous_data = ""
        for m in reversed(messages_):
            if isinstance(m, AIMessage):
                previous_data = m.content
                break

        if not previous_data:
            # cannot refine
            resp.option = 3
            resp.response = "No previous data found to refine."

        else:
            mod_chain = LLMChain(llm=llm, prompt=MODIFY_PROMPT)
            new_resp = mod_chain.run({
                "user_query": user_query,
                "previous_data": previous_data
            }).strip()

            resp.response = new_resp

            messages.append(HumanMessage(content=f"[Refine request] {user_query}"))
            messages.append(AIMessage(content=new_resp))
            save_user_to_blob(user_id, user_query, messages)


    return resp


  















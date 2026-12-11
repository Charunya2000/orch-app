import os
import re
import uuid
import time 
import pandas as pd
import streamlit as st
from datetime import datetime, timezone
from azure.core.credentials import AzureKeyCredential
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents import SearchClient
from azure.search.documents.indexes.models import (
    SearchIndex, 
    SimpleField,
    SearchField,
    VectorSearch, 
    VectorSearchProfile,
    SearchFieldDataType, 
    VectorSearchAlgorithmConfiguration, 
    SearchableField,
    HnswAlgorithmConfiguration
)

from langchain.text_splitter import RecursiveCharacterTextSplitter
from azure.storage.blob import BlobServiceClient
from langchain_openai import AzureOpenAIEmbeddings

import tiktoken



with open("_config/config.properties", 'r') as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith('#'):
            key, value = line.split('=', 1)
            os.environ[key.strip()] = value.strip()


blob_string = os.environ.get('AZURE_BLOB_STRING', "")
container_name = os.environ.get('CONTAINER_NAME', "")
search_key = os.environ.get('SEARCH_KEY', "")
search_endpoint = os.environ.get('SEARCH_ENDPOINT', "")
openai_key = os.environ.get('AZURE_OPENAI_API_KEY', "")
openai_endpoint = os.environ.get('AZURE_OPENAI_ENDPOINT', "")
embed_model_name = os.environ.get("DEPLOYMENT_NAME_EMBED", "")
api_version = os.environ.get("AZURE_OPENAI_API_VERSION", "")

'''
from app.config import Config
global_config = Config()


blob_string = global_config.AZURE_BLOB_STRING
container_name = global_config.CONTAINER_NAME
search_key = global_config.SEARCH_KEY
search_endpoint = global_config.SEARCH_ENDPOINT
openai_key = global_config.AZURE_OPENAI_API_KEY
openai_endpoint = global_config.AZURE_OPENAI_ENDPOINT
embed_model_name = global_config.DEPLOYMENT_NAME_EMBED
api_version = global_config.AZURE_OPENAI_API_VERSION
'''

index_name_ = "test-upload-001"


search_credentials = AzureKeyCredential(search_key)
index_client = SearchIndexClient(endpoint=search_endpoint, credential=search_credentials)

embeddings = AzureOpenAIEmbeddings(
    model=embed_model_name,
    azure_endpoint=openai_endpoint,
    api_key=openai_key,
    openai_api_version=api_version, 
)



def count_tokens(text):
    enc = tiktoken.encoding_for_model('gpt-4')
    return len(enc.encode(text))


def get_chunk(
        text,
        chunk_size = 800,
        chunk_overlap = 100
    ):

    separators = ["\n", " "]

    splitter = RecursiveCharacterTextSplitter(
        separators=separators, 
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        length_function=count_tokens
    )
    return splitter.split_text(text)

def creat_index(index_name=index_name_):

    fields = [
        SimpleField(name="id", type=SearchFieldDataType.String, key=True),
        SimpleField(name="document_type", type=SearchFieldDataType.String, filterable=True, facetable=True),
        SearchableField(name="document_name", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="content", type=SearchFieldDataType.String),
        SearchField(name="content_vector", type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
                    searchable=True, vector_search_dimensions=1536, vector_search_profile_name="my-vector-config"),
    ]
    vector_search = VectorSearch(
        profiles=[VectorSearchProfile(name="my-vector-config", algorithm_configuration_name="my-algorithms-config")],
        algorithms=[HnswAlgorithmConfiguration(name="my-algorithms-config")],
    )

    index = SearchIndex(name=index_name, fields=fields, vector_search=vector_search)
    index_client.create_index(index)



def upload_to_blob(file, user_id):

    try:
        blob_service_client = BlobServiceClient.from_connection_string(blob_string)
        container_client = blob_service_client.get_container_client(container_name)

        blob_name = f"documents/{user_id}/{file.name}"
        blob_client = container_client.get_blob_client(blob_name)
        blob_client.upload_blob(file, overwrite=True)
        return blob_name
    except Exception as e:
        st.error(f'Upload faild: {file.name} | {e}')
        return None


def clean_dataframe(df):
    # Drop completely empty rows & columns
    df.dropna(how='all', axis=0, inplace=True) 
    df.dropna(how='all', axis=1, inplace=True) 
    df = df.applymap(lambda x: str(x).strip() if pd.notna(x) else "")

    return df


def extract_excel(file_path):
    sheets_dict = pd.read_excel(file_path, sheet_name=None, dtype=str) 
    # Process all sheets
    cleaned_sheets_dict = {sheet: clean_dataframe(df) for sheet, df in sheets_dict.items()}
    excel_data = {
        sheet: " ".join(df.astype(str).values.flatten())  
        
    for sheet, df in cleaned_sheets_dict.items()
    }
    return excel_data



def upload_index(file, doc_name):
    search_client = SearchClient(endpoint=search_endpoint, index_name=index_name_, credential=search_credentials)
    excel_data = extract_excel(file)

    count = 0
    for sheet in excel_data.keys():
        text = sheet + '\n' + excel_data[sheet]
        sheet_chunks = get_chunk(text)
        for chunk in sheet_chunks: 
            doc_ = {
                "id": str(uuid.uuid4()),
                "document_type": "xlsx",
                "document_name" : doc_name,
                "content" : chunk,
                "content_vector" : embeddings.embed_query(chunk)
                }
            
            search_client.upload_documents(documents=[doc_])
            


if __name__ == "__main__":
    pass


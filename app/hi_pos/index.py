# Import packages 
import json
import os
import re
import uuid
import time 
from datetime import datetime, timezone
from openai import AzureOpenAI  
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
# from transformers import GPT2TokenizerFast

from app.config import Config

global_config = Config()



# ENV Variables 
search_key = global_config.SEARCH_KEY
search_endpoint = global_config.SEARCH_ENDPOINT
openai_endpoint = global_config.AZURE_OPENAI_ENDPOINT
openai_key = global_config.AZURE_OPENAI_API_KEY
api_version = global_config.AZURE_OPENAI_API_VERSION

embedding_model_name = global_config.DEPLOYMENT_NAME_EMBED
index_name = "hipos-excel-001"
index_name_pptx = "hipos-pptx-001"

# Search CREDENTILAS 
search_credentials = AzureKeyCredential(search_key)
index_client = SearchIndexClient(endpoint=search_endpoint, credential=search_credentials)


openai_client = AzureOpenAI(  
    azure_endpoint=openai_endpoint,  
    api_key=openai_key,  
    api_version=api_version,  
) 


def index_exists(index_name=index_name):
    try:
        return index_client.get_index(index_name) is not None
    except Exception as e:
        if "NotFound" in str(e):
            return False
        print(f"Checking EXCEL index existence: {e}")
        return False
    
def index_exists_pptx(index_name=index_name_pptx):
    try:
        return index_client.get_index(index_name) is not None
    except Exception as e:
        if "NotFound" in str(e):
            return False
        print(f"Checking PPTX index existence: {e}")
        return False



def embed(text, embedding_model=embedding_model_name):
    '''
    EMBED TEXT
    '''
    response = openai_client.embeddings.create(input=text, model=embedding_model)
    vector = response.data[0].embedding
    return vector



def get_chunks(flat_json):
    
    chunks = []

    for unit in flat_json:
        sheet = unit.get("sheet", "")
        heading = unit.get("heading", "")
        parent_heading = unit.get("parent_heading", "")
        content_rows = unit.get("content", [])
        document = unit.get("document", "")
        smartnote_id = unit.get("smartnote_id", "")

        # Start building the chunk text
        chunk_lines = [
            f"Sheet: {sheet}",
            f"Heading: {heading}",
            f"Parent Heading: {parent_heading}",
            f"Document: {document}",
            # f"rowNum": {rowNum},
            ""
        ]
        idx = 0
        for key, value in content_rows.items():
            chunk_lines.append(f"Row {idx}:")
            idx+=1
            if value is not None:
                chunk_lines.append(f"{key}: {value}")
            chunk_lines.append("")

        chunk_text = "\n".join(chunk_lines)

        # Pull key metadata fields from first content row if available
        metadata_fields = {}
        if content_rows:
            first_row = content_rows
            metadata_fields = {
                "rowNum": first_row.get("rowNum", ""),
                "brq": first_row.get("BRQ#", ""),
                "it_impact": first_row.get("IT Impact?", ""),
                "process_system": first_row.get("People Process System", "")
            }

        # Full metadata
        metadata = {
            "sheet": sheet,
            "heading": heading,
            "parent_heading": parent_heading,
            "document_name": document,
            "smartnote_id": smartnote_id,
            **metadata_fields
        }

        chunks.append({
            "text": chunk_text,
            "metadata": metadata
        })

    return chunks

def creat_index(index_name=index_name):

    fields = [
        SimpleField(name="id", type=SearchFieldDataType.String, key=True),
        SearchableField(name="document", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="smartnote_id", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="sheet", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="rowNum", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="section", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="header", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="parent_header", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="brq", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="has_it_impact", type="Edm.Boolean", filterable=True, sortable=True),
        SimpleField(name="indexed_date", type=SearchFieldDataType.DateTimeOffset, filterable=True, sortable=True),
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


def creat_index_pptx(index_name=index_name_pptx):

    fields = [
        SimpleField(name="id", type=SearchFieldDataType.String, key=True),
        SearchableField(name="document", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="smartnote_id", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="slide", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="indexed_date", type=SearchFieldDataType.DateTimeOffset, filterable=True, sortable=True),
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



def get_index_details(index_name):
    try:
        index = index_client.get_index(index_name)
        fields = {}
        for field in index.fields:
            if field.name != "blob_url":
                fields[field.name] = {"type" : field.type, "filterable" : field.filterable, "searchable" : field.searchable, "sortable" : field.sortable}
        return fields
    except Exception as e:
        print(f"Error Listing indexes: {e}")
    

def get_index_list():
    try:
        indexes = index_client.list_indexes()
        for index in indexes:
            print(index.name)
            print(index_client.get_index_statistics(index.name))
    except Exception as e:
        print(f"Error Listing indexes: {e}")


def get_datetime(string):
    
    if not string.strip():
        return "1900-01-01T00:00:00Z"
    try:
        parsed = datetime.strptime(string, "%m/%d/%Y %H:%M")
        iso_format = parsed.strftime("%Y-%m-%dT00:00:00Z")
        return iso_format
    except ValueError:
        return "1900-01-01T00:00:00Z"
    
def run_index(flat_json, index_name=index_name, search_endpoint=search_endpoint, indexed=[]):

    search_client = SearchClient(endpoint=search_endpoint, index_name=index_name, credential=search_credentials)   
    chunks = get_chunks(flat_json)
    count=0
    
    for chunk in chunks:
        has_it_impact_ = "False"
        process_system = (chunk.get("metadata") or {}).get("process_system", "").lower()
        it_impact = (chunk.get("metadata") or {}).get("it_impact", "").lower()
        if it_impact == "it impact" or it_impact == "yes" or it_impact == "true":
            has_it_impact_ = "True"
        if process_system == "system":
            has_it_impact_ = "True"

        vec = embed(chunk['text'])
        
        row =  {
            "id" : str(uuid.uuid4()),
            "document" : chunk['metadata'].get('document_name', '').strip(),
            "smartnote_id": chunk['metadata'].get('smartnote_id', '').strip(),
            "sheet" : chunk['metadata'].get('sheet', '').strip(),
            "rowNum" : str(chunk['metadata'].get('rowNum', '')),
            "header" : chunk['metadata'].get('heading', '').strip(),
            "parent_header": chunk['metadata'].get('parent_heading', '').strip(),
            "brq": str(chunk['metadata'].get('brq', '')).strip(),
            "has_it_impact": has_it_impact_,
            "indexed_date" : datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z"),
            "content" : chunk['text'],
            "content_vector" : vec
        }
        search_client.upload_documents(documents=[row])

        #print("Indexed row ", count)
        count+=1
    print(f"Indexed {count} docuemnts")


def run_index_pptx(
        slides, 
        file_name, 
        smartnote_id, 
        index_name=index_name_pptx, 
        search_endpoint=search_endpoint
    ):

    search_client = SearchClient(endpoint=search_endpoint, index_name=index_name, credential=search_credentials)   

    for i in range(len(slides)):
  
        slide_data = slides[i].strip()
        slide_num = f'{i+1}'

        doc_ =  {
            "id" : str(uuid.uuid4()),
            "document" : file_name,
            "smartnote_id": smartnote_id,
            "slide" : slide_num,
            "indexed_date" : datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z"),
            "content" : slide_data,
            "content_vector" : embed(slide_data)
        }
        search_client.upload_documents(documents=[doc_])
        #print("Indexed row ", i+1)
        
      
    print(f"Indexed {len(slides)} docuemnts")


def del_index(index_name=index_name):
    index_client.delete_index(index_name)
    print(f"Index '{index_name}' deleted.")

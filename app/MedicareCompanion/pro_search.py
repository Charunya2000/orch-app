"""
PRO Knowledge Base – RAG Retrieval
───────────────────────────────────
Searches the Azure AI Search index "medicare-companion-pro-001"
populated by process_pro.py.  Uses hybrid search (vector + keyword).

This module mirrors medicare_search.py / kpif_search.py but targets the PRO index.
"""

import logging
import os
import sys

from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient
from azure.search.documents.models import VectorizedQuery
from openai import AzureOpenAI

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from app.config import Config

global_config = Config()
logger = logging.getLogger(__name__)

INDEX_NAME = "medicare-companion-pro-001"

search_client = SearchClient(
    endpoint=global_config.SEARCH_ENDPOINT,
    index_name=INDEX_NAME,
    credential=AzureKeyCredential(global_config.SEARCH_KEY),
)

openai_client = AzureOpenAI(
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    api_version=global_config.AZURE_OPENAI_API_VERSION,
)

embedding_model_name = global_config.DEPLOYMENT_NAME_EMBED


def embed(text: str):
    """Generate embeddings using Ada-002"""
    response = openai_client.embeddings.create(input=text, model=embedding_model_name)
    return response.data[0].embedding


def search_pro_content(query: str, top_k: int = 5):
    """Search PRO Knowledge Base content using hybrid search (vector + keyword)"""
    query_vector = embed(query)

    results = search_client.search(
        search_text=query,
        vector_queries=[
            VectorizedQuery(
                vector=query_vector,
                k_nearest_neighbors=top_k,
                fields="content_vector",
            )
        ],
        select=["id", "sheet", "content", "smartnote_id", "document_type"],
        top=top_k,
    )

    formatted = []
    for r in results:
        formatted.append(
            {
                "title": r.get("sheet", "Untitled"),
                "content": r.get("content", ""),
                "url": r.get("smartnote_id", ""),
                "score": r.get("@search.score", 0),
            }
        )
    return formatted

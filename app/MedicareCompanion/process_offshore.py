"""
OFFSHORE Enrollment – Process & Upload to Azure AI Search
─────────────────────────────────────────────────────────
Reads offshore_content.json (produced by offshore_scraper.py), chunks the
text, generates Ada-002 embeddings, and uploads to the Azure AI Search index
"medicare-companion-offshore-001". The index is created automatically if it
does not yet exist.

Usage:
    python -m app.MedicareCompanion.process_offshore          # upload
    python -m app.MedicareCompanion.process_offshore --test   # dry-run
"""

import argparse
import base64
import json
import os
import sys
from datetime import datetime, timezone

from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.indexes.models import (
    ComplexField,
    HnswAlgorithmConfiguration,
    SearchableField,
    SearchField,
    SearchFieldDataType,
    SearchIndex,
    SimpleField,
    VectorSearch,
    VectorSearchProfile,
)
from dotenv import load_dotenv
from openai import AzureOpenAI

load_dotenv()

# ── Config ────────────────────────────────────────────────────────────
print("=" * 60)
print("GETTING KP CONFIG VARIABLES")
print("=" * 60 + "\n")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from app.config import Config

global_config = Config()

search_key = global_config.SEARCH_KEY
search_endpoint = global_config.SEARCH_ENDPOINT
openai_endpoint = global_config.AZURE_OPENAI_ENDPOINT
openai_key = global_config.AZURE_OPENAI_API_KEY
api_version = global_config.AZURE_OPENAI_API_VERSION
embedding_model_name = global_config.DEPLOYMENT_NAME_EMBED

INDEX_NAME = "medicare-companion-offshore-001"

search_credentials = AzureKeyCredential(search_key)
index_client = SearchIndexClient(endpoint=search_endpoint, credential=search_credentials)

openai_client = AzureOpenAI(
    azure_endpoint=openai_endpoint,
    api_key=openai_key,
    api_version=api_version,
)


# ── Helpers ───────────────────────────────────────────────────────────

def index_exists(index):
    try:
        return index_client.get_index(index) is not None
    except Exception as e:
        if "NotFound" in str(e):
            return False
        print(f"Checking index existence: {e}")
        return False


def create_index(name):
    print(f"\nCreating index '{name}'...")

    fields = [
        SimpleField(name="id", type=SearchFieldDataType.String, key=True),
        SearchableField(name="document_name", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="document_type", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="smartnote_id", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="rowNum", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="sheet", type=SearchFieldDataType.String, filterable=True),
        ComplexField(
            name="identifiers",
            collection=True,
            fields=[
                SimpleField(name="type", type=SearchFieldDataType.String, filterable=True),
                SimpleField(name="id", type=SearchFieldDataType.String, filterable=True),
            ],
            filterable=True,
        ),
        SimpleField(name="indexed_date", type=SearchFieldDataType.DateTimeOffset, filterable=True, sortable=True),
        SearchableField(name="content", type=SearchFieldDataType.String),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            searchable=True,
            vector_search_dimensions=1536,
            vector_search_profile_name="my-vector-config",
        ),
    ]

    vector_search = VectorSearch(
        profiles=[VectorSearchProfile(name="my-vector-config", algorithm_configuration_name="my-algorithms-config")],
        algorithms=[HnswAlgorithmConfiguration(name="my-algorithms-config")],
    )

    index = SearchIndex(name=name, fields=fields, vector_search=vector_search)
    index_client.create_index(index)
    print(f"✓ Index '{name}' created successfully")


def embed(text):
    response = openai_client.embeddings.create(input=text, model=embedding_model_name)
    return response.data[0].embedding


def chunk_text(text, max_chars=20000):
    if len(text) <= max_chars:
        return [text]

    chunks = []
    start = 0
    while start < len(text):
        end = start + max_chars
        if end < len(text):
            bp = text.rfind("\n\n", start, end)
            if bp == -1 or bp < start + max_chars // 2:
                bp = text.rfind(". ", start, end)
                if bp == -1 or bp < start + max_chars // 2:
                    bp = text.rfind(" ", start, end)
                    if bp == -1:
                        bp = end
            end = bp + 1
        chunks.append(text[start:end].strip())
        start = end
    return chunks


def load_json(path):
    print(f"Loading JSON file: {path}")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    print(f"Found {len(data)} entries")
    return data


def upload_to_search(data, test_mode=False):
    if not test_mode:
        search_client = SearchClient(
            endpoint=search_endpoint, index_name=INDEX_NAME, credential=search_credentials
        )

    upload_docs = []
    chunk_count = 0

    for idx, (url, content) in enumerate(data.items()):
        if content.get("status") != "success":
            print(f"Skipping entry {idx + 1}: status = {content.get('status')}")
            continue

        title = content.get("title", "")
        text = content.get("text", "")
        if not text:
            print(f"Skipping entry {idx + 1}: no text content")
            continue

        text_chunks = chunk_text(text)
        if len(text_chunks) > 1:
            print(f"\nDocument {idx + 1} split into {len(text_chunks)} chunks ({len(text)} chars)")

        for chunk_idx, text_chunk in enumerate(text_chunks):
            raw_id = f"offshore-{url}-chunk{chunk_idx}"
            doc_id = base64.urlsafe_b64encode(raw_id.encode()).decode()

            chunk_title = (
                f"{title} (Part {chunk_idx + 1}/{len(text_chunks)})"
                if len(text_chunks) > 1
                else title
            )
            embedding_text = f"Title: {chunk_title}\n\n{text_chunk}"

            chunk_count += 1
            print(
                f"Generating embedding for chunk {chunk_count} "
                f"(doc {idx + 1}/{len(data)}, chunk {chunk_idx + 1}/{len(text_chunks)}, "
                f"{len(text_chunk)} chars)...",
                end="\r",
            )
            content_vector = embed(embedding_text)

            doc = {
                "id": doc_id,
                "document_name": "OFFSHORE Enrollment Process",
                "document_type": "offshore_web_content",
                "smartnote_id": url,
                "sheet": chunk_title,
                "rowNum": f"{idx}-{chunk_idx}",
                "indexed_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "content": f"Title: {chunk_title}\n\nURL: {url}\n\n{text_chunk}",
                "identifiers": [
                    {"type": "url", "id": url},
                    {"type": "title", "id": title},
                    {"type": "chunk", "id": f"{chunk_idx + 1} of {len(text_chunks)}"},
                ],
                "content_vector": content_vector,
            }

            if test_mode and len(upload_docs) < 3:
                print(f"\n--- Sample Document {len(upload_docs) + 1} ---")
                print(f"ID: {doc['id'][:50]}...")
                print(f"Title: {doc['sheet']}")
                print(f"URL: {doc['smartnote_id'][:80]}...")
                print(f"Content length: {len(text_chunk)} characters")
                print(f"Embedding dimensions: {len(content_vector)}")
                print(f"Content preview: {text_chunk[:150]}...")

            upload_docs.append(doc)

    if test_mode:
        print(f"\n{'=' * 60}")
        print(f"TEST MODE: Would upload {len(upload_docs)} documents to index '{INDEX_NAME}'")
        print(f"{'=' * 60}")
        print("\nTo actually upload, run without --test flag")
        return

    print(f"\nUploading {len(upload_docs)} documents to Azure AI Search...")
    batch_size = 100
    for i in range(0, len(upload_docs), batch_size):
        batch = upload_docs[i : i + batch_size]
        search_client.upload_documents(documents=batch)
        print(f"Uploaded batch {i // batch_size + 1} ({len(batch)} documents)")

    print(f"\n✓ Successfully uploaded {len(upload_docs)} documents to index '{INDEX_NAME}'")


def main():
    parser = argparse.ArgumentParser(description="Process OFFSHORE content and upload to Azure AI Search")
    parser.add_argument("--test", action="store_true", help="Test mode: process without uploading")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    json_file = os.path.join(script_dir, "offshore_content.json")

    if args.test:
        print("=" * 60)
        print("RUNNING IN TEST MODE - No uploads will be performed")
        print("=" * 60 + "\n")
    else:
        if not index_exists(INDEX_NAME):
            print(f"Index '{INDEX_NAME}' does not exist. Creating...")
            create_index(INDEX_NAME)
        else:
            print(f"Index '{INDEX_NAME}' already exists.\n")

    try:
        data = load_json(json_file)
        upload_to_search(data, test_mode=args.test)
    except Exception as e:
        print(f"Error: {e}")
        raise


if __name__ == "__main__":
    main()

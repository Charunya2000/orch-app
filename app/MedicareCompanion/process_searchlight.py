"""
Process searchlight_content.json and upload to Azure AI Search
Uses the same credentials and embedding logic from index.py
"""

import json
import base64
import argparse
from datetime import datetime, timezone
from openai import AzureOpenAI
from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient 
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.indexes.models import (
    SearchIndex, 
    SimpleField,
    SearchField,
    VectorSearch, 
    VectorSearchProfile,
    SearchFieldDataType, 
    ComplexField,
    SearchableField,
    HnswAlgorithmConfiguration,
    ScoringProfile,
    TextWeights
)

from dotenv import load_dotenv
load_dotenv()

import sys
import os
# Add parent directory to path so we can import from app
print("=" * 60)
print("GETTING KP CONFIG VARIABLES")
print("=" * 60 + "\n")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))

from app.config import Config

global_config = Config()

# ENV Variables 
search_key = global_config.SEARCH_KEY
search_endpoint = global_config.SEARCH_ENDPOINT
openai_endpoint = global_config.AZURE_OPENAI_ENDPOINT
openai_key = global_config.AZURE_OPENAI_API_KEY
api_version = global_config.AZURE_OPENAI_API_VERSION

embedding_model_name = global_config.DEPLOYMENT_NAME_EMBED
index_name = "medicare-companion-searchlight-001"

# Name of the scoring profile that boosts title (`sheet`) matches so pages like
# "Types of Election Periods" outrank pages that only mention the query term in
# their body. Applied to the index and used as its default scoring profile.
SCORING_PROFILE_NAME = "title-boost"

# Search credentials
search_credentials = AzureKeyCredential(search_key)
index_client = SearchIndexClient(endpoint=search_endpoint, credential=search_credentials)

# OpenAI client
openai_client = AzureOpenAI(
    azure_endpoint=openai_endpoint,
    api_key=openai_key,
    api_version=api_version,
)


def index_exists(index):
    """Check if an Azure Search index exists"""
    try:
        return index_client.get_index(index) is not None
    except Exception as e:
        if "NotFound" in str(e):
            return False
        print(f"Checking index existence: {e}")
        return False


def clear_index(index_name):
    """
    Clear ALL documents from an existing index, in place.

    This does NOT delete or recreate the index — the index definition/schema is
    left untouched.  Only the documents (contents) are removed so they can be
    restored by a fresh upload.
    """
    search_client = SearchClient(
        endpoint=search_endpoint,
        index_name=index_name,
        credential=search_credentials,
    )

    print(f"\nClearing existing documents from index '{index_name}' (in place)...")

    # Collect every document key currently in the index.
    doc_ids = [{"id": result["id"]}
               for result in search_client.search(search_text="*", select=["id"])]

    if not doc_ids:
        print("Index is already empty — nothing to clear.")
        return

    deleted = 0
    batch_size = 1000
    for i in range(0, len(doc_ids), batch_size):
        batch = doc_ids[i:i + batch_size]
        search_client.delete_documents(documents=batch)
        deleted += len(batch)
        print(f"  Deleted {deleted}/{len(doc_ids)} documents")

    print(f"✓ Cleared {len(doc_ids)} documents from '{index_name}'")


def _title_boost_profile():
    """Scoring profile that weights title (`sheet`) matches 5x over body content."""
    return ScoringProfile(
        name=SCORING_PROFILE_NAME,
        text_weights=TextWeights(weights={"sheet": 5.0}),
    )


def _metadata_fields():
    """Fields that let retrieval expand a matching chunk back to its full page."""
    return [
        SimpleField(name="url", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="document_key", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="chunk_index", type=SearchFieldDataType.Int32, filterable=True, sortable=True),
        SimpleField(name="chunk_count", type=SearchFieldDataType.Int32, filterable=True),
    ]


def ensure_scoring_profile(index_name):
    """
    Idempotently ensure the title-boost scoring profile exists on an existing
    index and is set as its default. Safe to call on every reindex, so scheduled
    refreshes stay self-healing without recreating the index.
    """
    idx = index_client.get_index(index_name)
    already = (
        any(p.name == SCORING_PROFILE_NAME for p in (idx.scoring_profiles or []))
        and idx.default_scoring_profile == SCORING_PROFILE_NAME
    )
    if already:
        print(f"Scoring profile '{SCORING_PROFILE_NAME}' already present and set as default.")
        return
    idx.scoring_profiles = [p for p in (idx.scoring_profiles or [])
                            if p.name != SCORING_PROFILE_NAME]
    idx.scoring_profiles.append(_title_boost_profile())
    idx.default_scoring_profile = SCORING_PROFILE_NAME
    index_client.create_or_update_index(idx)
    print(f"\u2713 Applied scoring profile '{SCORING_PROFILE_NAME}' (sheet weight 5.0) as index default.")


def ensure_index_schema(index_name):
    """
    Idempotently add any retrieval metadata fields missing from an existing index.
    """
    idx = index_client.get_index(index_name)
    existing = {field.name for field in idx.fields}
    missing = [field for field in _metadata_fields() if field.name not in existing]
    if not missing:
        print("Index schema already has retrieval metadata fields.")
        return
    idx.fields.extend(missing)
    index_client.create_or_update_index(idx)
    print("\u2713 Added retrieval metadata fields: " + ", ".join(field.name for field in missing))


def create_index(index_name):
    """Create the Azure Search index with the required schema"""
    print(f"\nCreating index '{index_name}'...")
    
    fields = [
        SimpleField(name="id", type=SearchFieldDataType.String, key=True),
        SearchableField(name="document_name", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="document_type", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="smartnote_id", type=SearchFieldDataType.String, filterable=True),
        *_metadata_fields(),
        SimpleField(name="rowNum", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="sheet", type=SearchFieldDataType.String, filterable=True),
        ComplexField(
            name="identifiers",
            collection=True,
            fields=[
                SimpleField(name="type", type=SearchFieldDataType.String, filterable=True),
                SimpleField(name="id", type=SearchFieldDataType.String, filterable=True),
            ],
            filterable=True
        ),
        SimpleField(name="indexed_date", type=SearchFieldDataType.DateTimeOffset, filterable=True, sortable=True),
        SearchableField(name="content", type=SearchFieldDataType.String),
        SearchField(name="content_vector", type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
                    searchable=True, vector_search_dimensions=1536, vector_search_profile_name="my-vector-config"),
    ]
    
    vector_search = VectorSearch(
        profiles=[VectorSearchProfile(name="my-vector-config", algorithm_configuration_name="my-algorithms-config")],
        algorithms=[HnswAlgorithmConfiguration(name="my-algorithms-config")],
    )

    index = SearchIndex(
        name=index_name,
        fields=fields,
        vector_search=vector_search,
        scoring_profiles=[_title_boost_profile()],
        default_scoring_profile=SCORING_PROFILE_NAME,
    )
    index_client.create_index(index)
    print(f"✓ Index '{index_name}' created successfully")


def embed(text):
    """
    Generate embeddings using Ada-002 model
    """
    response = openai_client.embeddings.create(input=text, model=embedding_model_name)
    vector = response.data[0].embedding
    return vector


# Boilerplate that Searchlight renders on EVERY page (site chrome).
# The raw scrape concatenates the whole DOM, so every page begins with the full
# left-hand Contents/Index/Glossary navigation (hundreds of unrelated terms) and
# ends with a footer plus an "In this Topic" mini-TOC.  Indexing that boilerplate
# makes every page match every election-period query, which flattens relevance
# scores (a letter-printing DLP outranks the Election Period Hierarchy).
_NAV_END_MARKER = "\u2630 menu"  # the hamburger '☰ menu' that precedes real page content
_FOOTER_MARKERS = (
    "Have a suggestion or update?",
    "Medicare Membership Administration | CSC Net",
)


def clean_searchlight_text(text):
    """
    Strip the site chrome (left-hand navigation + page footer) from a scraped
    Searchlight page, keeping only the real page body:
      * everything AFTER the last '☰ menu' marker (title + breadcrumb + content)
      * up to the footer ("Have a suggestion or update?")

    If a marker is not found, that side is left untouched so we never
    accidentally drop real content.
    """
    if not text:
        return text

    cleaned = text

    # 1. Drop the leading navigation: keep only what follows the LAST '☰ menu'.
    marker_idx = cleaned.rfind(_NAV_END_MARKER)
    if marker_idx != -1:
        cleaned = cleaned[marker_idx + len(_NAV_END_MARKER):]

    # 2. Drop the trailing footer / "In this Topic" duplicate.
    for footer in _FOOTER_MARKERS:
        cut = cleaned.find(footer)
        if cut != -1:
            cleaned = cleaned[:cut]
            break

    return cleaned.strip()


def chunk_text(text, max_chars=20000):
    """
    Split text into chunks that fit within embedding token limits
    Ada-002 has 8192 token limit, ~20000 chars is safe (~5000 tokens)
    """
    if len(text) <= max_chars:
        return [text]
    
    chunks = []
    start = 0
    
    while start < len(text):
        end = start + max_chars
        
        # If not the last chunk, try to break at a sentence or paragraph
        if end < len(text):
            # Look for paragraph break first
            break_point = text.rfind('\n\n', start, end)
            if break_point == -1 or break_point < start + max_chars // 2:
                # Look for sentence break
                break_point = text.rfind('. ', start, end)
                if break_point == -1 or break_point < start + max_chars // 2:
                    # Look for any space
                    break_point = text.rfind(' ', start, end)
                    if break_point == -1:
                        break_point = end
            end = break_point + 1
        
        chunks.append(text[start:end].strip())
        start = end
    
    return chunks


def process_searchlight_json(json_file_path):
    """
    Load and process searchlight_content.json file
    """
    print(f"Loading JSON file: {json_file_path}")
    with open(json_file_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    
    print(f"Found {len(data)} entries")
    return data


def _document_key_from_url(url):
    """Stable per-page key used to fetch all chunks for a Searchlight page."""
    return base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")


def upload_to_search(data, test_mode=False):
    """
    Upload processed data to Azure AI Search
    If test_mode=True, only processes and shows what would be uploaded without uploading
    """
    if not test_mode:
        search_client = SearchClient(
            endpoint=search_endpoint,
            index_name=index_name,
            credential=search_credentials
        )
    
    upload_docs = []
    chunk_count = 0
    
    for idx, (url, content) in enumerate(data.items()):
        if content.get('status') != 'success':
            print(f"Skipping entry {idx+1}: status = {content.get('status')}")
            continue
        
        title = content.get('title', '')
        text = content.get('text', '')
        
        # Skip if no text content
        if not text:
            print(f"Skipping entry {idx+1}: no text content")
            continue
        
        # Strip the repeated site navigation / footer so chunks contain only the
        # real page body (see clean_searchlight_text for why this matters).
        text = clean_searchlight_text(text)
        if not text:
            print(f"Skipping entry {idx+1}: no content after stripping navigation")
            continue
        
        # Chunk the text if it's too long
        text_chunks = chunk_text(text)
        document_key = _document_key_from_url(url)
        
        if len(text_chunks) > 1:
            print(f"\nDocument {idx + 1} split into {len(text_chunks)} chunks (original length: {len(text)} chars)")
        
        # Create a document for each chunk
        for chunk_idx, text_chunk in enumerate(text_chunks):
            # Create unique ID from URL + chunk index
            raw_id = f"searchlight-{url}-chunk{chunk_idx}"
            doc_id = base64.urlsafe_b64encode(raw_id.encode()).decode()
            
            # Generate embedding content
            chunk_title = f"{title} (Part {chunk_idx + 1}/{len(text_chunks)})" if len(text_chunks) > 1 else title
            embedding_text = f"Title: {chunk_title}\n\n{text_chunk}"
            
            # Generate embeddings (even in test mode to show what's happening)
            chunk_count += 1
            print(f"Generating embedding for chunk {chunk_count} (doc {idx + 1}/{len(data)}, chunk {chunk_idx + 1}/{len(text_chunks)}, {len(text_chunk)} chars)...", end="\r")
            content_vector = embed(embedding_text)
            
            # Prepare document
            doc = {
                "id": doc_id,
                "document_name": "Searchlight 3.0 Documentation",
                "document_type": "searchlight_web_content",
                "smartnote_id": document_key,
                "url": url,
                "document_key": document_key,
                "chunk_index": chunk_idx,
                "chunk_count": len(text_chunks),
                "sheet": chunk_title,
                "rowNum": f"{idx}-{chunk_idx}",
                "indexed_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "content": f"Title: {chunk_title}\n\nURL: {url}\n\n{text_chunk}",
                "identifiers": [
                    {"type": "url", "id": url},
                    {"type": "document_key", "id": document_key},
                    {"type": "title", "id": title},
                    {"type": "chunk", "id": f"{chunk_idx + 1} of {len(text_chunks)}"}
                ],
                "content_vector": content_vector
            }
            
            # In test mode, show details for first 3 chunks
            if test_mode and len(upload_docs) < 3:
                print(f"\n--- Sample Document {len(upload_docs) + 1} ---")
                print(f"ID: {doc['id'][:50]}...")
                print(f"Title: {doc['sheet']}")
                print(f"URL: {doc['url'][:80]}...")
                print(f"Content length: {len(text_chunk)} characters")
                print(f"Embedding dimensions: {len(content_vector)}")
                print(f"Embedding sample (first 5 values): {content_vector[:5]}")
                print(f"Content preview: {text_chunk[:150]}...")
            
            upload_docs.append(doc)
    
    if test_mode:
        print(f"\n{'='*60}")
        print(f"TEST MODE: Would upload {len(upload_docs)} documents to index '{index_name}'")
        print(f"{'='*60}")
        print("\nTo actually upload, run without --test flag")
        return
    
    print(f"\nUploading {len(upload_docs)} documents to Azure AI Search...")
    
    # Upload in batches
    batch_size = 100
    for i in range(0, len(upload_docs), batch_size):
        batch = upload_docs[i:i + batch_size]
        search_client.upload_documents(documents=batch)
        print(f"Uploaded batch {i//batch_size + 1} ({len(batch)} documents)")
    
    print(f"\n✓ Successfully uploaded {len(upload_docs)} documents to index '{index_name}'")


def main():
    """
    Main processing function
    """
    parser = argparse.ArgumentParser(description='Process Searchlight content and upload to Azure AI Search')
    parser.add_argument('--test', action='store_true', help='Test mode: process without uploading')
    parser.add_argument('--create-index', action='store_true',
                        help='Create the index if it does not exist (first-time setup in a new environment).')
    parser.add_argument('--content-file', default=None,
                        help='Path to the scraped content JSON (overrides SEARCHLIGHT_CONTENT_FILE env var).')
    args = parser.parse_args()
    
    base_dir = os.path.dirname(os.path.abspath(__file__))
    json_file = (args.content_file
                 or os.getenv('SEARCHLIGHT_CONTENT_FILE')
                 or os.path.join(base_dir, 'searchlight_content.json'))
    print(f"Content file: {json_file}")
    
    if args.test:
        print("=" * 60)
        print("RUNNING IN TEST MODE - No uploads will be performed")
        print("=" * 60 + "\n")
    else:
        # Reindex IN PLACE: the index must already exist. We never create or
        # delete the index — we only clear its contents and restore them.
        # Exception: --create-index bootstraps a brand-new environment by
        # creating the index first (nothing to clear on a fresh index).
        if not index_exists(index_name):
            if args.create_index:
                print(f"Index '{index_name}' does not exist — creating it (--create-index).")
                create_index(index_name)
            else:
                print(f"Index '{index_name}' does not exist.")
                print("This script reindexes IN PLACE and will not create an index. "
                      "Re-run with --create-index for first-time setup. Aborting.")
                sys.exit(1)
        else:
            print(f"Index '{index_name}' exists. Reindexing in place (clear + restore)...")
            ensure_scoring_profile(index_name)
            clear_index(index_name)
    
    try:
        # Load JSON data
        data = process_searchlight_json(json_file)
        
        # Upload to Azure Search (or test)
        upload_to_search(data, test_mode=args.test)
        
    except Exception as e:
        print(f"Error: {e}")
        raise


if __name__ == "__main__":
    main()

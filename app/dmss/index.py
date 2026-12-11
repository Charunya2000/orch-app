# Import packages 
import json
import base64
from docx import Document
from docx.text.paragraph import Paragraph
from docx.table import Table
import hashlib
from datetime import datetime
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
    ComplexField,
    SearchableField,
    HnswAlgorithmConfiguration
)

from dotenv import load_dotenv
load_dotenv()

from app.config import Config
from app.dmss._embed import embed_text

global_config = Config()



# ENV Variables 
search_key = global_config.SEARCH_KEY
search_endpoint = global_config.SEARCH_ENDPOINT
index_name = "excel_idx"
index_name_docx = "dmss_001"
index_name_metadata = "dmss_metadata"               


# Search CREDENTILAS 
search_credentials = AzureKeyCredential(search_key)
index_client = SearchIndexClient(endpoint=search_endpoint, credential=search_credentials)


def index_exists(index):
    try:
        return index_client.get_index(index) is not None
    except Exception as e:
        if "NotFound" in str(e):
            return False
        print(f"Checking index existence: {e}")
        return False



def embed(text):
    return embed_text(content=text)


def creat_index(index_name=index_name):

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

    index = SearchIndex(name=index_name, fields=fields, vector_search=vector_search)
    index_client.create_index(index)

def creat_docx_index(index_name=index_name_docx):

    fields = [
        SimpleField(name="id", type=SearchFieldDataType.String, key=True),
        SearchableField(name="document_name", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="document_type", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="smartnote_id", type=SearchFieldDataType.String, filterable=True),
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
    print(f"INDEX {index_name} created")


def creat_metadata_index(index_name=index_name_metadata):
    """
    Creates the dmss_metadata index for storing rich formatting metadata
    from .docx letter files. Stores entire metadata as a single JSON string
    in metadata_content field - flexible for any metadata structure.
    """
    fields = [
        SimpleField(name="id",            type=SearchFieldDataType.String, key=True),
        SearchableField(name="document_name",  type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="document_type",  type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="smartnote_id",   type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="metadata_content", type=SearchFieldDataType.String),  # ← full JSON string
    ]

    # No vector search needed - metadata is retrieved by filter not similarity
    index = SearchIndex(name=index_name, fields=fields)
    index_client.create_index(index)
    print(f"INDEX {index_name} created")


def get_index_details(index_name=index_name):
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
    


def hash_text(text: str) -> str:
    return hashlib.sha256(text.strip().encode('utf-8')).hexdigest()


def get_excel_chunks(flat_json):
    chunks = []

    for idx, row in enumerate(flat_json):
        chunk_lines = [
            f"{key}: {value}"
            for key, value in row.items()
            if key not in ("document_name", "sheet_name", "smartnote_id", "identifiers")
            and str(key).strip().casefold() != "test case name"
        ]

        chunk_text = "\n".join(chunk_lines).strip()

        metadata = {
            "document_name": row.get("document_name"),
            "document_type": row.get("document_type"),
            "sheet": row.get("sheet_name"),
            "smartnote_id": row.get("smartnote_id"),
            "identifiers": row.get("identifiers", []),
            "rowNum": idx  
        }

        chunks.append({
            "text": chunk_text,
            "metadata": metadata
        })

    return chunks

def run_index(flat_json):
    from azure.search.documents import SearchClient
    from datetime import datetime, timezone

    search_client = SearchClient(
        endpoint=search_endpoint,
        index_name=index_name,
        credential=search_credentials
    )

    chunks = get_excel_chunks(flat_json)

    if not chunks:
        print("No data to index.")
        return

    document_name = chunks[0]["metadata"].get("document_name", "")
    smartnote_id = chunks[0]["metadata"].get("smartnote_id", "")
    document_type = chunks[0]["metadata"].get("document_type", "")

    print(f"Looking for existing docs with document_name: '{document_name}'")

    # Fetch existing entries for this document
    existing = search_client.search(
        search_text="*",
        filter=f"document_name eq '{document_name}' and smartnote_id eq '{smartnote_id}'",
        top=1000,
        select=["id"]
    )

    existing_ids = set(doc["id"] for doc in existing)

    new_ids = set()
    upload_docs = []

    for chunk in chunks:
        text = chunk["text"]
        metadata = chunk["metadata"]

        sheet_name = metadata.get("sheet", "")
        rowNum = str(metadata.get("rowNum", ""))
        smartnote_id = metadata.get("smartnote_id", "")

        raw_id = f"{document_name}-{sheet_name}-{rowNum}-{smartnote_id}"
        row_id = base64.urlsafe_b64encode(raw_id.encode()).decode()
        new_ids.add(row_id)

        doc = {
            "id": row_id,
            "document_name": document_name,
            "document_type": document_type,
            "smartnote_id": smartnote_id,
            "sheet": sheet_name,
            "rowNum": rowNum,
            "indexed_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "content": text,
            "identifiers": metadata.get("identifiers", []),
            "content_vector": embed(text)
        }

        upload_docs.append(doc)

    # Delete stale docs
    ids_to_delete = list(existing_ids - new_ids)
    # print("New row IDs:", new_ids)
    # print("Existing row IDs:", existing_ids)
    if ids_to_delete:
        print(f"Deleting {len(ids_to_delete)} stale rows")
        search_client.delete_documents(documents=[{"id": _id} for _id in ids_to_delete])
    else:
        print("No stale documents to delete")

    # Upload new/updated
    print(f"Uploading {len(upload_docs)} new rows")
    search_client.upload_documents(documents=upload_docs)
    

def clean_docx_text(text: str) -> str:
    if not text:
        return ""
    return " ".join(text.strip().split())


def clean_docx_header(header_text: str) -> str:
    h = clean_docx_text(header_text)
    if not h:
        return ""
    if "\n" in h:
        h = h.split("\n")[0].strip()
    for sep in [" NOTE:", " Rules in", " Usage condition", " Default Display"]:
        if sep in h:
            h = h.split(sep)[0].strip()
    if len(h) > 40:
        h = h[:35].strip() + "..."
    return h


def get_docx_chunks(docx_path, document_name, document_type, smartnote_id):
    doc = Document(docx_path)
    chunks = []
    chunk_counter = 0

    for elem_idx, child in enumerate(doc.element.body):
        if child.tag.endswith('p'):
            p = Paragraph(child, doc)
            text = clean_docx_text(p.text)
            if not text:
                continue
            chunk_counter += 1
            chunks.append({
                "text": text,
                "metadata": {
                    "document_name": document_name,
                    "document_type": document_type,
                    "smartnote_id": smartnote_id,
                    "item_index": chunk_counter,
                    "item_type": "paragraph"
                }
            })
        elif child.tag.endswith('tbl'):
            tbl = Table(child, doc)
            if not tbl.rows:
                continue

            # Extract raw row texts and clean cells
            table_rows = []
            for row in tbl.rows:
                row_cells = []
                for cell in row.cells:
                    c_text = clean_docx_text(cell.text)
                    row_cells.append(c_text)
                # Deduplicate adjacent identical cells resulting from merged cells
                deduped = []
                for c in row_cells:
                    if not deduped or c != deduped[-1]:
                        deduped.append(c)
                if any(deduped):
                    table_rows.append(deduped)

            if not table_rows:
                continue

            max_cols = max(len(r) for r in table_rows)

            if max_cols == 1:
                # 1-column list (e.g., metadata / rules)
                for r_idx, row in enumerate(table_rows, start=1):
                    row_text = row[0]
                    if row_text:
                        chunk_counter += 1
                        chunks.append({
                            "text": row_text,
                            "metadata": {
                                "document_name": document_name,
                                "document_type": document_type,
                                "smartnote_id": smartnote_id,
                                "item_index": chunk_counter,
                                "item_type": "table_row"
                            }
                        })
            elif len(table_rows) <= 2 and max_cols <= 2:
                # Small 1-2 row key/value or header table
                for r_idx, row in enumerate(table_rows, start=1):
                    row_text = " | ".join(c for c in row if c)
                    if row_text:
                        chunk_counter += 1
                        chunks.append({
                            "text": row_text,
                            "metadata": {
                                "document_name": document_name,
                                "document_type": document_type,
                                "smartnote_id": smartnote_id,
                                "item_index": chunk_counter,
                                "item_type": "table_row"
                            }
                        })
            else:
                # Multi-column table with headers
                start_row = 1
                table_title = ""
                header = table_rows[0]

                # Check if row 0 is a merged title spanning all columns
                if len(header) == 1 and len(table_rows) > 1:
                    table_title = header[0]
                    header = table_rows[1]
                    start_row = 2
                elif len(set(header)) == 1 and len(table_rows) > 2:
                    table_title = header[0]
                    header = table_rows[1]
                    start_row = 2

                cleaned_headers = [clean_docx_header(h) for h in header]

                for r_idx, row in enumerate(table_rows[start_row:], start=start_row):
                    if not any(row):
                        continue
                    formatted_parts = []
                    if table_title:
                        formatted_parts.append(f"[{table_title}]")

                    if len(row) == 1:
                        formatted_parts.append(row[0])
                    else:
                        for h_idx, val in enumerate(row):
                            if val:
                                col_name = cleaned_headers[h_idx] if h_idx < len(cleaned_headers) and cleaned_headers[h_idx] else f"Col {h_idx+1}"
                                formatted_parts.append(f"{col_name}: {val}")

                    row_text = " | ".join(formatted_parts) if formatted_parts else " | ".join(c for c in row if c)
                    if row_text:
                        chunk_counter += 1
                        chunks.append({
                            "text": row_text,
                            "metadata": {
                                "document_name": document_name,
                                "document_type": document_type,
                                "smartnote_id": smartnote_id,
                                "item_index": chunk_counter,
                                "item_type": "table_row"
                            }
                        })
    return chunks

def run_docx_index(docx_path, document_name, document_type, smartnote_id):
    search_client = SearchClient(
        endpoint=search_endpoint,
        index_name=index_name_docx,
        credential=search_credentials
    )

    print(f"Indexing documents to index {index_name}")

    print(f"Using search endpoint: {search_endpoint}")

    chunks = get_docx_chunks(docx_path, document_name, document_type, smartnote_id)
    if not chunks:
        print("No data to index.")
        return

    document_name = chunks[0]["metadata"]["document_name"]
    document_type = chunks[0]["metadata"]["document_type"]
    smartnote_id = chunks[0]["metadata"]["smartnote_id"]

    print(f"Checking existing docs with document_name: '{document_name}' and smartnote_id: '{smartnote_id}'")

    existing = search_client.search(
        search_text="*",
        filter=f"document_name eq '{document_name}' and smartnote_id eq '{smartnote_id}'",
        top=1000,
        select=["id"]
    )

    existing_ids = set(doc["id"] for doc in existing)
    new_ids = set()
    upload_docs = []

    for chunk in chunks:
        text = chunk["text"]
        meta = chunk["metadata"]

        # create stable unique id per paragraph / table item
        item_idx = meta.get("item_index", meta.get("para_index", 1))
        raw_id = f"{document_name}-item-{item_idx}-{smartnote_id}"
        doc_id = base64.urlsafe_b64encode(raw_id.encode()).decode()
        new_ids.add(doc_id)

        doc = {
            "id": doc_id,
            "document_name": document_name,
            "document_type": document_type,
            "smartnote_id": smartnote_id,
            "content": text,
            "content_vector": embed(text),
        }
        upload_docs.append(doc)

    # Delete stale docs
    ids_to_delete = list(existing_ids - new_ids)
    if ids_to_delete:
        print(f"Deleting {len(ids_to_delete)} stale docs")
        search_client.delete_documents(documents=[{"id": _id} for _id in ids_to_delete])
    else:
        print("No stale docs to delete")

    # Upload new docs
    print(f"Uploading {len(upload_docs)} docs")
    search_client.upload_documents(documents=upload_docs)


def run_metadata_index(
    document_name: str,
    document_type: str,
    smartnote_id: str,
    metadata: dict                                   # ← full metadata dict from python-docx
):
    """
    Stores extracted .docx formatting metadata into dmss_metadata index.
    Follows same upsert pattern as run_docx_index().
    metadata dict is stored as a single JSON string in metadata_content.
    """
    search_client = SearchClient(
        endpoint=search_endpoint,
        index_name=index_name_metadata,
        credential=search_credentials
    )

    # Stable unique id per document per smartnote
    raw_id = f"{smartnote_id}_{document_name}"
    doc_id = base64.urlsafe_b64encode(raw_id.encode()).decode()

    print(f"[METADATA] Checking existing metadata for '{document_name}'")

    # Check if already exists
    existing = search_client.search(
        search_text="*",
        filter=f"document_name eq '{document_name}' and smartnote_id eq '{smartnote_id}'",
        top=1,
        select=["id"]
    )
    existing_ids = set(doc["id"] for doc in existing)

    # Delete stale if exists (in case metadata changed on re-upload)
    if existing_ids:
        print(f"[METADATA] Replacing existing metadata for '{document_name}'")
        search_client.delete_documents(documents=[{"id": _id} for _id in existing_ids])

    # Upload new metadata doc
    doc = {
        "id":               doc_id,
        "document_name":    document_name,
        "document_type":    document_type,
        "smartnote_id":     smartnote_id,
        "metadata_content": json.dumps(metadata)     # ← entire metadata as JSON string
    }

    search_client.upload_documents(documents=[doc])
    print(f"[METADATA] Uploaded metadata for '{document_name}' with id: {doc_id}")


def del_index(index_name=index_name):
    index_client.delete_index(index_name)
    print(f"Index '{index_name}' deleted.")


def del_metadata_index(index_name=index_name_metadata):
    index_client.delete_index(index_name)
    print(f"Index '{index_name}' deleted.")


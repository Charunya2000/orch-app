"""
Create & populate Azure AI Search index for synthetic member data
─────────────────────────────────────────────────────────────────
Creates index:  medicare-companion-members-001
Each document = one member, keyed by MRN.

Usage:
    python -m app.MedicareCompanion.index_members --test     # dry-run
    python -m app.MedicareCompanion.index_members             # create + upload

The index stores a flattened text representation of each member
plus a vector embedding so the LLM can do hybrid search by MRN
or by natural-language description.
"""

import json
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
    SearchableField,
    SearchFieldDataType,
    VectorSearch,
    VectorSearchProfile,
    HnswAlgorithmConfiguration,
)

import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from app.config import Config

global_config = Config()

# ── Azure credentials ────────────────────────────────────────────────────────
search_key = global_config.SEARCH_KEY
search_endpoint = global_config.SEARCH_ENDPOINT
openai_endpoint = global_config.AZURE_OPENAI_ENDPOINT
openai_key = global_config.AZURE_OPENAI_API_KEY
api_version = global_config.AZURE_OPENAI_API_VERSION
embedding_model = global_config.DEPLOYMENT_NAME_EMBED

INDEX_NAME = "medicare-companion-members-001"

search_cred = AzureKeyCredential(search_key)
index_client = SearchIndexClient(endpoint=search_endpoint, credential=search_cred)

openai_client = AzureOpenAI(
    azure_endpoint=openai_endpoint,
    api_key=openai_key,
    api_version=api_version,
)

# ── Path to synthetic data ───────────────────────────────────────────────────
MEMBERS_JSON = os.path.join(os.path.dirname(__file__), "synthetic_members.json")


# ── Helpers ──────────────────────────────────────────────────────────────────

def embed(text: str) -> list[float]:
    resp = openai_client.embeddings.create(input=text, model=embedding_model)
    return resp.data[0].embedding


def index_exists(name: str) -> bool:
    try:
        return index_client.get_index(name) is not None
    except Exception as e:
        if "NotFound" in str(e):
            return False
        print(f"  ⚠ Error checking index: {e}")
        return False


def create_index():
    """Create the members index with MRN as the key."""
    print(f"\nCreating index '{INDEX_NAME}'...")

    fields = [
        # MRN is the document key AND the ONLY full-text searchable field.
        # This ensures search_text="7890123" scores ONLY against MRN values.
        SearchField(name="mrn", type=SearchFieldDataType.String, key=True,
                    filterable=True, searchable=True),
        # All other metadata: SimpleField = returned in results but NOT scored
        SimpleField(name="member_name", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="region_code", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="status", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="date_of_birth", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="service_area", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="in_service_area", type=SearchFieldDataType.Boolean, filterable=True),
        SimpleField(name="entitlement_reason", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="election_period", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="enrollment_group", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="enrollment_mechanism", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="recommended_product", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="effective_date", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="lis_eligible", type=SearchFieldDataType.Boolean, filterable=True),
        SimpleField(name="coverage_start_date", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="indexed_date", type=SearchFieldDataType.DateTimeOffset, filterable=True, sortable=True),
        # Full member record as JSON (retrievable, NOT searchable)
        SimpleField(name="member_json", type=SearchFieldDataType.String),
        # Flattened text for vector search only (NOT full-text searchable)
        SimpleField(name="content", type=SearchFieldDataType.String),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            searchable=True,
            vector_search_dimensions=1536,
            vector_search_profile_name="member-vector-config",
        ),
    ]

    vector_search = VectorSearch(
        profiles=[VectorSearchProfile(name="member-vector-config", algorithm_configuration_name="member-hnsw")],
        algorithms=[HnswAlgorithmConfiguration(name="member-hnsw")],
    )

    index = SearchIndex(name=INDEX_NAME, fields=fields, vector_search=vector_search)
    index_client.create_index(index)
    print(f"✓ Index '{INDEX_NAME}' created successfully")


def flatten_member(mrn: str, m: dict) -> str:
    """Turn a member dict into readable text for embedding & full-text search."""
    parts = m.get("medicare_parts", {})
    addr = m.get("address", {})
    beq = m.get("beq_response", {})
    beq_d = beq.get("details", {})
    enroll = m.get("enrollment_request", {})
    prem = m.get("premium", {})

    lines = [
        f"MRN: {mrn}",
        f"Region: {m.get('region_code', 'N/A')}",
        f"Name: {m.get('member_name', 'N/A')}",
        f"DOB: {m.get('date_of_birth', 'N/A')}",
        f"Status: {m.get('status', 'N/A')}",
        f"Address: {addr.get('street', '')}, {addr.get('city', '')}, {addr.get('state', '')} {addr.get('zip', '')}",
        f"Service Area: {m.get('service_area', 'N/A')}",
        f"In Service Area: {'Yes' if m.get('in_service_area') else 'No'}",
        f"Eligibility Systems: {', '.join(m.get('eligibility_systems', []))}",
        f"Entitlement Reason: {m.get('entitlement_reason', 'N/A')}",
        f"Part A: {'Enrolled' if parts.get('part_a', {}).get('enrolled') else 'Not Enrolled'}",
        f"Part B: {'Enrolled' if parts.get('part_b', {}).get('enrolled') else 'Not Enrolled'}",
        f"Part C: {parts.get('part_c', {}).get('plan', 'N/A')}",
        f"Part D: {parts.get('part_d', {}).get('plan', 'N/A')}",
        f"Election Period: {m.get('election_period', 'N/A')}",
        f"Enrollment Group: {m.get('enrollment_group', 'N/A')}",
        f"Enrollment Mechanism: {m.get('enrollment_mechanism', 'N/A')}",
        f"Recommended Product: {m.get('recommended_product', 'N/A')}",
        f"Effective Date: {m.get('effective_date', 'N/A')}",
        f"BEQ Match: {'Yes' if beq.get('match') else 'No'}",
    ]
    if beq_d.get("mismatch_notes"):
        lines.append(f"BEQ Mismatch Notes: {beq_d['mismatch_notes']}")
    lines.append(f"Enrollment Complete: {'Yes' if enroll.get('complete') else 'No'}")
    if enroll.get("missing_items"):
        lines.append(f"Missing Items: {'; '.join(enroll['missing_items'])}")
    lines += [
        f"LIS Eligible: {m.get('lis_eligible', 'N/A')}",
        f"Monthly Premium: {prem.get('monthly_amount', 'N/A')}",
        f"Coverage Start: {m.get('coverage_start_date', 'N/A')}",
    ]
    return "\n".join(lines)


def build_documents(members: dict, test_mode: bool = False) -> list[dict]:
    """Build the list of search documents from synthetic_members.json."""
    docs = []
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for idx, (mrn, m) in enumerate(members.items(), 1):
        content = flatten_member(mrn, m)
        print(f"  Embedding member {idx}/{len(members)}: MRN={mrn} ({m.get('member_name')})...", end="\r")
        vector = embed(content)

        doc = {
            "mrn": mrn,
            "member_name": m.get("member_name", ""),
            "region_code": m.get("region_code", ""),
            "status": m.get("status", ""),
            "date_of_birth": m.get("date_of_birth", ""),
            "service_area": m.get("service_area", ""),
            "in_service_area": m.get("in_service_area", False),
            "entitlement_reason": m.get("entitlement_reason", ""),
            "election_period": m.get("election_period", ""),
            "enrollment_group": m.get("enrollment_group", ""),
            "enrollment_mechanism": m.get("enrollment_mechanism", ""),
            "recommended_product": m.get("recommended_product", ""),
            "effective_date": str(m.get("effective_date", "")),
            "lis_eligible": m.get("lis_eligible", False),
            "coverage_start_date": m.get("coverage_start_date", ""),
            "indexed_date": now,
            "member_json": json.dumps(m, indent=2),
            "content": content,
            "content_vector": vector,
        }
        docs.append(doc)

        if test_mode and idx <= 2:
            print(f"\n--- Sample Document (MRN={mrn}) ---")
            print(f"  Name: {m.get('member_name')}")
            print(f"  Status: {m.get('status')}")
            print(f"  Content length: {len(content)} chars")
            print(f"  Embedding dims: {len(vector)}")
            print(f"  Content preview:\n    {content[:200]}...\n")

    print()  # clear the \r line
    return docs


def upload_documents(docs: list[dict]):
    """Upload documents to the index in batches."""
    client = SearchClient(endpoint=search_endpoint, index_name=INDEX_NAME, credential=search_cred)
    batch_size = 100
    for i in range(0, len(docs), batch_size):
        batch = docs[i:i + batch_size]
        client.upload_documents(documents=batch)
        print(f"  Uploaded batch {i // batch_size + 1} ({len(batch)} documents)")
    print(f"\n✓ Successfully uploaded {len(docs)} members to index '{INDEX_NAME}'")


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Index synthetic member data into Azure AI Search")
    parser.add_argument("--test", action="store_true", help="Dry-run: embed but don't upload")
    args = parser.parse_args()

    print("=" * 60)
    print("MEDICARE COMPANION — Member Index Builder")
    print("=" * 60)

    # Load members
    print(f"\nLoading {MEMBERS_JSON}...")
    with open(MEMBERS_JSON, "r", encoding="utf-8") as f:
        members = json.load(f)
    print(f"  Found {len(members)} members\n")

    if args.test:
        print("⚠  TEST MODE — no index changes will be made\n")
    else:
        if not index_exists(INDEX_NAME):
            create_index()
        else:
            print(f"Index '{INDEX_NAME}' already exists.\n")

    docs = build_documents(members, test_mode=args.test)

    if args.test:
        print(f"TEST MODE: Would upload {len(docs)} documents to '{INDEX_NAME}'")
        print("Run without --test to actually upload.")
    else:
        upload_documents(docs)


if __name__ == "__main__":
    main()

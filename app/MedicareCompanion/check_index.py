"""Quick diagnostic — check index + doc count + upload one test doc."""
import sys, os, json
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))

from app.config import Config
from azure.core.credentials import AzureKeyCredential
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents import SearchClient

cfg = Config()
cred = AzureKeyCredential(cfg.SEARCH_KEY)
idx_client = SearchIndexClient(endpoint=cfg.SEARCH_ENDPOINT, credential=cred)

INDEX = "medicare-companion-members-001"

# 1) List all indexes
print("=== All indexes ===")
for idx in idx_client.list_indexes():
    print(f"  {idx.name}")

# 2) Check our index
try:
    info = idx_client.get_index(INDEX)
    print(f"\nIndex '{INDEX}' exists — {len(info.fields)} fields")
except Exception as e:
    print(f"\nIndex '{INDEX}' NOT FOUND: {e}")
    sys.exit(1)

# 3) Search for anything
sc = SearchClient(endpoint=cfg.SEARCH_ENDPOINT, index_name=INDEX, credential=cred)
results = sc.search(search_text="*", include_total_count=True, top=3)
print(f"\nTotal document count: {results.get_count()}")
for r in results:
    print(f"  mrn={r.get('mrn')}  name={r.get('member_name')}  status={r.get('status')}")

# 4) Try uploading a single test doc and check the result
from app.MedicareCompanion.index_members import embed

test_content = "MRN: TEST0000001\nName: Test User\nStatus: Active"
test_vector = embed(test_content)
test_doc = {
    "mrn": "TEST0000001",
    "member_name": "Test User",
    "region_code": "NCR",
    "status": "Active",
    "date_of_birth": "2000-01-01",
    "service_area": "Test",
    "in_service_area": True,
    "entitlement_reason": "Test",
    "election_period": "Test",
    "enrollment_group": "Test",
    "enrollment_mechanism": "Test",
    "recommended_product": "Test",
    "effective_date": "2026-01-01",
    "lis_eligible": False,
    "coverage_start_date": "2026-01-01",
    "indexed_date": "2026-04-01T00:00:00Z",
    "member_json": "{}",
    "content": test_content,
    "content_vector": test_vector,
}

print("\nUploading 1 test document...")
result = sc.upload_documents(documents=[test_doc])
for r in result:
    print(f"  key={r.key}  succeeded={r.succeeded}  status={r.status_code}  error={r.error_message}")

# 5) Search again
import time
time.sleep(2)
results2 = sc.search(search_text="*", include_total_count=True, top=3)
print(f"\nTotal document count after test upload: {results2.get_count()}")
for r in results2:
    print(f"  mrn={r.get('mrn')}  name={r.get('member_name')}")

"""Quick test: verify MRN-only search returns the correct member."""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from app.config import Config
from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient

cfg = Config()
sc = SearchClient(
    endpoint=cfg.SEARCH_ENDPOINT,
    index_name="medicare-companion-members-001",
    credential=AzureKeyCredential(cfg.SEARCH_KEY),
)

queries = [
    "7890123",
    "2233445",
    "What election period should be used to enroll 7890123?",
    "Is member GGA2233445 eligible?",
    "What are the BEQ discrepancies for 4455667?",
]

for q in queries:
    print(f"=== Search: {q} ===")
    results = list(sc.search(
        search_text=q,
        select=["mrn", "member_name", "election_period", "entitlement_reason"],
        top=3,
    ))
    if not results:
        print("  (no results)\n")
        continue
    for i, r in enumerate(results, 1):
        score = r.get("@search.score", 0)
        print(f"  #{i}  MRN={r['mrn']}  Name={r['member_name']}  Score={score:.4f}")
    print()

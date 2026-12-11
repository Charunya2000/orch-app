"""
Medicare Companion – Member Index Search
─────────────────────────────────────────
Searches the Azure AI Search index "medicare-companion-members-001"
for synthetic member data.

KEY DESIGN:  The user types a natural-language sentence such as
    "What election period should be used to enroll 7890123?"

This module:
  1. Extracts the MRN from the sentence using extract_mrn()
  2. Uses the MRN as a **filter** (exact match) — NOT as search text
  3. Uses the *question* part as search text + vector for relevance ranking

This avoids the full-text ranking problem where enrollment-heavy documents
out-score the correct MRN match.
"""

import os
import re
import json
import logging
from typing import Optional

from azure.search.documents import SearchClient
from azure.search.documents.models import VectorizedQuery
from azure.core.credentials import AzureKeyCredential
from openai import AzureOpenAI

import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from app.config import Config

global_config = Config()
logger = logging.getLogger(__name__)

# ── Azure AI Search client – Members index ───────────────────────────────────

INDEX_NAME = "medicare-companion-members-001"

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

embedding_model = global_config.DEPLOYMENT_NAME_EMBED


# ── MRN extraction (same logic as router.py) ────────────────────────────────

_VALID_REGION_PREFIXES = {"NCR", "SCR", "MAS", "HAW", "COL", "NWR", "GGA"}
_RE_ALPHA_MRN = re.compile(r'\b([A-Za-z]{3}\d{3,})\b')
_RE_NUMERIC_MRN = re.compile(r'\b(\d{7,})\b')


def _extract_mrn(text: str) -> Optional[str]:
    """
    Pull a bare MRN string from free text.
    Returns the MRN value used as the document key in the index,
    or None if no MRN is found.

    Examples:
        "enroll 7890123"       → "7890123"
        "enroll NCR7890123"    → "7890123"      (region stripped — key is digits only)
        "enroll GGA2233445"    → "2233445"
        "enroll MRN1223456"    → "1223456"      ("MRN" is not a region)
        "what is AEP?"         → None
    """
    # Try alpha-prefixed first (NCR12345, MRN12345, etc.)
    match_alpha = _RE_ALPHA_MRN.search(text)
    if match_alpha:
        raw = match_alpha.group(1).upper()
        prefix = raw[:3]
        if prefix in _VALID_REGION_PREFIXES:
            return raw[3:]                      # strip region → "12345"
        # Non-region prefix like "MRN" → strip all alpha, keep digits
        digits = re.sub(r'^[A-Za-z]+', '', raw)
        if digits:
            return digits

    # Try pure numeric (7+ digits)
    match_num = _RE_NUMERIC_MRN.search(text)
    if match_num:
        return match_num.group(0)

    return None


# ── Embedding helper ─────────────────────────────────────────────────────────

def _embed(text: str) -> list[float]:
    resp = openai_client.embeddings.create(input=text, model=embedding_model)
    return resp.data[0].embedding


# ── Public search function ───────────────────────────────────────────────────

def search_member(query: str) -> Optional[dict]:
    """
    Search the members index using the MRN from the user's query.

    Strategy:
      - If an MRN is detected → use `mrn eq '{mrn}'` as a FILTER
        and the full question as search text (hybrid: text + vector).
        This guarantees the correct member is returned.
      - If no MRN is detected → fall back to pure hybrid search
        across all members (less precise, but still useful).

    Returns the full member JSON dict, or None if no results.
    """
    mrn = _extract_mrn(query)

    if mrn:
        # ── Exact MRN filter ────────────────────────────────────────
        logger.info(f"search_member: MRN '{mrn}' extracted → using filter")
        query_vector = _embed(query)

        results = search_client.search(
            search_text=query,
            filter=f"mrn eq '{mrn}'",
            vector_queries=[
                VectorizedQuery(
                    vector=query_vector,
                    k_nearest_neighbors=3,
                    fields="content_vector",
                )
            ],
            select=["mrn", "member_name", "member_json"],
            top=1,
        )

        for r in results:
            member_json = r.get("member_json", "{}")
            logger.info(f"search_member: Found {r.get('member_name')} (MRN {r.get('mrn')})")
            return json.loads(member_json)

        logger.warning(f"search_member: MRN '{mrn}' not found in index")
        return None

    else:
        # ── No MRN → hybrid search across all members ──────────────
        logger.info("search_member: No MRN detected → hybrid search")
        query_vector = _embed(query)

        results = search_client.search(
            search_text=query,
            vector_queries=[
                VectorizedQuery(
                    vector=query_vector,
                    k_nearest_neighbors=3,
                    fields="content_vector",
                )
            ],
            select=["mrn", "member_name", "member_json"],
            top=1,
        )

        for r in results:
            member_json = r.get("member_json", "{}")
            logger.info(f"search_member: Best match = {r.get('member_name')} (MRN {r.get('mrn')})")
            return json.loads(member_json)

        return None


# ── CLI for quick testing ────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    print("=" * 60)
    print("  Member Search — type a question, get the right member")
    print("=" * 60)

    while True:
        try:
            q = input("\nQuery> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            break
        if not q:
            continue

        mrn = _extract_mrn(q)
        print(f"  Extracted MRN: {mrn or '(none)'}")

        member = search_member(q)
        if member:
            print(f"  ✓ Found: {member.get('member_name')} — MRN {member.get('mrn')}")
            print(f"    Status: {member.get('status')}")
            print(f"    Election Period: {member.get('election_period')}")
            print(f"    Enrollment Group: {member.get('enrollment_group')}")
            beq = member.get("beq_response", {})
            print(f"    BEQ Match: {'Yes' if beq.get('match') else 'No'}")
            if not beq.get("match"):
                notes = beq.get("details", {}).get("mismatch_notes", "")
                if notes:
                    print(f"    ⚠ {notes}")
        else:
            print("  ✗ No member found")

"""
Medicare Companion – Searchlight Index Retrieval (RAG)
──────────────────────────────────────────────────────
Searches the Azure AI Search index "medicare-companion-searchlight-001"
that was populated by process_searchlight.py.

This module is the RAG retrieval layer — it finds relevant Searchlight
documentation for a given query.  It has nothing to do with the
synthetic member dataset (see synthetic_data.py for MRN lookups).
"""

import os
import logging
from collections import OrderedDict
import re

import numpy as np
from azure.search.documents import SearchClient
from azure.search.documents.models import VectorizedQuery
from azure.core.credentials import AzureKeyCredential

import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from app.config import Config
# Query-time embeddings go through the Nexus OS gateway (same gateway the LLM
# calls use), NOT the Azure OpenAI endpoint directly. See app/MedicareCompanion/_llm.py.
from app.MedicareCompanion._llm import embed

global_config = Config()

logger = logging.getLogger(__name__)

# Azure AI Search client – Searchlight index
search_client = SearchClient(
    endpoint=global_config.SEARCH_ENDPOINT,
    index_name="medicare-companion-searchlight-001",
    credential=AzureKeyCredential(global_config.SEARCH_KEY)
)

# Log which search resource this environment is actually pointed at (endpoint
# only — never the key). If SEARCH_ENDPOINT is blank here, retrieval will
# silently return nothing; this line makes that obvious in the pod logs.
logger.info(
    "Medicare search client initialized – endpoint=%s index=%s key_present=%s",
    global_config.SEARCH_ENDPOINT or "(EMPTY!)",
    "medicare-companion-searchlight-001",
    bool(global_config.SEARCH_KEY),
)


def _escape_filter_value(value: str) -> str:
    return value.replace("'", "''")


def _display_title(sheet: str) -> str:
    return re.sub(r"\s*\(Part\s+\d+/\d+\)\s*$", "", sheet or "Untitled")


def _fetch_document_chunks(document_key: str, fallback_url: str = ""):
    """Fetch every chunk for one Searchlight page, in chunk order.

    Includes each chunk's own `content_vector` so callers can rank chunks by
    relevance to the query instead of blindly truncating a long document.
    """
    filters = []
    if document_key:
        filters.append(f"document_key eq '{_escape_filter_value(document_key)}'")
    if fallback_url:
        filters.append(f"url eq '{_escape_filter_value(fallback_url)}'")
        filters.append(f"smartnote_id eq '{_escape_filter_value(fallback_url)}'")

    for filter_clause in filters:
        try:
            results = list(search_client.search(
                search_text="*",
                filter=filter_clause,
                select=[
                    "sheet", "content", "url", "document_key",
                    "chunk_index", "chunk_count", "smartnote_id", "content_vector",
                ],
                order_by=["chunk_index asc"],
                top=200,
            ))
            if results:
                return results
        except Exception as exc:
            # Don't silently swallow: these are the source of the 400s seen in
            # the logs. The Azure HttpResponseError text includes the response
            # body (e.g. "The field 'document_key' is not filterable" or
            # "...not sortable"), which pinpoints the index-schema gap. Without
            # this, chunk expansion silently fails and callers fall back to the
            # single-chunk content with no trace of why.
            logger.warning(
                "Chunk-expansion search failed (filter=%s, order_by=chunk_index): %s",
                filter_clause, exc,
            )
            continue
    return []


def _cosine_similarity(a, b) -> float:
    va = np.asarray(a, dtype=float)
    vb = np.asarray(b, dtype=float)
    denom = (np.linalg.norm(va) * np.linalg.norm(vb)) or 1.0
    return float(np.dot(va, vb) / denom)


def _select_relevant_chunks(chunks: list, query_vector, max_chars: int) -> tuple:
    """
    Assemble a document's full text from its chunks, in READING ORDER, without
    ever cutting a chunk mid-sentence. If the whole document fits under
    `max_chars`, every chunk is included. If it doesn't, chunks are ranked by
    cosine similarity of their own embedding to the query embedding, and the
    highest-relevance chunks are kept (still re-sorted back into reading
    order) until the budget is used up — so a long DLP loses only its
    least-relevant sections instead of being blindly cut off partway through.

    Returns (joined_content, meta) where meta has total_chunks,
    included_chunks, and partial (True if any chunk was dropped).
    """
    usable = [c for c in chunks if (c.get("content") or "").strip()]
    if not usable:
        return "", {"total_chunks": 0, "included_chunks": 0, "partial": False}

    total_len = sum(len(c["content"].strip()) for c in usable) + 2 * (len(usable) - 1)
    if total_len <= max_chars or query_vector is None:
        content = "\n\n".join(c["content"].strip() for c in usable)
        return content, {
            "total_chunks": len(usable),
            "included_chunks": len(usable),
            "partial": False,
        }

    scored = []
    for c in usable:
        vec = c.get("content_vector")
        score = _cosine_similarity(query_vector, vec) if vec else 0.0
        scored.append((score, c))
    scored.sort(key=lambda pair: pair[0], reverse=True)

    selected = []
    running_len = 0
    for score, c in scored:
        text_len = len(c["content"].strip())
        if selected and running_len + text_len > max_chars:
            continue
        selected.append(c)
        running_len += text_len
        if running_len >= max_chars:
            break
    if not selected:
        selected = [scored[0][1]]

    selected_sorted = sorted(selected, key=lambda c: c.get("chunk_index", 0))
    content = "\n\n".join(c["content"].strip() for c in selected_sorted)
    return content, {
        "total_chunks": len(usable),
        "included_chunks": len(selected_sorted),
        "partial": len(selected_sorted) < len(usable),
    }


# Generous per-document character budget. Long DLPs are still fully included
# whenever possible; this only kicks in for the rare oversized document, and
# even then it keeps the most relevant sections rather than truncating.
DEFAULT_MAX_DOC_CHARS = 9000


def search_medicare_content(query: str, top_k: int = 5, max_doc_chars: int = DEFAULT_MAX_DOC_CHARS):
    """Search Searchlight content using hybrid search, then expand to full pages."""
    query_vector = embed(query)

    try:
        raw_results = search_client.search(
            search_text=query,
            vector_queries=[
                VectorizedQuery(
                    vector=query_vector,
                    k_nearest_neighbors=max(top_k * 5, 20),
                    fields="content_vector",
                )
            ],
            select=[
                "id",
                "sheet",
                "content",
                "url",
                "document_key",
                "chunk_index",
                "chunk_count",
                "smartnote_id",
                "document_type",
            ],
            scoring_profile="title-boost",
            top=max(top_k * 8, 40)
        )
    except Exception as exc:
        logger.warning("Searchlight retrieval fell back to legacy chunk mode: %s", exc)
        legacy_results = search_client.search(
            search_text=query,
            vector_queries=[
                VectorizedQuery(
                    vector=query_vector,
                    k_nearest_neighbors=top_k,
                    fields="content_vector",
                )
            ],
            select=["id", "sheet", "content", "smartnote_id", "document_type"],
            scoring_profile="title-boost",
            top=top_k,
        )
        return [{
            "title": r.get("sheet", "Untitled"),
            "content": r.get("content", ""),
            "url": r.get("smartnote_id", ""),
            "score": r.get("@search.score", 0),
        } for r in legacy_results]

    selected_docs = OrderedDict()
    for r in raw_results:
        document_key = r.get("document_key") or r.get("smartnote_id") or r.get("url")
        url = r.get("url") or r.get("smartnote_id", "")
        if not document_key:
            continue
        if document_key in selected_docs:
            continue
        selected_docs[document_key] = {
            "title": r.get("sheet", "Untitled"),
            "content": r.get("content", ""),
            "url": url,
            "score": r.get("@search.score", 0),
        }
        if len(selected_docs) >= top_k:
            break

    formatted = []
    for document_key, hit in selected_docs.items():
        chunks = _fetch_document_chunks(document_key, fallback_url=hit["url"])
        if not chunks:
            formatted.append({
                "title": _display_title(hit["title"]),
                "content": hit["content"],
                "url": hit["url"],
                "score": hit["score"],
                "document_key": document_key,
                "chunk_count": 1,
                "chunks_included": 1,
                "partial": False,
            })
            continue
        title = _display_title(chunks[0].get("sheet", "Untitled"))
        full_content, sel_meta = _select_relevant_chunks(chunks, query_vector, max_doc_chars)
        formatted.append({
            "title": title,
            "content": full_content,
            "url": chunks[0].get("url") or chunks[0].get("smartnote_id") or hit["url"],
            "score": hit["score"],
            "document_key": document_key,
            "chunk_count": sel_meta["total_chunks"],
            "chunks_included": sel_meta["included_chunks"],
            "partial": sel_meta["partial"],
        })
    return formatted

"""
Medicare Companion – Synthetic Member Data
───────────────────────────────────────────
Loads synthetic / test member records from Azure Blob Storage.
This is the MRN-keyed dataset, completely separate from the
Searchlight documentation index used for RAG retrieval.

Container : medicare-companion-synthetic-data
Blob      : synthetic_members.json

The blob is a single JSON object keyed by MRN (digits only):
{
  "123456": { "mrn": "123456", "region_code": "NCR", … },
  "987654": { … },
  …
}

Lookup flow:
  1.  Download + cache the full synthetic_members.json on first call.
  2.  Look up by member_mrn key.
"""

import json
import os
import logging

from azure.storage.blob import BlobServiceClient
from azure.core.exceptions import ResourceNotFoundError

import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from app.config import Config

global_config = Config()
logger = logging.getLogger(__name__)

SYNTHETIC_DATA_CONTAINER = "medicare-companion-synthetic-data"
SYNTHETIC_DATA_BLOB = "synthetic_members.json"

# In-memory cache so we only download the blob once per process
_member_cache: dict | None = None


# ── helpers ──────────────────────────────────────────────────────────────────

def _load_all_members() -> dict:
    """Download and cache the full synthetic_members.json blob."""
    global _member_cache
    if _member_cache is not None:
        return _member_cache

    blob_service_client = BlobServiceClient.from_connection_string(
        global_config.AZURE_BLOB_STRING
    )
    container_client = blob_service_client.get_container_client(SYNTHETIC_DATA_CONTAINER)
    try:
        blob_client = container_client.get_blob_client(SYNTHETIC_DATA_BLOB)
        blob_data = blob_client.download_blob().readall()
        _member_cache = json.loads(blob_data)
        logger.info(
            f"Loaded {len(_member_cache)} members from "
            f"{SYNTHETIC_DATA_CONTAINER}/{SYNTHETIC_DATA_BLOB}"
        )
        return _member_cache
    except ResourceNotFoundError:
        logger.warning(
            f"Blob not found: {SYNTHETIC_DATA_CONTAINER}/{SYNTHETIC_DATA_BLOB}"
        )
        _member_cache = {}
        return _member_cache
    except Exception as e:
        logger.exception(
            f"Error loading {SYNTHETIC_DATA_CONTAINER}/{SYNTHETIC_DATA_BLOB}: {e}"
        )
        _member_cache = {}
        return _member_cache


# ── public API ───────────────────────────────────────────────────────────────

def get_synthetic_member_data(mrn: str, region_code: str) -> dict:
    """
    Look up a synthetic member record by MRN.

    The blob is a flat dict keyed by MRN (digits only).
    region_code is accepted for logging but the lookup is purely by MRN.

    Returns empty dict when nothing is found.
    """
    all_members = _load_all_members()
    member = all_members.get(mrn, {})
    if member:
        logger.info(f"Found synthetic data for MRN={mrn}")
    else:
        logger.warning(f"No synthetic data found for MRN={mrn}, region={region_code}")
    return member


def list_synthetic_members() -> list:
    """List all MRN keys in the synthetic dataset."""
    return list(_load_all_members().keys())

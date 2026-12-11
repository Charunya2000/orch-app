"""
WLS Timestamp Writer — FastAPI router
--------------------------------------
Experiment endpoint that WLS calls on cron schedule.

What it does:
  1. Captures current UTC timestamp.
  2. Writes a plain-text file to Azure Blob Storage:
        container : hptsapis
        blob path : wls/test/test_<timestamp>.txt
        content   : WLS test job fired at <timestamp>

Returns 200 immediately; blob upload runs in background so WLS
thread is never blocked (WLS times out after ~1 minute).
"""

import logging
from datetime import datetime, timezone

from azure.storage.blob import BlobServiceClient
from fastapi import APIRouter, BackgroundTasks

logger = logging.getLogger(__name__)

wls_router = APIRouter()

BLOB_CONTAINER = "hptsapis"
BLOB_PREFIX    = "wls/test"


def _get_blob_conn_str() -> str:
    from app.config import Config
    return Config.AZURE_BLOB_STRING


def _upload_test_file(timestamp: str) -> None:
    """Upload test_<timestamp>.txt to hptsapis/wls/test/."""
    blob_name = f"{BLOB_PREFIX}/test_{timestamp}.txt"
    content   = (
        f"WLS test job fired at {timestamp} UTC\n"
        f"Experiment: feature/scheduler-01\n"
        f"Status: success\n"
    )
    try:
        conn_str = _get_blob_conn_str()
        client   = BlobServiceClient.from_connection_string(conn_str)
        blob     = client.get_blob_client(container=BLOB_CONTAINER, blob=blob_name)
        blob.upload_blob(content.encode("utf-8"), overwrite=True)
        logger.info("WLS test file uploaded: %s", blob_name)
    except Exception as exc:
        logger.error("WLS blob upload failed [%s]: %s", blob_name, exc)


# ── Endpoints ────────────────────────────────────────────────────────────────

@wls_router.post("/run")
async def wls_run(background_tasks: BackgroundTasks):
    """
    WLS-callable endpoint.
    Accepts the scheduled trigger, returns 200 immediately,
    and uploads the test file in the background.
    """
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    background_tasks.add_task(_upload_test_file, ts)
    logger.info("WLS trigger received — queued upload for %s", ts)
    return {"status": "accepted", "timestamp": ts, "blob_prefix": BLOB_PREFIX}


@wls_router.get("/history")
async def wls_history(limit: int = 20):
    """List the most recent test files in hptsapis/wls/test/."""
    try:
        conn_str = _get_blob_conn_str()
        client   = BlobServiceClient.from_connection_string(conn_str)
        container = client.get_container_client(BLOB_CONTAINER)
        blobs = [
            {"name": b.name, "last_modified": b.last_modified.isoformat() if b.last_modified else None}
            for b in container.list_blobs(name_starts_with=BLOB_PREFIX)
        ]
        blobs.sort(key=lambda x: x["name"], reverse=True)
        return {"count": len(blobs), "files": blobs[:limit]}
    except Exception as exc:
        logger.error("WLS history list failed: %s", exc)
        return {"error": str(exc)}

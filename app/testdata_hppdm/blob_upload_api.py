import os
import uuid
import logging
from typing import List, Optional

from fastapi import APIRouter, File, Form, UploadFile, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from azure.storage.blob import BlobServiceClient, ContentSettings
from azure.core.exceptions import AzureError

import app.config as config

global_config = config.Config()

logger = logging.getLogger(__name__)

router = APIRouter()

# ── Azure client ─────────────────────────────────────────────────────────────

def get_blob_service_client() -> BlobServiceClient:
    conn_str = global_config.AZURE_BLOB_STRING
    if not conn_str:
        raise RuntimeError("AZURE_BLOB_STRING is not set in the configuration")
    return BlobServiceClient.from_connection_string(conn_str)


# ── Response schemas ──────────────────────────────────────────────────────────

class UploadedFile(BaseModel):
    original_filename: str
    blob_name: str
    blob_url: str
    size_bytes: int
    content_type: str


class UploadResponse(BaseModel):
    success: bool
    container: str
    folder: str
    uploaded_files: List[UploadedFile]
    message: Optional[str] = None


# ── Endpoint ──────────────────────────────────────────────────────────────────

@router.post("/blob_upload", response_model=UploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_files_to_blob(
    files: List[UploadFile] = File(..., description="One or more files to upload"),
    container: str = Form(..., description="Azure Blob container name"),
    folder: str = Form("", description="Virtual folder path inside container, e.g. 'jobs/2026/march'"),
    overwrite: bool = Form(True, description="Overwrite if blob already exists"),
):
    """
    Upload one or more files to a specified Azure Blob container/folder.
    """
    if not files:
        raise HTTPException(status_code=400, detail="No files provided")

    # Normalize folder path — strip leading/trailing slashes
    folder = folder.strip("/")

    try:
        blob_service = get_blob_service_client()
        container_client = blob_service.get_container_client(container)

        # Create container if it doesn't exist
        if not container_client.exists():
            container_client.create_container()
            logger.info(f"Created container: {container}")

    except AzureError as e:
        logger.error(f"Failed to connect to Azure Blob: {e}")
        raise HTTPException(status_code=503, detail=f"Azure Blob connection error: {str(e)}")

    uploaded: List[UploadedFile] = []

    for file in files:
        try:
            content = await file.read()
            file_size = len(content)

            # Build blob path: folder/filename (or just filename if no folder)
            safe_name = file.filename.replace(" ", "_")
            blob_name = f"{folder}/{safe_name}" if folder else safe_name

            blob_client = container_client.get_blob_client(blob_name)

            blob_client.upload_blob(
                content,
                overwrite=overwrite,
                content_settings=ContentSettings(content_type=file.content_type),
            )

            blob_url = blob_client.url
            logger.info(f"Uploaded {blob_name} ({file_size} bytes) → {container}")

            uploaded.append(UploadedFile(
                original_filename=file.filename,
                blob_name=blob_name,
                blob_url=blob_url,
                size_bytes=file_size,
                content_type=file.content_type or "application/octet-stream",
            ))

        except AzureError as e:
            logger.error(f"Failed to upload {file.filename}: {e}")
            raise HTTPException(
                status_code=500,
                detail=f"Failed to upload '{file.filename}': {str(e)}"
            )
        finally:
            await file.close()

    return UploadResponse(
        success=True,
        container=container,
        folder=folder or "/",
        uploaded_files=uploaded,
        message=f"{len(uploaded)} file(s) uploaded successfully",
    )
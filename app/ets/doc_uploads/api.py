"""FastAPI endpoints for ETS document uploads (Excel-focused in MVP)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Dict, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from .extractor import extract_chunks
from .models import ExcelIngestionResponse, IngestionOptions, IngestionSummary
from .planner import build_sheet_profiles

logger = logging.getLogger(__name__)

doc_uploads_router = APIRouter(prefix="/doc-uploads", tags=["ets-doc-uploads"])

SUPPORTED_EXTENSIONS = {".xlsx", ".xlsm", ".xltx", ".xltm"}


def _require_excel(filename: str) -> None:
    lower = filename.lower()
    if not any(lower.endswith(ext) for ext in SUPPORTED_EXTENSIONS):
        raise HTTPException(status_code=400, detail="Only Excel files are supported for MVP 1")


@doc_uploads_router.get("/health")
async def health() -> Dict[str, str]:
    return {
        "status": "healthy",
        "service": "ets-doc-uploads",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@doc_uploads_router.post("/chunks", response_model=ExcelIngestionResponse)
async def ingest_excel_chunks(
    file: UploadFile = File(..., description="Excel document (.xlsx, .xlsm)"),
    smartnote_id: Optional[str] = Form(default=None),
    target_chunk_tokens: int = Form(default=1000),
    max_scan_header_rows: int = Form(default=3),
    include_empty_sheets: bool = Form(default=False),
) -> ExcelIngestionResponse:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename is required")

    _require_excel(file.filename)

    try:
        workbook_bytes = await file.read()
        if not workbook_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty")

        options = IngestionOptions(
            target_chunk_tokens=target_chunk_tokens,
            max_scan_header_rows=max_scan_header_rows,
            include_empty_sheets=include_empty_sheets,
        )
        capture_time = datetime.now(timezone.utc).isoformat()

        sheet_profiles = build_sheet_profiles(workbook_bytes, options)
        chunks = extract_chunks(
            excel_bytes=workbook_bytes,
            source_file=file.filename,
            profiles=sheet_profiles,
            options=options,
            smartnote_id=smartnote_id,
            capture_time=capture_time,
        )

        warnings = []
        for profile in sheet_profiles:
            warnings.extend([f"{profile.sheet_name}: {note}" for note in profile.notes])

        processed_sheets = sum(1 for p in sheet_profiles if not p.is_empty)
        skipped_sheets = sum(1 for p in sheet_profiles if p.is_empty)
        total_records = sum(chunk.metadata.row_count for chunk in chunks)

        summary = IngestionSummary(
            source_file=file.filename,
            processed_at=datetime.now(timezone.utc),
            total_sheets=len(sheet_profiles),
            processed_sheets=processed_sheets,
            skipped_sheets=skipped_sheets,
            total_chunks=len(chunks),
            total_records=total_records,
            warnings=warnings,
        )

        return ExcelIngestionResponse(
            summary=summary,
            chunks=chunks,
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to process uploaded Excel document: %s", exc)
        raise HTTPException(status_code=500, detail=f"Excel ingestion failed: {exc}") from exc

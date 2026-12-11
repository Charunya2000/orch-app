"""Data models for ETS document upload ingestion."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class IngestionOptions(BaseModel):
    """Runtime options for chunk extraction."""

    target_chunk_tokens: int = Field(default=1000, ge=500, le=2000)
    max_scan_header_rows: int = Field(default=3, ge=1, le=50)
    include_empty_sheets: bool = Field(default=False)


class SheetProfile(BaseModel):
    """Per-sheet profile discovered during planning."""

    sheet_name: str
    is_empty: bool
    total_rows_scanned: int
    total_columns_detected: int
    header_row_index: Optional[int] = None
    inferred_columns: List[str] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)


class ChunkMetadata(BaseModel):
    """Metadata attached to each extracted chunk."""

    source_file: str
    sheet_name: str
    chunk_index: int
    start_row: int
    end_row: int
    header_row_index: Optional[int]
    row_count: int = 0
    token_count_estimate: int = 0
    smartnote_id: Optional[str] = None
    capture_time: Optional[str] = None


class DocumentChunk(BaseModel):
    """Structured chunk payload used for downstream retrieval/context."""

    id: str
    content: str
    metadata: ChunkMetadata


class IngestionSummary(BaseModel):
    """Top-level extraction summary."""

    source_file: str
    processed_at: datetime
    total_sheets: int
    processed_sheets: int
    skipped_sheets: int
    total_chunks: int
    total_records: int
    warnings: List[str] = Field(default_factory=list)


class ExcelIngestionResponse(BaseModel):
    """API response for Excel ingestion."""

    summary: IngestionSummary
    chunks: List[DocumentChunk]

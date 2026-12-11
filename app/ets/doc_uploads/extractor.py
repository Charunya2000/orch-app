"""Excel extraction pipeline producing structured, metadata-rich chunks."""

from __future__ import annotations

from io import BytesIO
from typing import Any, Dict, List, Sequence, Tuple
from uuid import uuid4

from openpyxl import load_workbook

from .models import (
    ChunkMetadata,
    DocumentChunk,
    IngestionOptions,
    SheetProfile,
)

MIN_CHUNK_TOKENS = 500
MAX_CHUNK_TOKENS = 2000
MAX_FOCUS_COLUMNS = 10


def _is_present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _as_cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value)


def _build_record(row: Sequence[Any], columns: List[str]) -> Dict[str, Any]:
    record: Dict[str, Any] = {}
    for idx, col in enumerate(columns):
        value = row[idx] if idx < len(row) else None
        record[col] = value
    return record


def _record_to_line(record: Dict[str, Any], max_cells: int = 18) -> str:
    pairs = []
    count = 0
    for key, value in record.items():
        if count >= max_cells:
            break
        if not _is_present(value):
            continue
        pairs.append(f"{key}: {_as_cell_text(value)}")
        count += 1
    return " | ".join(pairs)


def _truncate_value(value: Any, limit: int = 180) -> str:
    text = _as_cell_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _is_generic_column_name(column_name: str) -> bool:
    return column_name.lower().startswith("column_")


def _select_focus_columns(records: List[Tuple[int, Dict[str, Any]]], columns: List[str], max_columns: int = MAX_FOCUS_COLUMNS) -> List[str]:
    """Pick informative columns at runtime without schema-specific rules."""
    if not records or not columns:
        return []

    sample = records[: min(200, len(records))]
    scored: List[Tuple[float, str]] = []

    for col in columns:
        values = [record.get(col) for _, record in sample]
        present_values = [v for v in values if _is_present(v)]
        if not present_values:
            continue

        non_empty_ratio = len(present_values) / max(1, len(sample))
        normalized_values = [str(v).strip().lower() for v in present_values]
        unique_ratio = len(set(normalized_values)) / max(1, len(normalized_values))
        avg_len = sum(len(str(v)) for v in present_values) / len(present_values)

        # Prefer columns that are populated and discriminative; slightly de-prioritize very long free text.
        length_penalty = min(0.6, max(0.0, (avg_len - 120.0) / 400.0))
        generic_penalty = 0.2 if _is_generic_column_name(col) else 0.0

        score = (non_empty_ratio * 2.0) + (unique_ratio * 1.3) - length_penalty - generic_penalty
        scored.append((score, col))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [col for _, col in scored[:max_columns]]


def _build_structured_row_line(record: Dict[str, Any], focus_columns: List[str]) -> str:
    parts: List[str] = []
    for col in focus_columns:
        value = record.get(col)
        if not _is_present(value):
            continue
        parts.append(f"{col}: {_truncate_value(value, 220)}")
    return " | ".join(parts)


def _build_row_fallback_line(record: Dict[str, Any], columns: List[str]) -> str:
    line = _record_to_line(record, max_cells=min(12, len(columns)))
    return line if line else "(non-empty row)"


def _build_flat_fallback_line(record: Dict[str, Any], columns: List[str]) -> str:
    values: List[str] = []
    for col in columns:
        value = record.get(col)
        if _is_present(value):
            values.append(_truncate_value(value, 180))
        if len(values) >= 12:
            break
    return " | ".join(values) if values else "(non-empty row)"


def _estimate_tokens(text: str) -> int:
    # Pragmatic approximation for planning-sized chunking.
    return max(1, (len(text) + 3) // 4)


def _chunk_records_by_tokens(
    rows: List[Tuple[int, Dict[str, Any], str]],
    target_chunk_tokens: int,
    min_chunk_tokens: int = MIN_CHUNK_TOKENS,
    max_chunk_tokens: int = MAX_CHUNK_TOKENS,
) -> List[List[Tuple[int, Dict[str, Any], str]]]:
    """Chunk records by token budget without splitting any row across chunks."""
    chunks: List[List[Tuple[int, Dict[str, Any], str]]] = []
    current_chunk: List[Tuple[int, Dict[str, Any], str]] = []
    current_token_count = 0

    for row_idx, record, row_line in rows:
        if not row_line:
            row_line = "(non-empty row; see structured record fields)"

        row_tokens = _estimate_tokens(row_line)

        # Very long rows remain intact in their own chunk.
        if row_tokens >= max_chunk_tokens:
            if current_chunk:
                chunks.append(current_chunk)
                current_chunk = []
                current_token_count = 0
            chunks.append([(row_idx, record, row_line)])
            continue

        projected_tokens = current_token_count + row_tokens
        exceeded_max = current_chunk and projected_tokens > max_chunk_tokens
        reached_target = current_chunk and projected_tokens >= target_chunk_tokens and current_token_count >= min_chunk_tokens

        if exceeded_max or reached_target:
            chunks.append(current_chunk)
            current_chunk = []
            current_token_count = 0

        current_chunk.append((row_idx, record, row_line))
        current_token_count += row_tokens

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


def extract_chunks(
    *,
    excel_bytes: bytes,
    source_file: str,
    profiles: List[SheetProfile],
    options: IngestionOptions,
    smartnote_id: str | None,
    capture_time: str | None,
) -> List[DocumentChunk]:
    """Extract chunks from workbook using profile guidance."""
    workbook = load_workbook(filename=BytesIO(excel_bytes), read_only=True, data_only=True)
    chunks: List[DocumentChunk] = []

    profile_by_name = {p.sheet_name: p for p in profiles}

    for sheet_name in workbook.sheetnames:
        profile = profile_by_name[sheet_name]
        ws = workbook[sheet_name]

        if profile.is_empty and not options.include_empty_sheets:
            continue

        columns = profile.inferred_columns or ["column_1"]
        header_row_index = profile.header_row_index or 1

        records: List[Tuple[int, Dict[str, Any]]] = []
        for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if row_idx <= header_row_index:
                continue
            if not any(_is_present(cell) for cell in row):
                continue
            record = _build_record(row, columns)
            records.append((row_idx, record))

        if not records and not options.include_empty_sheets:
            continue

        inferred_failure = profile.header_row_index is None or all(_is_generic_column_name(c) for c in columns)
        focus_columns = _select_focus_columns(records, columns)

        render_mode = "structured"
        if inferred_failure:
            render_mode = "row_fallback"
        if not focus_columns:
            render_mode = "flat_fallback"

        row_payloads: List[Tuple[int, Dict[str, Any], str]] = []
        for row_idx, record in records:
            if render_mode == "structured":
                row_line = _build_structured_row_line(record, focus_columns)
                if not row_line:
                    row_line = _build_row_fallback_line(record, columns)
            elif render_mode == "row_fallback":
                row_line = _build_row_fallback_line(record, columns)
            else:
                row_line = _build_flat_fallback_line(record, columns)
            row_payloads.append((row_idx, record, row_line))

        for idx, record_chunk in enumerate(
            _chunk_records_by_tokens(row_payloads, options.target_chunk_tokens),
            start=1,
        ):
            start_row = record_chunk[0][0] if record_chunk else header_row_index
            end_row = record_chunk[-1][0] if record_chunk else header_row_index

            header_lines = [
                f"SHEET: {sheet_name}",
                f"ROWS: {start_row}-{end_row}",
                f"MODE: {render_mode}",
                f"COLUMNS: {' | '.join(columns)}",
            ]
            if smartnote_id:
                header_lines.append(f"SMARTNOTE_ID: {smartnote_id}")

            row_lines = [line for _, _, line in record_chunk]
            content = "\n".join(header_lines + row_lines)
            token_count = _estimate_tokens(content)

            chunk = DocumentChunk(
                id=str(uuid4()),
                content=content,
                metadata=ChunkMetadata(
                    source_file=source_file,
                    sheet_name=sheet_name,
                    chunk_index=idx,
                    start_row=start_row,
                    end_row=end_row,
                    header_row_index=header_row_index,
                    row_count=len(record_chunk),
                    token_count_estimate=token_count,
                    smartnote_id=smartnote_id,
                    capture_time=capture_time,
                ),
            )
            chunks.append(chunk)

    workbook.close()
    return chunks

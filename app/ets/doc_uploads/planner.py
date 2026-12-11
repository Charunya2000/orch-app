"""Workbook planning and metadata inference for robust Excel ingestion."""

from __future__ import annotations

from io import BytesIO
from typing import Any, Iterable, List, Optional, Sequence, Tuple

from openpyxl import load_workbook

from .models import IngestionOptions, SheetProfile


def _is_value_present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _normalize_header(value: Any, fallback_index: int) -> str:
    if not _is_value_present(value):
        return f"column_{fallback_index}"
    text = str(value).strip()
    return text if text else f"column_{fallback_index}"


def _dedupe_columns(columns: Sequence[str]) -> List[str]:
    seen = {}
    output: List[str] = []
    for column in columns:
        base = column
        counter = seen.get(base, 0)
        if counter == 0:
            output.append(base)
        else:
            output.append(f"{base}_{counter + 1}")
        seen[base] = counter + 1
    return output


def _score_header_candidate(row_values: Sequence[Any]) -> float:
    non_empty = [cell for cell in row_values if _is_value_present(cell)]
    if not non_empty:
        return 0.0

    text_cells = sum(1 for cell in non_empty if isinstance(cell, str))
    unique_cells = len({str(cell).strip().lower() for cell in non_empty if _is_value_present(cell)})
    non_empty_count = len(non_empty)

    # Favor rows that look like labels (mostly text and mostly unique values).
    return (non_empty_count * 1.5) + (text_cells * 1.0) + (unique_cells * 0.7)


def infer_sheet_header(sample_rows: Sequence[Tuple[int, Sequence[Any]]], max_scan_rows: int) -> Tuple[Optional[int], List[str], List[str]]:
    """Infer header row index (1-based) and normalized columns."""
    if not sample_rows:
        return None, [], ["Sheet contains no readable rows"]

    notes: List[str] = []
    upper_bound = min(max_scan_rows, len(sample_rows))

    best_idx: Optional[int] = None
    best_score = 0.0
    for idx in range(upper_bound):
        _, row = sample_rows[idx]
        score = _score_header_candidate(row)
        if score > best_score:
            best_score = score
            best_idx = idx

    if best_idx is None:
        notes.append("Header row could not be inferred; fallback column names applied")
        widest = max((len(r) for _, r in sample_rows), default=0)
        return None, [f"column_{i}" for i in range(1, widest + 1)], notes

    absolute_row_idx, raw_header = sample_rows[best_idx]
    normalized = [_normalize_header(v, i + 1) for i, v in enumerate(raw_header)]
    normalized = _dedupe_columns(normalized)

    if best_idx > 0:
        notes.append(f"Header inferred from row {absolute_row_idx} after scanning preamble rows")

    return absolute_row_idx, normalized, notes


def build_sheet_profiles(excel_bytes: bytes, options: IngestionOptions) -> List[SheetProfile]:
    """Build workbook-level extraction plan from sheet sampling."""
    workbook = load_workbook(filename=BytesIO(excel_bytes), read_only=True, data_only=True)

    profiles: List[SheetProfile] = []
    for sheet_name in workbook.sheetnames:
        ws = workbook[sheet_name]
        sampled_rows: List[Tuple[int, Sequence[Any]]] = []
        for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            sampled_rows.append((row_idx, row))
            if row_idx >= options.max_scan_header_rows:
                break

        non_empty_rows = [(idx, r) for idx, r in sampled_rows if any(_is_value_present(c) for c in r)]
        is_empty = len(non_empty_rows) == 0

        if is_empty:
            profiles.append(
                SheetProfile(
                    sheet_name=sheet_name,
                    is_empty=True,
                    total_rows_scanned=len(sampled_rows),
                    total_columns_detected=0,
                    inferred_columns=[],
                    notes=["Sheet is empty or contains only blank cells in sampled range"],
                )
            )
            continue

        header_row_index, columns, notes = infer_sheet_header(non_empty_rows, options.max_scan_header_rows)
        profiles.append(
            SheetProfile(
                sheet_name=sheet_name,
                is_empty=False,
                total_rows_scanned=len(sampled_rows),
                total_columns_detected=len(columns),
                header_row_index=header_row_index,
                inferred_columns=columns,
                notes=notes,
            )
        )

    workbook.close()
    return profiles

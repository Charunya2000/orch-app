"""
rule_parser.py
--------------
Reads the S2T WIP mapping spreadsheet and the manual SAMPLEDATA file, then
produces FieldRule objects for the requested universe. WIP fields are resolved
by header name so their worksheet positions can vary. An explicit col_map can
override the resolved positions when needed.
"""

import logging
import re
from typing import Dict, List, Optional

import pandas as pd

from app.CASA.models import FieldRule
from app.CASA.domain_rules import normalize_field_domain

logger = logging.getLogger(__name__)

_HEADER_ALIASES = {
    "universe": ("universe", "universe / table filter"),
    "output_field": ("target field name", "output field name"),
    "abbrv_field_name": ("abbrv field name", "abbreviated field name"),
    "max_length": ("length", "max length", "maximum length"),
    "column_order": ("column order",),
    "applies_report": ("applies to report",),
    "format_pattern": ("format", "format pattern"),
    "allowed_values": (
        "specific values allowed",
        "allowed values",
        "allowed values / code set",
    ),
    "rule_text_1": (
        "business validation rules",
        "business / validation rule text",
        "business validation rule",
    ),
    "auto_source": ("automated source mapping", "auto source", "automated source"),
    "manual_source": (
        "manual/amended source mapping",
        "manual source mapping",
        "manual source column name",
    ),
}

_REQUIRED_HEADERS = {"universe": "Universe", "output_field": "Target Field Name"}


class SpreadsheetSchemaError(ValueError):
    """Raised when a WIP worksheet lacks an unambiguous required header."""


def _normalize_header(value: object) -> str:
    return " ".join(str(value).strip().casefold().split())


def _resolve_column_map(
    columns: pd.Index,
    overrides: Optional[Dict[str, Optional[int]]] = None,
) -> Dict[str, Optional[int]]:
    header_indices: Dict[str, List[int]] = {}
    for idx, column in enumerate(columns):
        normalized = _normalize_header(column)
        # pandas adds numeric suffixes to duplicate Excel header names.
        normalized = re.sub(r"\.\d+$", "", normalized)
        if normalized:
            header_indices.setdefault(normalized, []).append(idx)

    resolved: Dict[str, Optional[int]] = {"rule_text_2": None}
    for key, aliases in _HEADER_ALIASES.items():
        matches = sorted(
            {
                idx
                for alias in aliases
                for idx in header_indices.get(_normalize_header(alias), [])
            }
        )
        if len(matches) > 1:
            raise SpreadsheetSchemaError(
                f"Ambiguous '{aliases[0]}' header: multiple matching columns were found."
            )
        resolved[key] = matches[0] if matches else None

    resolved.update(overrides or {})
    missing = [
        label for key, label in _REQUIRED_HEADERS.items() if resolved.get(key) is None
    ]
    if missing:
        raise SpreadsheetSchemaError(
            "Missing required WIP header(s): " + ", ".join(missing)
        )
    return resolved


def _cell(row: pd.Series, idx: Optional[int]) -> Optional[str]:
    """Return a stripped string from a row cell, or None if blank/NaN."""
    if idx is None:
        return None
    try:
        v = row.iloc[idx]
        if pd.isna(v):
            return None
        s = str(v).strip()
        return s if s else None
    except (IndexError, TypeError):
        return None


def _parse_max_length(raw: Optional[str]) -> Optional[int]:
    """Try to extract an integer max-length from a free-text cell."""
    if not raw:
        return None
    import re
    # Accept pure integers or patterns like "50 chars", "Max:100", "VARCHAR(50)"
    m = re.search(r"\b(\d{1,6})\b", raw)
    return int(m.group(1)) if m else None


def parse_wip_spreadsheet(
    wip_file: str,
    universe: str,
    tab_name: str = "CDAG_S2T_Mapping",
    col_map: Optional[Dict[str, Optional[int]]] = None,
    header_row: int = 0,
) -> List[FieldRule]:
    """
    Load the WIP xlsx, filter by universe, and return FieldRule objects for
    every row that has a MANUAL source column (col L) populated.

    Parameters
    ----------
    wip_file   : path to 2025_ODAG_CDAG_SLR_S2T_WIP.xlsx
    universe   : e.g. "CDAG_Table03_PYMT_D"
    tab_name   : worksheet name inside the workbook
    col_map    : optional 0-based column-index overrides for resolved headers
    header_row : 0-based row index of the header row (default 0)
    """
    logger.info("Loading WIP file: %s  tab: %s  universe: %s", wip_file, tab_name, universe)
    df = pd.read_excel(wip_file, sheet_name=tab_name, header=header_row, engine="openpyxl")
    cm = _resolve_column_map(df.columns, col_map)
    logger.debug("Resolved WIP column indexes: %s", cm)

    # Normalise all cells to string / None
    df = df.where(pd.notnull(df), None)

    # Filter to the exact requested universe, ignoring case and surrounding spaces.
    universe_col = df.iloc[:, cm["universe"]]
    mask = universe_col.astype(str).str.strip().str.upper() == universe.strip().upper()
    filtered = df[mask].reset_index(drop=True)

    if filtered.empty:
        logger.warning("No rows found for universe '%s' in tab '%s'.", universe, tab_name)
        return []

    logger.info("Found %d rows for universe '%s'.", len(filtered), universe)

    rules: List[FieldRule] = []

    for _, row in filtered.iterrows():
        auto_src = _cell(row, cm["auto_source"])
        manual_src = _cell(row, cm["manual_source"])

        # Skip rows that are AUTO-sourced only (Databricks) — nothing to generate
        if auto_src and not manual_src:
            logger.debug("Skipping AUTO-only field: %s", _cell(row, cm["output_field"]))
            continue

        # Must have an output field name
        field_name = _cell(row, cm["output_field"])
        if not field_name:
            continue

        abbrv_field_name = _cell(row, cm["abbrv_field_name"])

        # Source column defaults to the output field name when col L is absent
        source_col = manual_src or field_name

        # Collect raw rule text from all rule columns
        raw_rules: List[str] = []
        max_len_raw   = _cell(row, cm["max_length"])
        format_raw    = _cell(row, cm["format_pattern"])
        allowed_raw   = _cell(row, cm["allowed_values"])
        rule_raw      = _cell(row, cm["rule_text_1"])

        if max_len_raw:
            raw_rules.append(f"max_length: {max_len_raw}")
        if format_raw:
            raw_rules.append(f"format_pattern: {format_raw}")
        if allowed_raw:
            raw_rules.append(f"allowed_values: {allowed_raw}")
        if rule_raw:
            raw_rules.append(f"business_rule: {rule_raw}")

        # Parse deterministic fields where possible (LLM will refine later)
        max_length = _parse_max_length(max_len_raw)

        allowed_values = None
        if allowed_raw:
            # Expect comma-separated, pipe-separated, or semicolon-separated list
            import re
            parts = [p.strip() for p in re.split(r"[,|;]", allowed_raw) if p.strip()]
            if len(parts) > 1:
                allowed_values = parts

        rule = FieldRule(
            field_name=field_name,
            abbrv_field_name=abbrv_field_name or field_name,
            source_column=source_col,
            raw_rules=raw_rules,
            data_type="string",  # Will be refined by LLM
            max_length=max_length,
            format_pattern=format_raw.strip() if format_raw else None,
            allowed_values=allowed_values,
        )
        rules.append(normalize_field_domain(rule))

    logger.info("Parsed %d manual-source FieldRules.", len(rules))
    return rules


def load_sample_values(
    sample_file: str,
    field_rules: List[FieldRule],
    sheet_name: int = 0,
    max_examples: int = 5,
) -> List[FieldRule]:
    """
    Read the SAMPLEDATA xlsx, find each FieldRule's source_column, and attach
    up to max_examples real values as grounding context for the LLM.

    The sample file is expected to have a header row whose column names match
    the source_column values from the WIP Col L mapping.
    """
    logger.info("Loading sample data: %s", sample_file)
    try:
        df = pd.read_excel(sample_file, sheet_name=sheet_name, engine="openpyxl")
    except Exception as exc:
        logger.warning("Could not load sample file: %s", exc)
        return field_rules

    df_cols_lower = {c.strip().lower(): c for c in df.columns}

    for fr in field_rules:
        col_key = fr.source_column.strip().lower()
        matched_col = df_cols_lower.get(col_key)
        if matched_col:
            examples = (
                df[matched_col]
                .dropna()
                .astype(str)
                .unique()
                .tolist()[:max_examples]
            )
            fr.example_values = examples
            logger.debug("Field '%s' → source '%s' → %d examples", fr.field_name, fr.source_column, len(examples))
        else:
            logger.debug("Source column '%s' not found in sample file.", fr.source_column)

    return field_rules

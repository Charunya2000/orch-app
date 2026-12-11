"""
output_writer.py
----------------
Assembles GeneratedRow objects into a CSV file:

    • Columns match the target field layout from mapping rules
    • Two appended columns: scenario_type, rule_ref
"""

import logging
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

from app.CASA.models import FieldRule, GeneratedRow, RuleCard

logger = logging.getLogger(__name__)

# Columns appended to TestData sheet (CASA should ignore these)
_META_COLS = ["scenario_type", "rule_ref"]


def _ordered_source_columns(
    field_rules: List[FieldRule],
) -> List[str]:
    """
    Determine the column order for the TestData sheet.

    Returns output column header names in parse order.
    Prefers Abbrv Field Name from mapping; falls back to field_name.
    Column order matches the order in field_rules (which comes from the WIP spreadsheet).
    """
    # Use Abbrv Field Name for CSV header display.
    seen = set()
    cols = []
    for fr in field_rules:
        header_name = (fr.abbrv_field_name or fr.field_name or "").strip()
        if not header_name:
            continue
        if header_name not in seen:
            seen.add(header_name)
            cols.append(header_name)
    return cols


def _build_test_data_df(
    rows: List[GeneratedRow],
    ordered_cols: List[str],  # Header names (abbrv field names)
    field_rules: List[FieldRule],
) -> pd.DataFrame:
    """
    Build the TestData sheet DataFrame.
    
    Maps output header names to their source_column values.
    """
    # Build output header name → source_column lookup
    field_to_source: Dict[str, str] = {}
    for fr in field_rules:
        header_name = (fr.abbrv_field_name or fr.field_name or "").strip()
        if header_name and header_name not in field_to_source:
            field_to_source[header_name] = fr.source_column
    
    records = []
    for gr in rows:
        record: Dict[str, Any] = {}
        # Map each output header to its value from gr.values (keyed by source_column)
        for col in ordered_cols:
            source_col = field_to_source.get(col)
            record[col] = gr.values.get(source_col) if source_col else None
        record["scenario_type"] = gr.scenario_type
        record["rule_ref"]      = gr.rule_ref
        records.append(record)

    all_cols = ordered_cols + _META_COLS
    return pd.DataFrame(records, columns=all_cols)


def write_output(
    rows: List[GeneratedRow],
    field_rules: List[FieldRule],
    output_path: str,
) -> str:
    """
    Write TestData output as CSV.

    The CSV includes all generated rows with column order from field_rules,
    plus appended `scenario_type` (HAPPY/SAD) and `rule_ref` columns for traceability.

    Parameters
    ----------
    rows          : assembled GeneratedRow list
    field_rules   : FieldRule list (for column ordering — sample_file is not required)
    output_path   : destination .csv file path

    Returns
    -------
    Absolute path of the written file.
    """
    output_path = str(Path(output_path).resolve())
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)

    ordered_cols = _ordered_source_columns(field_rules)
    test_df      = _build_test_data_df(rows, ordered_cols, field_rules)

    logger.info("Writing CSV output → %s", output_path)
    logger.info("TestData CSV: %d rows × %d cols", len(test_df), len(test_df.columns))

    test_df.to_csv(output_path, index=False, encoding="utf-8")

    logger.info("Done. Output: %s", output_path)
    return output_path


def print_summary(
    rows: List[GeneratedRow],
    universe: str,
    rule_cards: List[RuleCard],
    output_path: str,
):
    """Print a summary table to stdout after generation completes."""
    happy = [r for r in rows if r.scenario_type == "HAPPY"]
    sad   = [r for r in rows if r.scenario_type == "SAD"]

    print("\n" + "=" * 70)
    print(f"  TEST DATA GENERATION COMPLETE")
    print("=" * 70)
    print(f"  Universe   : {universe}")
    print(f"  Fields     : {len(rule_cards)}")
    print(f"  Total rows : {len(rows)}")
    print(f"  HAPPY rows : {len(happy)}")
    print(f"  SAD rows   : {len(sad)}")
    print(f"  Output     : {output_path}")
    print("=" * 70)

    # Per-field breakdown
    print(f"\n  {'Field':<35} {'Source Column':<30} {'HAPPY':>5} {'SAD':>5}")
    print(f"  {'-'*35} {'-'*30} {'-'*5} {'-'*5}")

    field_stats: Dict[str, Dict[str, int]] = {}
    for r in rows:
        key = r.target_field
        if key not in field_stats:
            field_stats[key] = {"HAPPY": 0, "SAD": 0}
        field_stats[key][r.scenario_type] = field_stats[key].get(r.scenario_type, 0) + 1

    src_map = {card.field_name: card.source_column for card in rule_cards}

    for field_name, stats in field_stats.items():
        src = src_map.get(field_name, "")
        print(f"  {field_name:<35} {src:<30} {stats.get('HAPPY', 0):>5} {stats.get('SAD', 0):>5}")

    print()

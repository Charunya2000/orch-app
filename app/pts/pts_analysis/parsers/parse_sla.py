import re
import openpyxl
from typing import Dict, Any, List

def _extract_float(val: Any) -> float | None:
    """Extract the first numeric value from a cell — handles text like '6 for each of the three transaction'."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.match(r"^\s*([0-9]*\.?[0-9]+)", str(val).strip())
    return float(m.group(1)) if m else None

def parse_sla(file_path: str, throughput_scale_factor: float = 1.0) -> Dict[str, Any]:
    """
    Parse SLA Excel file and return per-transaction SLA thresholds.

    Args:
        file_path             : path to VVE_SLAs_...xlsx
        throughput_scale_factor: from runinfo (ss_duration_seconds / 3600)
                                 used to scale throughput target to actual test duration

    Returns:
        {
            "transactions": {
                "VVE_01_BFF_...": {
                    "transaction_name"        : str,
                    "url"                     : str,
                    "throughput_per_sec"      : float,   # raw from file
                    "throughput_per_hour"     : float,   # × 3600
                    "throughput_target_scaled": float,   # × 3600 × scale_factor
                    "response_time_sla_sec"   : float,   # stripped of "sec"
                },
                ...
            },
            "meta": {
                "total_transactions"     : int,
                "throughput_scale_factor": float,
                "source_file"            : str,
            }
        }
    """
    wb = openpyxl.load_workbook(file_path)
    ws = wb.active

    rows = list(ws.iter_rows(values_only=True))

    # ── validate headers ───────────────────────────────────────────────────────
    header_row = rows[0]
    print(f"[Debug] SLA file headers: {header_row}")
    print(f"[Debug] SLA file total rows (incl header): {len(rows)}")

    expected_headers = [
        "Transaction Name",
        "URLs",
        "Transaction per second",
        "Response time SLA (95th percentile)",
    ]
    for i, expected in enumerate(expected_headers):
        actual = header_row[i] if i < len(header_row) else None
        if actual != expected:
            print(f"[Warning] Header mismatch at col {i+1}: expected='{expected}' got='{actual}'")

    # ── column indices (derived from header row, not hardcoded) ───────────────
    col_map = {str(v).strip(): i for i, v in enumerate(header_row) if v is not None}
    print(f"[Debug] Column map: {col_map}")

    def col(name: str) -> int:
        for key, idx in col_map.items():
            if name.lower() in key.lower():
                return idx
        raise KeyError(f"Column not found: '{name}' in {list(col_map.keys())}")

    idx_name   = col("Transaction Name")
    idx_url    = col("URLs")
    idx_tps    = col("Transaction per second")
    idx_rt_sla = col("Response time SLA")

    # ── parse response time helper ─────────────────────────────────────────────
    def parse_rt_sla(value: Any) -> float:
        """
        Convert '6 sec', '2 Sec', '1.5 sec' → float seconds.
        Also handles plain numeric values.
        """
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        # strip 'sec' case-insensitive, strip whitespace
        cleaned = re.sub(r"(?i)\s*sec\s*", "", str(value)).strip()
        try:
            return float(cleaned)
        except ValueError:
            print(f"[Warning] Could not parse response time SLA: '{value}' → returning None")
            return None

    # ── parse rows ─────────────────────────────────────────────────────────────
    transactions: Dict[str, Dict[str, Any]] = {}

    for row_num, row in enumerate(rows[1:], start=2):
        # skip empty rows
        if not any(row):
            continue

        name   = row[idx_name]
        url    = row[idx_url]
        tps    = row[idx_tps]
        rt_sla = row[idx_rt_sla]

        if not name:
            print(f"[Warning] Row {row_num} has no transaction name, skipping: {row}")
            continue

        tps_val    = _extract_float(tps)          # was: float(tps) if tps is not None else None
        tph_val    = round(tps_val * 3600, 4) if tps_val is not None else None
        tph_scaled = round(tph_val * throughput_scale_factor, 4) if tph_val is not None else None
        rt_sla_val = parse_rt_sla(rt_sla)         # already safe

        transactions[str(name).strip()] = {
            "transaction_name"         : str(name).strip(),
            "url"                      : str(url).strip() if url else None,
            "throughput_per_sec"       : tps_val,
            "throughput_per_hour"      : tph_val,
            "throughput_target_scaled" : tph_scaled,   # compare against passed count
            "response_time_sla_sec"    : rt_sla_val,   # compare against 95th percentile
        }

    result = {
        "transactions": transactions,
        "meta": {
            "total_transactions"     : len(transactions),
            "throughput_scale_factor": throughput_scale_factor,
            "source_file"            : file_path,
        },
    }

    return result


def print_sla(sla: Dict[str, Any]) -> None:
    """Pretty print parsed SLA for validation."""
    meta = sla["meta"]
    txns = sla["transactions"]

    print("=" * 80)
    print("SLA FILE SUMMARY")
    print("=" * 80)
    print(f"  Source file          : {meta['source_file']}")
    print(f"  Total transactions   : {meta['total_transactions']}")
    print(f"  Scale factor applied : {meta['throughput_scale_factor']:.4f}")
    print()
    print(f"  {'Transaction Name':<60} {'RT SLA(s)':>9} {'TPS':>6} {'TPH':>8} {'Scaled TPH':>11}")
    print(f"  {'-'*60} {'-'*9} {'-'*6} {'-'*8} {'-'*11}")
    for name, t in txns.items():
        print(
            f"  {name:<60} "
            f"{str(t['response_time_sla_sec']):>9} "
            f"{str(t['throughput_per_sec']):>6} "
            f"{str(t['throughput_per_hour']):>8} "
            f"{str(t['throughput_target_scaled']):>11}"
        )
    print("=" * 80)
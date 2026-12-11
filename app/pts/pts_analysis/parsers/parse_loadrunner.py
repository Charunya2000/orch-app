import openpyxl
from typing import Dict, Any, Optional


def parse_duration_file(file_path: str) -> Dict[str, Any]:
    """
    Parse SteadyStateDuration.xlsx or FullDuration.xlsx.

    Headers (with trailing \\xa0 stripped):
        Transaction Name, Minimum, Average, Maximum,
        Std. Deviation, 95 Percent, Pass, Fail, Stop

    Response times are in seconds.

    Returns:
        {
            "transactions": {
                "VVE_01_...": {
                    "transaction_name": str,
                    "min_sec"         : float,
                    "avg_sec"         : float,
                    "max_sec"         : float,
                    "std_dev"         : float,
                    "p95_sec"         : float,   # 95th percentile
                    "pass_count"      : int,
                    "fail_count"      : int,
                    "stop_count"      : int,
                },
                ...
            },
            "meta": {
                "total_transactions": int,
                "source_file"       : str,
            }
        }
    """
    wb = openpyxl.load_workbook(file_path)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))

    # ── header row ─────────────────────────────────────────────────────────────
    raw_headers = rows[0]

    # strip \xa0 and whitespace from all headers
    headers = [str(h).strip().replace("\xa0", "").strip() if h else "" for h in raw_headers]
    print(f"[Debug] LoadRunner headers (cleaned): {headers}")

    # ── build column index map ─────────────────────────────────────────────────
    col_map = {name: i for i, name in enumerate(headers) if name}
    print(f"[Debug] Column map: {col_map}")

    def col(name: str) -> int:
        """Find column index by partial case-insensitive match."""
        for key, idx in col_map.items():
            if name.lower() in key.lower():
                return idx
        raise KeyError(f"Column not found: '{name}' in {list(col_map.keys())}")

    idx_name = col("Transaction Name")
    idx_min  = col("Minimum")
    idx_avg  = col("Average")
    idx_max  = col("Maximum")
    idx_std  = col("Std. Deviation")
    idx_p95  = col("95 Percent")
    idx_pass = col("Pass")
    idx_fail = col("Fail")
    idx_stop = col("Stop")

    # ── parse rows ─────────────────────────────────────────────────────────────
    def safe_float(val: Any) -> Optional[float]:
        try:
            return float(val) if val is not None else None
        except (ValueError, TypeError):
            return None

    def safe_int(val: Any) -> Optional[int]:
        try:
            return int(val) if val is not None else None
        except (ValueError, TypeError):
            return None

    transactions: Dict[str, Dict[str, Any]] = {}

    for row_num, row in enumerate(rows[1:], start=2):
        if not any(row):
            continue

        name = row[idx_name]
        if not name:
            print(f"[Warning] Row {row_num} has no transaction name, skipping")
            continue

        name = str(name).strip()

        transactions[name] = {
            "transaction_name": name,
            "min_sec"         : safe_float(row[idx_min]),
            "avg_sec"         : safe_float(row[idx_avg]),
            "max_sec"         : safe_float(row[idx_max]),
            "std_dev"         : safe_float(row[idx_std]),
            "p95_sec"         : safe_float(row[idx_p95]),
            "pass_count"      : safe_int(row[idx_pass]),
            "fail_count"      : safe_int(row[idx_fail]),
            "stop_count"      : safe_int(row[idx_stop]),
        }

    return {
        "transactions": transactions,
        "meta": {
            "total_transactions": len(transactions),
            "source_file"       : file_path,
        },
    }


def print_duration(data: Dict[str, Any]) -> None:
    """Pretty print parsed duration file for validation."""
    meta = data["meta"]
    txns = data["transactions"]

    print("=" * 100)
    print("LOADRUNNER DURATION FILE SUMMARY")
    print("=" * 100)
    print(f"  Source file        : {meta['source_file']}")
    print(f"  Total transactions : {meta['total_transactions']}")
    print()
    print(f"  {'Transaction Name':<60} {'P95(s)':>7} {'Pass':>8} {'Fail':>6} {'Stop':>6}")
    print(f"  {'-'*60} {'-'*7} {'-'*8} {'-'*6} {'-'*6}")
    for name, t in txns.items():
        print(
            f"  {name:<60} "
            f"{str(t['p95_sec']):>7} "
            f"{str(t['pass_count']):>8} "
            f"{str(t['fail_count']):>6} "
            f"{str(t['stop_count']):>6}"
        )
    print("=" * 100)
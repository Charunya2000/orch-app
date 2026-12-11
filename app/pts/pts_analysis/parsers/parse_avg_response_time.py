import csv
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List


def parse_avg_response_time(
    file_path: str,
    test_start_time: datetime,
    steady_state_start_time: datetime,
    steady_state_end_time: datetime,
) -> Dict[str, Any]:
    """
    Parse 'Raw Data - Average Transaction Response Time.csv'.

    Each row is a 9-second aggregated interval per transaction.
    Scenario Elapsed Time is seconds since test start → convert to actual timestamp.
    Filter to steady state window only.

    Returns:
        {
            "transactions": {
                "VVE_01_BFF_...": {
                    "transaction_name": str,
                    "timeseries": [
                        {
                            "elapsed_sec"  : int,       # scenario elapsed time
                            "timestamp"    : datetime,  # actual wall clock time
                            "avg_rt_sec"   : float,     # avg response time
                            "max_rt_sec"   : float,
                            "min_rt_sec"   : float,
                            "count"        : int,
                        },
                        ...
                    ],
                },
                ...
            },
            "meta": {
                "total_transactions"       : int,
                "total_rows_parsed"        : int,
                "total_rows_in_ss_window"  : int,
                "steady_state_start"       : datetime,
                "steady_state_end"         : datetime,
                "source_file"              : str,
            }
        }
    """
    # ── ensure test_start_time is timezone-aware ──────────────────────────────
    if test_start_time.tzinfo is None:
        test_start_time = test_start_time.replace(tzinfo=timezone.utc)
    if steady_state_start_time.tzinfo is None:
        steady_state_start_time = steady_state_start_time.replace(tzinfo=timezone.utc)
    if steady_state_end_time.tzinfo is None:
        steady_state_end_time = steady_state_end_time.replace(tzinfo=timezone.utc)

    transactions: Dict[str, Dict[str, Any]] = {}
    total_rows       = 0
    ss_window_rows   = 0

    with open(file_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)

        for row in reader:
            total_rows += 1

            # ── skip non-aggregated rows ───────────────────────────────────────
            if row.get("Vuser ID", "").strip() != "Aggregated Data":
                continue

            # ── only Pass transactions ─────────────────────────────────────────
            if row.get("Transaction End Status", "").strip() != "Pass":
                continue

            tx_name     = row["Transaction Name"].strip()
            # strip commas from elapsed time: "1,008" → "1008"
            elapsed_str = row["Scenario Elapsed Time"].strip().replace(",", "")
            elapsed_sec = int(float(elapsed_str))
            timestamp   = test_start_time + timedelta(seconds=elapsed_sec)

            # ── filter to steady state window ──────────────────────────────────
            if not (steady_state_start_time <= timestamp <= steady_state_end_time):
                continue

            ss_window_rows += 1

            point = {
                "elapsed_sec" : elapsed_sec,
                "timestamp"   : timestamp,
                "avg_rt_sec"  : _safe_float(row.get("Transaction Response Time")),
                "max_rt_sec"  : _safe_float(row.get("Aggregated Maximum")),
                "min_rt_sec"  : _safe_float(row.get("Aggregated Minimum")),
                "count"       : _safe_int(row.get("Count")),
            }

            if tx_name not in transactions:
                transactions[tx_name] = {
                    "transaction_name": tx_name,
                    "timeseries"      : [],
                }
            transactions[tx_name]["timeseries"].append(point)

    # ── sort each timeseries by elapsed time ──────────────────────────────────
    for tx in transactions.values():
        tx["timeseries"].sort(key=lambda p: p["elapsed_sec"])

    print(f"[Debug] CSV total rows       : {total_rows}")
    print(f"[Debug] Rows in SS window    : {ss_window_rows}")
    print(f"[Debug] Unique transactions  : {len(transactions)}")

    return {
        "transactions": transactions,
        "meta": {
            "total_transactions"      : len(transactions),
            "total_rows_parsed"       : total_rows,
            "total_rows_in_ss_window" : ss_window_rows,
            "steady_state_start"      : steady_state_start_time,
            "steady_state_end"        : steady_state_end_time,
            "source_file"             : file_path,
        },
    }


def print_avg_response_time(data: Dict[str, Any], max_points: int = 3) -> None:
    """Pretty print parsed timeseries — shows first N points per transaction."""
    meta = data["meta"]
    txns = data["transactions"]

    print("=" * 90)
    print("AVG RESPONSE TIME TIMESERIES SUMMARY")
    print("=" * 90)
    print(f"  Source file          : {meta['source_file']}")
    print(f"  Total transactions   : {meta['total_transactions']}")
    print(f"  Rows in SS window    : {meta['total_rows_in_ss_window']}")
    print(f"  SS window            : {meta['steady_state_start']} → {meta['steady_state_end']}")
    print()

    for name, tx in txns.items():
        ts = tx["timeseries"]
        print(f"  {name}  ({len(ts)} intervals)")
        for pt in ts[:max_points]:
            print(
                f"    elapsed={pt['elapsed_sec']:>5}s  "
                f"ts={pt['timestamp'].strftime('%H:%M:%S')}  "
                f"avg={pt['avg_rt_sec']}s  "
                f"max={pt['max_rt_sec']}s  "
                f"count={pt['count']}"
            )
        if len(ts) > max_points:
            print(f"    ... {len(ts) - max_points} more intervals")
    print("=" * 90)


# ── helpers ────────────────────────────────────────────────────────────────────
def _safe_float(val: Any) -> float:
    try:
        # also strip commas from numeric strings
        if isinstance(val, str):
            val = val.replace(",", "")
        return float(val) if val is not None else None
    except (ValueError, TypeError):
        return None


def _safe_int(val: Any) -> int:
    try:
        if isinstance(val, str):
            val = val.replace(",", "")
        return int(float(val)) if val is not None else None
    except (ValueError, TypeError):
        return None
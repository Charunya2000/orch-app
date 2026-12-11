from typing import Dict, Any, List
from datetime import datetime

def _group_into_windows(points: List[Dict], gap_sec: int = 120) -> List[Dict]:
    """Group consecutive breach points (within gap_sec) into time windows."""
    if not points:
        return []
    sorted_pts = sorted(points, key=lambda p: p["timestamp"])
    windows    = []
    w_start    = sorted_pts[0]["timestamp"]
    w_end      = sorted_pts[0]["timestamp"]
    w_max_rt   = sorted_pts[0]["avg_rt_sec"]
    w_count    = 1

    for pt in sorted_pts[1:]:
        gap = (pt["timestamp"] - w_end).total_seconds()
        if gap <= gap_sec:
            w_end    = pt["timestamp"]
            w_max_rt = max(w_max_rt, pt["avg_rt_sec"])
            w_count += 1
        else:
            windows.append({
                "start_abs"  : w_start,
                "end_abs"    : w_end,
                "max_rt_sec" : w_max_rt,
                "point_count": w_count,
            })
            w_start  = pt["timestamp"]
            w_end    = pt["timestamp"]
            w_max_rt = pt["avg_rt_sec"]
            w_count  = 1

    windows.append({
        "start_abs"  : w_start,
        "end_abs"    : w_end,
        "max_rt_sec" : w_max_rt,
        "point_count": w_count,
    })
    return windows


def find_degradation_windows(
    avg_rt             : Dict[str, Any],
    sla                : Dict[str, Any],
    name_map           : Dict[str, str],
    elevated_threshold : float = 0.80,
    breach_threshold   : float = 1.0,
    window_gap_sec     : int   = 120,
) -> Dict[str, Any]:
    sla_txns    = sla["transactions"]
    avg_rt_txns = avg_rt["transactions"]
    results: Dict[str, Dict[str, Any]] = {}

    for sla_name, sla_data in sla_txns.items():
        ss_name = name_map.get(sla_name)
        if not ss_name:
            continue
        ts_data = avg_rt_txns.get(ss_name)
        if not ts_data:
            continue

        rt_sla          = sla_data["response_time_sla_sec"]
        timeseries      = ts_data["timeseries"]
        breach_points   : List[Dict[str, Any]] = []
        elevated_points : List[Dict[str, Any]] = []

        for pt in timeseries:
            avg_rt_val = pt["avg_rt_sec"]
            if avg_rt_val is None:
                continue
            if avg_rt_val > rt_sla * breach_threshold:
                breach_points.append({
                    "elapsed_sec" : pt["elapsed_sec"],
                    "timestamp"   : pt["timestamp"],
                    "avg_rt_sec"  : avg_rt_val,
                    "max_rt_sec"  : pt["max_rt_sec"],
                    "over_by_sec" : round(avg_rt_val - rt_sla, 3),
                })
            elif avg_rt_val > rt_sla * elevated_threshold:
                elevated_points.append({
                    "elapsed_sec" : pt["elapsed_sec"],
                    "timestamp"   : pt["timestamp"],
                    "avg_rt_sec"  : avg_rt_val,
                    "max_rt_sec"  : pt["max_rt_sec"],
                    "over_by_sec" : round(avg_rt_val - (rt_sla * elevated_threshold), 3),
                })

        # ── group individual points into contiguous time windows ──────────────
        breach_windows   = _group_into_windows(breach_points,   window_gap_sec)
        elevated_windows = _group_into_windows(elevated_points, window_gap_sec)

        results[sla_name] = {
            "transaction_name"  : sla_name,
            "ss_name"           : ss_name,
            "rt_sla_sec"        : rt_sla,
            "total_intervals"   : len(timeseries),
            "breach_count"      : len(breach_points),
            "elevated_count"    : len(elevated_points),
            "breach_points"     : breach_points,
            "elevated_points"   : elevated_points,
            "breach_windows"    : breach_windows,    # ← NEW: used by trace_matcher
            "elevated_windows"  : elevated_windows,  # ← NEW: for future use
        }

    summary = {
        "total_transactions_analyzed": len(results),
        "transactions_with_breaches" : sum(1 for r in results.values() if r["breach_count"]   > 0),
        "transactions_with_elevated" : sum(1 for r in results.values() if r["elevated_count"] > 0),
    }
    return {"transactions": results, "summary": summary}
def print_degradation_windows(data: Dict[str, Any], show_elevated: bool = True) -> None:
    """Pretty print degradation data points."""
    summary = data["summary"]
    txns    = data["transactions"]

    print("=" * 110)
    print("DEGRADATION ANALYSIS")
    print("=" * 110)
    print(f"  Total transactions analyzed   : {summary['total_transactions_analyzed']}")
    print(f"  Transactions with breaches    : {summary['transactions_with_breaches']}")
    print(f"  Transactions with elevated RT : {summary['transactions_with_elevated']}")
    print()

    # ── breach transactions ───────────────────────────────────────────────────
    breach_txns = {k: v for k, v in txns.items() if v["breach_count"] > 0}
    if breach_txns:
        print("🔴 TRANSACTIONS WITH SLA BREACHES (avg RT > SLA)")
        print("-" * 110)
        for name, tx in breach_txns.items():
            print(f"\n  {name}")
            print(f"    RT SLA: {tx['rt_sla_sec']}s  |  Total intervals: {tx['total_intervals']}  |  Breach points: {tx['breach_count']}")
            for pt in tx["breach_points"]:
                ts = pt["timestamp"].strftime("%H:%M:%S") if isinstance(pt["timestamp"], datetime) else str(pt["timestamp"])
                print(f"      {ts}  avg={pt['avg_rt_sec']}s  max={pt['max_rt_sec']}s  over_by={pt['over_by_sec']}s")

    # ── elevated transactions ─────────────────────────────────────────────────
    if show_elevated:
        elevated_txns = {k: v for k, v in txns.items() if v["elevated_count"] > 0 and v["breach_count"] == 0}
        if elevated_txns:
            print("\n🟡 TRANSACTIONS WITH ELEVATED RT (avg RT > 80% SLA)")
            print("-" * 110)
            for name, tx in elevated_txns.items():
                print(f"\n  {name}")
                print(f"    RT SLA: {tx['rt_sla_sec']}s  |  Total intervals: {tx['total_intervals']}  |  Elevated points: {tx['elevated_count']}")
                for pt in tx["elevated_points"][:5]:   # show first 5
                    ts = pt["timestamp"].strftime("%H:%M:%S") if isinstance(pt["timestamp"], datetime) else str(pt["timestamp"])
                    print(f"      {ts}  avg={pt['avg_rt_sec']}s  max={pt['max_rt_sec']}s")
                if len(tx["elevated_points"]) > 5:
                    print(f"      ... {len(tx['elevated_points']) - 5} more points")

    print("=" * 110)
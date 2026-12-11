from typing import Dict, Any, List

_TPUT_BORDERLINE_PCT   = 0.05   # within 5% of target  → borderline
_RT_ELEVATED_THRESHOLD = 0.40   # p95 > 40% of SLA     → RT is elevated, worth investigating

_TPUT_RECOMMENDATIONS = {
    "COMPLETE_FAILURE" : ("COMPLETE_FAILURE", "All transactions failed — check script errors, connectivity, or server availability."),
    "RT_AND_TPUT"      : ("RT_DEGRADATION",   "Response time degradation is causing throughput shortfall. Investigate RT root cause first."),
    "TPUT_RT_ELEVATED" : ("LOAD_CAPACITY",    "RT is elevated ({rt_util_pct}% of SLA) though within limit. System approaching capacity — investigate slow methods before increasing load."),
    "TPUT_SHORTFALL"   : ("PACING",           "RT is well within SLA ({rt_util_pct}% of SLA). Check pacing settings in the load script or increase virtual users / injection rate."),
    "TPUT_BORDERLINE"  : ("BORDERLINE",       "Throughput within 5% of target — minor shortfall, likely acceptable."),
}

def _categorize(v: Dict[str, Any]) -> str:
    """
    COMPLETE_FAILURE   - 0 pass, all transactions failed
    RT_AND_TPUT        - both RT and throughput breached
    RT_BREACH          - response time above SLA only
    TPUT_RT_ELEVATED   - RT ok but elevated (>40% of SLA), throughput low → investigate app
    TPUT_SHORTFALL     - RT well within SLA (<40%), throughput low → alert tester
    TPUT_BORDERLINE    - RT ok, within 5% of target → minor shortfall
    """
    pass_count  = v["pass_count"]
    fail_count  = v["fail_count"]
    rt_breach   = v["rt_breach"]
    tput_breach = v["throughput_breach"]
    target      = v["throughput_target"]
    short_by    = v["throughput_short_by"]
    p95         = v["p95_sec"]
    rt_sla      = v["rt_sla_sec"]

    if pass_count == 0 and fail_count > 0:
        return "COMPLETE_FAILURE"

    if rt_breach and tput_breach:
        return "RT_AND_TPUT"

    if rt_breach:
        return "RT_BREACH"

    if tput_breach:
        pct_short = short_by / target if target else 0

        if pct_short <= _TPUT_BORDERLINE_PCT:
            return "TPUT_BORDERLINE"

        # check if RT is elevated even though within SLA
        rt_utilization = (p95 / rt_sla) if rt_sla else 0
        if rt_utilization >= _RT_ELEVATED_THRESHOLD:
            return "TPUT_RT_ELEVATED"   # elevated RT likely causing low throughput

        return "TPUT_SHORTFALL"   # RT fast → load config issue, alert tester

    return "OK"


def check_sla_violations(
    sla: Dict[str, Any],
    steady: Dict[str, Any],
    name_map: Dict[str, str],
) -> Dict[str, Any]:
    sla_txns    = sla["transactions"]
    steady_txns = steady["transactions"]

    violations: List[Dict[str, Any]] = []
    passing    : List[Dict[str, Any]] = []   # ← ADD: was missing
    no_data_in_ss: List[str] = []

    for sla_name, sla_data in sla_txns.items():
        ss_name = name_map.get(sla_name)

        if not ss_name:
            no_data_in_ss.append(sla_name)
            continue

        ss_data = steady_txns.get(ss_name)
        if not ss_data:
            no_data_in_ss.append(sla_name)
            continue

        p95            = ss_data["p95_sec"]
        rt_sla         = sla_data["response_time_sla_sec"]
        pass_count     = ss_data["pass_count"]
        fail_count     = ss_data["fail_count"]
        throughput_tgt = sla_data["throughput_target_scaled"]

        rt_breach     = p95 is not None and rt_sla is not None and p95 > rt_sla
        rt_breach_by  = round(p95 - rt_sla, 3) if rt_breach else 0.0
        tput_breach   = pass_count is not None and throughput_tgt is not None and pass_count < throughput_tgt
        tput_short_by = round(throughput_tgt - pass_count, 1) if tput_breach else 0.0

        # ── rt utilization % (p95 as % of SLA) ───────────────────────────────
        rt_util_pct = round(p95 / rt_sla * 100, 1) if (rt_sla and p95 is not None) else 0.0

        if rt_breach or tput_breach:
            # ── KEEP ONLY THIS BLOCK — remove the duplicate below ─────────────
            v_entry = {
                "transaction_name"   : sla_name,
                "p95_sec"            : p95,
                "rt_sla_sec"         : rt_sla,
                "rt_breach"          : rt_breach,
                "rt_breach_by_sec"   : rt_breach_by,
                "rt_utilization_pct" : rt_util_pct,
                "pass_count"         : pass_count,
                "fail_count"         : fail_count,
                "throughput_target"  : throughput_tgt,
                "throughput_breach"  : tput_breach,
                "throughput_short_by": tput_short_by,
                "url"                : sla_data.get("url", ""),
            }
            v_entry["category"] = _categorize(v_entry)
            cause, rec_template = _TPUT_RECOMMENDATIONS.get(
                v_entry["category"], (None, None)
            )
            v_entry["throughput_cause"]          = cause
            v_entry["throughput_recommendation"] = (
                rec_template.format(rt_util_pct=rt_util_pct)
                if rec_template else None
            )
            violations.append(v_entry)
        else:
            # ── passing transaction ───────────────────────────────────────────
            passing.append({
                "transaction_name"  : sla_name,
                "p95_sec"           : p95,
                "rt_sla_sec"        : rt_sla,
                "pass_count"        : pass_count,
                "throughput_target" : throughput_tgt,
                "url"               : sla_data.get("url", ""),
            })
    _severity = {
        "COMPLETE_FAILURE" : 0,
        "RT_AND_TPUT"      : 1,
        "RT_BREACH"        : 2,
        "TPUT_RT_ELEVATED" : 3,
        "TPUT_SHORTFALL"   : 4,
        "TPUT_BORDERLINE"  : 5,
    }
    violations.sort(key=lambda v: _severity.get(v["category"], 9))

    sla_ss_names = set(name_map.values())
    no_sla_entry = [n for n in steady_txns if n not in sla_ss_names]

    return {
         "violations" : sorted(violations, key=lambda v: _severity.get(v["category"], 99)),
          "passing"    : passing,     # ← ADD
        "summary": {
            "total_checked"      : len(name_map),
            "total_passing"    : len(passing),   # ← ADD
            "complete_failures"  : sum(1 for v in violations if v["category"] == "COMPLETE_FAILURE"),
            "rt_and_tput"        : sum(1 for v in violations if v["category"] == "RT_AND_TPUT"),
            "rt_breaches"        : sum(1 for v in violations if v["category"] == "RT_BREACH"),
            "tput_rt_elevated"   : sum(1 for v in violations if v["category"] == "TPUT_RT_ELEVATED"),
            "tput_shortfalls"    : sum(1 for v in violations if v["category"] == "TPUT_SHORTFALL"),
            "tput_borderlines"   : sum(1 for v in violations if v["category"] == "TPUT_BORDERLINE"),
            "no_data_in_ss"      : no_data_in_ss,
            "no_sla_entry"       : no_sla_entry,
        },
    }


def print_violations(result: Dict[str, Any]) -> None:
    summary    = result["summary"]
    violations = result["violations"]

    print("=" * 125)
    print("SLA VIOLATION SUMMARY")
    print("=" * 125)
    print(f"  Total checked              : {summary['total_checked']}")
    print(f"  🔴 Complete failures        : {summary['complete_failures']}")
    print(f"  🔴 RT + Throughput          : {summary['rt_and_tput']}")
    print(f"  🟠 RT breach only           : {summary['rt_breaches']}")
    print(f"  🟠 Tput low + RT elevated   : {summary['tput_rt_elevated']}  ← investigate app")
    print(f"  🟡 Tput low + RT fast       : {summary['tput_shortfalls']}  ← alert tester (pacing/config)")
    print(f"  🟢 Throughput borderline    : {summary['tput_borderlines']}  ← within 5% of target")
    print(f"  No SS data                 : {len(summary['no_data_in_ss'])}")
    print(f"  No SLA entry (SS)          : {len(summary['no_sla_entry'])}")
    print()

    if not violations:
        print("  ✅ No SLA violations found!")
        return

    current_cat = None
    for v in violations:
        if v["category"] != current_cat:
            current_cat = v["category"]
            labels = {
                "COMPLETE_FAILURE" : "🔴 COMPLETE_FAILURE — 0 pass, all failed",
                "RT_AND_TPUT"      : "🔴 RT + THROUGHPUT — both breached",
                "RT_BREACH"        : "🟠 RT BREACH — response time above SLA",
                "TPUT_RT_ELEVATED" : "🟠 TPUT LOW + RT ELEVATED — investigate app",
                "TPUT_SHORTFALL"   : "🟡 TPUT SHORTFALL — RT fast, alert tester",
                "TPUT_BORDERLINE"  : "🟢 TPUT BORDERLINE — within 5% of target",
            }
            print(f"\n  [{labels.get(current_cat, current_cat)}]")
            print(f"  {'Transaction Name':<55} {'RT%SLA':>7} {'P95':>6} {'RT SLA':>7} {'Over By':>8} {'Pass':>8} {'Target':>8} {'Short By':>9} {'Fail':>7}")
            print(f"  {'-'*55} {'-'*7} {'-'*6} {'-'*7} {'-'*8} {'-'*8} {'-'*8} {'-'*9} {'-'*7}")

        print(
            f"  {v['transaction_name']:<55} "
            f"{str(v['rt_utilization_pct'])+'%':>7} "
            f"{str(v['p95_sec']):>6} "
            f"{str(v['rt_sla_sec']):>7} "
            f"{str(v['rt_breach_by_sec']):>8} "
            f"{str(v['pass_count']):>8} "
            f"{str(v['throughput_target']):>8} "
            f"{str(v['throughput_short_by']):>9} "
            f"{str(v['fail_count']):>7}"
        )
    print("=" * 125)
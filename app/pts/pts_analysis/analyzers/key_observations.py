"""
Assemble key observations for the HTML report:
  - test_health      : pass/fail/violation counts
  - critical_methods : top 3 common root causes
  - dt_problems      : deduplicated Dynatrace problems
  - utilization_alerts: services above CPU/MEM thresholds
"""
import json
from datetime import datetime, timezone
from typing  import Any, Dict, List, Optional

# ── thresholds ────────────────────────────────────────────────────────────────
_CPU_WARN = 70.0
_CPU_CRIT = 80.0
_MEM_WARN = 75.0
_MEM_CRIT = 85.0


# ── helpers ───────────────────────────────────────────────────────────────────
def _ts_to_str(ts_ms: int) -> str:
    try:
        return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%H:%M:%S UTC")
    except Exception:
        return "—"


# ── Dynatrace problems ────────────────────────────────────────────────────────
def _parse_dt_problems(problems_path: str) -> List[Dict[str, Any]]:
    """
    Parse service_problems.json.
    Deduplicates by problemId — same problem can appear under multiple services.
    Returns list of unique problems with affected_services merged.
    """
    try:
        with open(problems_path) as f:
            data = json.load(f)
    except Exception:
        return []

    seen: Dict[str, Dict[str, Any]] = {}   # problemId → merged entry

    for svc_entry in data.get("services", []):
        svc_name = svc_entry.get("service_name", "")

        for p in svc_entry.get("problems", []):
            pid = p.get("problemId", "")
            if not pid:
                continue

            if pid not in seen:
                # collect root cause relevant evidence only
                rc_evidence = list(dict.fromkeys([
                    d.get("displayName", "")
                    for d in p.get("evidenceDetails", {}).get("details", [])
                    if d.get("rootCauseRelevant") is True and d.get("displayName")
                ]))

                # collect impacted services
                impacted = [
                    i.get("impactedEntity", {}).get("name", "")
                    for i in p.get("impactAnalysis", {}).get("impacts", [])
                    if i.get("impactedEntity", {}).get("name")
                ]

                seen[pid] = {
                    "problemId"          : pid,
                    "displayId"          : p.get("displayId", ""),
                    "title"              : p.get("title", ""),
                    "severityLevel"      : p.get("severityLevel", ""),
                    "status"             : p.get("status", ""),
                    "start_str"          : _ts_to_str(p.get("startTime", 0)),
                    "end_str"            : _ts_to_str(p.get("endTime",   0)),
                    "affected_services"  : [svc_name] if svc_name else [],
                    "root_cause_evidence": rc_evidence,
                    "impacted_services"  : impacted,
                }
            else:
                # same problem — just add service to affected list
                if svc_name and svc_name not in seen[pid]["affected_services"]:
                    seen[pid]["affected_services"].append(svc_name)

    return list(seen.values())


# ── resource utilization ──────────────────────────────────────────────────────
def _parse_utilization_alerts(util_path: str) -> List[Dict[str, Any]]:
    """
    Parse ResourceUtilization.json.
    Structure: services[] → service_ids[] → hosts[] → cpu/memory.series[]
    Returns services with CPU or MEM above warning/critical thresholds.
    """
    try:
        with open(util_path) as f:
            data = json.load(f)
    except Exception:
        return []

    alerts = []

    for svc in data.get("services", []):
        svc_name = svc.get("service_name", "unknown")

        for svc_id_entry in svc.get("service_ids", []):
            for host in svc_id_entry.get("hosts", []):
                host_name = host.get("host_name", "")

                # check each metric: cpu, memory, disk, network
                for metric_key in ("cpu", "memory", "disk", "network"):
                    metric_data = host.get(metric_key)
                    if not metric_data:
                        continue

                    series = metric_data.get("series", [])
                    if not series:
                        continue

                    values  = [float(p.get("value") or 0) for p in series if p.get("value") is not None]
                    if not values:
                        continue

                    avg_pct = round(sum(values) / len(values), 1)
                    max_pct = round(max(values), 1)

                    # set thresholds by metric
                    if metric_key == "cpu":
                        warn, crit = _CPU_WARN, _CPU_CRIT
                    elif metric_key == "memory":
                        warn, crit = _MEM_WARN, _MEM_CRIT
                    else:
                        warn, crit = 80.0, 90.0

                    if avg_pct >= crit:
                        status = "CRITICAL"
                    elif avg_pct >= warn:
                        status = "WARNING"
                    else:
                        continue

                    alerts.append({
                        "service"  : svc_name,
                        "host"     : host_name,
                        "metric"   : metric_key.upper(),
                        "avg_pct"  : avg_pct,
                        "max_pct"  : max_pct,
                        "threshold": crit,
                        "status"   : status,
                    })

    # deduplicate by service+metric keeping highest avg
    seen: Dict[str, Dict] = {}
    for a in alerts:
        key = f"{a['service']}|{a['metric']}"
        if key not in seen or a["avg_pct"] > seen[key]["avg_pct"]:
            seen[key] = a

    return sorted(seen.values(), key=lambda x: x["avg_pct"], reverse=True)


# ── main assembler ────────────────────────────────────────────────────────────
def assemble_key_observations(
    violations_result: Dict[str, Any],
    common_causes    : List[Dict[str, Any]],
    problems_path    : str,
    util_path        : str,
) -> Dict[str, Any]:

    violations = violations_result.get("violations", [])
    passing    = violations_result.get("passing",    [])

    # ── test health ───────────────────────────────────────────────────────────
    rt_only    = sum(1 for v in violations if     v.get("rt_breach") and not v.get("throughput_breach"))
    tput_only  = sum(1 for v in violations if not v.get("rt_breach") and     v.get("throughput_breach"))
    both       = sum(1 for v in violations if     v.get("rt_breach") and     v.get("throughput_breach"))
    comp_fail  = sum(1 for v in violations if v.get("category") == "COMPLETE_FAILURE")

    test_health = {
        "total_transactions"    : len(violations) + len(passing),
        "total_violations"      : len(violations),
        "passing"               : len(passing),
        "rt_violations"         : rt_only + both,
        "throughput_violations" : tput_only + both,
        "both_violations"       : both,
        "complete_failures"     : comp_fail,
    }

    return {
        "test_health"       : test_health,
        "critical_methods"  : common_causes[:3],
        "dt_problems"       : _parse_dt_problems(problems_path),
        "utilization_alerts": _parse_utilization_alerts(util_path),
    }
"""
root_cause.py — Full RCA assembly per transaction.
"""
from typing import Dict, Any, List, Optional
from urllib.parse import urlparse

from parsers.parse_combined_spans import get_service_for_trace, get_service_for_url

# ── static seed map for hostnames not in combined_spans ──────────────────────
# These services had no spans > 3s threshold so never appear in combined_spans.csv
_HOSTNAME_SEED_MAP: Dict[str, str] = {
    "perf-vvewebhook-biz-1.vv.aksnp.azure.kp.org" : "perf-vve-biz-webhook-*-*-*-*",
}


def assemble_root_cause(
    violations    : Dict[str, Any],
    degradation   : Dict[str, Any],
    trace_matches : Dict[str, Any],
    combined_spans: Dict[str, Any],
    utilization   : Dict[str, Any],
    problems      : Dict[str, Any],
    sla           : Dict[str, Any],
    util_analysis : Dict[str, Any] = None,   # ← fix indentation (was extra indent)
) -> Dict[str, Any]:

    sla_txns = sla["transactions"]

    # ── Step 1: build master tx list with deviation types ─────────────────────
    tx_deviations: Dict[str, List[str]] = {}

    if violations:
        for v in violations["violations"]:
            tx_name    = v["transaction_name"]
            deviations = []
            if v.get("rt_breach"):
                deviations.append("response_time")
            if v.get("throughput_breach"):
                deviations.append("throughput")
            tx_deviations[tx_name] = deviations

    if degradation:
        for tx_name, tx_data in degradation["transactions"].items():
            if tx_data["breach_count"] > 0 or tx_data["elevated_count"] > 0:
                if tx_name not in tx_deviations:
                    tx_deviations[tx_name] = ["response_time"]

    all_matches = trace_matches.get("matched", {})

    # ── Step 2: first pass — build hostname → service map ─────────────────────
    hostname_service_map: Dict[str, str] = dict(_HOSTNAME_SEED_MAP)
    for tx_name, _ in tx_deviations.items():
        match     = all_matches.get(tx_name)
        sla_entry = sla_txns.get(tx_name, {})
        service   = _resolve_service(match, combined_spans, sla_entry)
        if service:
            raw_url = sla_entry.get("url", "")
            if raw_url:
                hostname = urlparse(raw_url).hostname
                if hostname and hostname not in hostname_service_map:
                    hostname_service_map[hostname] = service

    print(f"[Debug] hostname→service map ({len(hostname_service_map)} entries):")
    for h, s in hostname_service_map.items():
        print(f"  {h}  →  {s}")

  # ── Step 3: second pass — assemble full RCA ───────────────────────────────
    results: Dict[str, Any] = {}

    for tx_name, deviation_types in tx_deviations.items():
        match     = all_matches.get(tx_name)
        sla_entry = sla_txns.get(tx_name, {})

        service = _resolve_service(
            match,
            combined_spans,
            sla_entry,
            hostname_service_map,
        )

        root_cause       = _extract_root_cause(match, deviation_types)
        violation_detail = _get_violation_detail(tx_name, violations)
        deg_windows      = _get_degradation_windows(tx_name, degradation)
        impacted_services, evidence = _get_problems_context(service, problems)

        # ── pull Part C util_analysis results for this transaction ────────────
        tx_util      = (util_analysis or {}).get("transactions", {}).get(tx_name, {})
        infra_issues = tx_util.get("infra_issues", [])
        dt_problems  = tx_util.get("dynatrace_problems", [])

        # ── merge infra issues into evidence (critical first) ─────────────────
        for issue in infra_issues:
            level   = issue.get("level", "warning").upper()
            host    = issue.get("host", "unknown")
            window  = issue.get("window", "")
            msg     = issue.get("message", "")
            evidence.append(
                f"[{level}] {msg}  host={host}"
                + (f"  window={window}" if window else "")
            )

        # ── merge DT problems from util_analysis (avoids double-lookup) ───────
        for prob in dt_problems:
            title    = prob.get("title", "")
            severity = prob.get("severity", "")
            impacted = prob.get("impacted_services", [])
            evidence.append(f"Dynatrace problem: {title} (severity={severity})")
            impacted_services.extend(impacted)

        # ── fallback evidence if still empty ──────────────────────────────────
        if not evidence and deg_windows:
            breach_count   = sum(1 for w in deg_windows if w.get("type") == "breach")
            elevated_count = sum(1 for w in deg_windows if w.get("type") == "elevated")
            if breach_count:
                evidence.append(f"Response time breached SLA in {breach_count} time window(s) during steady state")
            if elevated_count:
                evidence.append(f"Response time elevated (>80% SLA) in {elevated_count} time window(s) during steady state")

        results[tx_name] = {
            "transaction_name"        : tx_name,
            "deviation_types"         : deviation_types,
            "sla_rt"                  : sla_entry.get("response_time_sla_sec"),
            "actual_rt"               : violation_detail.get("p95_sec"),
            "rt_sla"                  : violation_detail.get("rt_sla_sec"),       # ← ADD
            "rt_deviation_pct"        : violation_detail.get("rt_utilization_pct"),
            "sla_throughput"          : violation_detail.get("throughput_target"),
            "actual_throughput"       : violation_detail.get("pass_count"),
            "throughput_cause"        : violation_detail.get("throughput_cause"),          # ← ADD
            "throughput_recommendation": violation_detail.get("throughput_recommendation"), # ← ADD
            "service"                 : service,
            "root_cause"         : root_cause,
            "impacted_services"  : list(set(impacted_services)),
            "evidence"           : evidence,
            "degradation_windows": deg_windows,
            "infra_issues"       : infra_issues,          # ← ADD Part C data
            "dt_problems"        : dt_problems,           # ← ADD Part C data
            "breach_windows"     : tx_util.get("breach_windows", []),  # ← ADD
            "traces": {
                "slowest": match.get("slowest_trace") if match else None,
                "error"  : match.get("error_trace")   if match else None,
                "median" : match.get("median_trace")  if match else None,
            },
        }
    return {
        "transactions": results,
        "summary": {
            "total_analyzed"        : len(results),
            "rt_violations"         : sum(1 for r in results.values() if "response_time" in r["deviation_types"]),
            "throughput_violations" : sum(1 for r in results.values() if "throughput"    in r["deviation_types"]),
        },
    }

def assemble_common_causes(rca: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Group identical root cause methods across all violating transactions.
    Returns list sorted by max self_s descending (most time-consuming first).
    """
    method_groups: Dict[str, Dict[str, Any]] = {}

    for tx_name, entry in rca["transactions"].items():
        root_cause = entry.get("root_cause", [])
        slowest    = (entry.get("traces") or {}).get("slowest") or {}
        trace_id   = slowest.get("trace_id", "")

        for m in root_cause:
            method = m.get("method", "")
            self_s = float(m.get("self_s") or 0)

            # skip placeholder/zero methods
            if not method or self_s == 0:
                continue

            if method not in method_groups:
                method_groups[method] = {
                    "method"        : method,
                    "max_self_s"    : self_s,
                    "trace_id"      : trace_id,
                    "affected_tx"   : [],
                    "affected_count": 0,
                }

            grp = method_groups[method]

            # keep trace_id from highest self_s occurrence
            if self_s > grp["max_self_s"]:
                grp["max_self_s"] = self_s
                grp["trace_id"]   = trace_id

            if tx_name not in grp["affected_tx"]:
                grp["affected_tx"].append(tx_name)
                grp["affected_count"] = len(grp["affected_tx"])

    # sort by most time-consuming first
    return sorted(method_groups.values(), key=lambda x: x["max_self_s"], reverse=True)



# ── private helpers ───────────────────────────────────────────────────────────

def _resolve_service(
    match               : Optional[Dict[str, Any]],
    combined_spans      : Dict[str, Any],
    sla_entry           : Dict[str, Any] = None,
    hostname_service_map: Dict[str, str] = None,
) -> Optional[str]:

    # ── 1. hostname from SLA URL is most reliable ─────────────────────────────
    if sla_entry:
        url_path = sla_entry.get("url", "")
        if url_path:
            parsed = urlparse(url_path)
            # hostname map: perf-vvewebhook-biz-1... → perf-vve-biz-webhook-*
            if hostname_service_map and parsed.hostname:
                svc = hostname_service_map.get(parsed.hostname)
                if svc:
                    return svc
            # URL path map from combined_spans
            if combined_spans:
                svc = get_service_for_url(parsed.path, combined_spans)
                if svc:
                    return svc

    # ── 2. fallback: primary_service from matched trace ───────────────────────
    if combined_spans and match and match.get("slowest_trace"):
        trace_id = match["slowest_trace"].get("trace_id")
        if trace_id:
            trace   = combined_spans.get("traces", {}).get(trace_id, {})
            primary = trace.get("primary_service")
            if primary:
                return primary

    return None
def _extract_root_cause(
    match          : Optional[Dict[str, Any]],
    deviation_types: List[str] = None,
) -> List[Dict[str, Any]]:
    """
    Extract top methods from slowest trace.
    Handles both trace_summary keys (self_s) and trace_calls keys (exclusive_s).
    """
    if match and match.get("slowest_trace"):
        top_methods = match["slowest_trace"].get("top_methods", [])
        normalized = []
        for m in top_methods:
            # normalize — trace_summary uses self_s, trace_calls uses exclusive_s
            self_s = float(
                m.get("self_s")
                or m.get("exclusive_s")
                or 0
            )
            normalized.append({
                **m,
                "self_s"     : self_s,
                "inclusive_s": float(m.get("inclusive_s") or 0),
            })
        return sorted(normalized, key=lambda m: m["self_s"], reverse=True)

    if deviation_types and "throughput" in deviation_types and "response_time" not in deviation_types:
        return [{
            "method"     : "No slow traces captured (all spans < 3s SLA threshold)",
            "self_s"     : 0.0,
            "inclusive_s": 0.0,
            "note"       : "Throughput shortfall likely caused by elevated response times. "
                           "Check degradation windows and service utilization for details.",
        }]

    return []


def _get_violation_detail(
    tx_name   : str,
    violations: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Get violation detail dict for a transaction."""
    if not violations:
        return {}
    for v in violations["violations"]:
        if v["transaction_name"] == tx_name:
            return v
    return {}

def _get_degradation_windows(tx_name: str, degradation: Dict[str, Any]) -> List[Dict]:
    """Return breach + elevated points for a transaction."""
    if not degradation:
        return []
    tx_deg = degradation.get("transactions", {}).get(tx_name, {})

    breach_points   = tx_deg.get("breach_points",   [])
    elevated_points = tx_deg.get("elevated_points", [])

    tagged = []
    for p in breach_points:
        if isinstance(p, dict):
            tagged.append({"type": "breach", **p})
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            tagged.append({"type": "breach", "elapsed_sec": p[0], "rt_sec": p[1]})

    for p in elevated_points:
        if isinstance(p, dict):
            tagged.append({"type": "elevated", **p})
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            tagged.append({"type": "elevated", "elapsed_sec": p[0], "rt_sec": p[1]})

    return sorted(tagged, key=lambda x: x.get("elapsed_sec", 0))

def _get_problems_context(
    service : Optional[str],
    problems: Optional[Dict[str, Any]],
) -> tuple[List[str], List[str]]:
    impacted_services: List[str] = []
    evidence         : List[str] = []
    seen_problem_ids : set       = set()   # ← deduplicate across services

    if not problems or not service:
        return impacted_services, evidence

    for svc_name, svc_problems in problems.get("services", {}).items():
        if not _service_matches(service, svc_name):
            continue

        for problem in (svc_problems if isinstance(svc_problems, list) else []):
            prob_id  = problem.get("problem_id", "")
            if prob_id and prob_id in seen_problem_ids:
                continue                          # ← skip duplicate problem
            if prob_id:
                seen_problem_ids.add(prob_id)

            title    = problem.get("title",    "")
            severity = problem.get("severity", "")

            for imp in problem.get("impacted_services", []):
                name = imp.get("service_name", "") if isinstance(imp, dict) else imp
                if name and name not in impacted_services:
                    impacted_services.append(name)

            for ev in problem.get("evidence", []):
                if not ev.get("root_cause"):
                    continue
                summary = ev.get("summary", "")
                if summary:
                    ev_str = f"Dynatrace [{severity}]: {summary}"
                    if ev_str not in evidence:
                        evidence.append(ev_str)

            if title:
                ev_str = f"Dynatrace problem: {title} (severity={severity})"
                if ev_str not in evidence:
                    evidence.append(ev_str)

    return impacted_services, list(dict.fromkeys(evidence))

def _get_utilization_alerts(
    service    : Optional[str],
    utilization: Optional[Dict[str, Any]],
) -> List[str]:
    """Find utilization alerts for a service."""
    if not utilization or not service:
        return []
    svc_data = _find_service_utilization(service, utilization)
    return svc_data.get("alerts", []) if svc_data else []


def _service_matches(resolved_svc: str, problem_svc: str) -> bool:
    """Match service names with wildcard tolerance."""
    if not resolved_svc or not problem_svc:
        return False
    base_resolved = resolved_svc.split("-*")[0].lower()
    base_problem  = problem_svc.split("-*")[0].lower()
    return base_resolved in base_problem or base_problem in base_resolved


def _find_service_utilization(
    service    : str,
    utilization: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Find utilization entry for a service by partial name match."""
    base_svc = service.split("-*")[0].lower()
    for svc_name, svc_data in utilization.get("services", {}).items():
        if base_svc in svc_name.lower():
            return svc_data
    return None


# ── print helper ──────────────────────────────────────────────────────────────

def print_root_cause(rca: Dict[str, Any]) -> None:
    summary = rca["summary"]
    print(f"\n{'='*80}")
    print("ROOT CAUSE ANALYSIS SUMMARY")
    print(f"{'='*80}")
    print(f"  Total transactions analyzed : {summary['total_analyzed']}")
    print(f"  Response time violations    : {summary['rt_violations']}")
    print(f"  Throughput violations       : {summary['throughput_violations']}")
    print(f"{'='*80}")

    for tx_name, entry in rca["transactions"].items():
        deviation = ", ".join(entry["deviation_types"]) if entry["deviation_types"] else "degradation only"
        service   = entry["service"] or "unknown"

        print(f"\n  {tx_name}")
        print(f"    Deviation        : {deviation}")
        print(f"    Service          : {service}")

        if entry.get("actual_rt") and entry.get("rt_sla"):
            actual = entry["actual_rt"]
            sla_rt = entry["rt_sla"]
            if actual > sla_rt:
                pct_over = round((actual - sla_rt) / sla_rt * 100, 1)
                print(f"    RT SLA           : {sla_rt:.1f}s")
                print(f"    RT Actual (p95)  : {actual:.3f}s  (+{pct_over:.1f}% over SLA)  ⚠️")
            else:
                util_pct = round(actual / sla_rt * 100, 1)
                print(f"    RT SLA           : {sla_rt:.1f}s")
                print(f"    RT Actual (p95)  : {actual:.3f}s  ({util_pct:.1f}% of SLA)  ✅")

        if entry["sla_throughput"] and entry["actual_throughput"] is not None:
            print(f"    Throughput SLA   : {entry['sla_throughput']:.0f} tx")
            print(f"    Throughput Actual: {entry['actual_throughput']:.0f} tx")
        
        if entry.get("throughput_recommendation"):
            cause = entry.get("throughput_cause", "")
            icon  = "🔴" if cause == "RT_DEGRADATION"  else \
                    "⚠️"  if cause == "PACING"          else \
                    "🟡" if cause == "LOAD_CAPACITY"   else "ℹ️"
            print(f"    {icon} Cause            : {cause}")
            print(f"       Recommendation  : {entry['throughput_recommendation']}")
        
        if entry["root_cause"]:
            print(f"    Root Cause (top 5 methods):")        # ← was top 3
            for i, m in enumerate(entry["root_cause"][:5], 1):   # ← was [:3]
                method_name = m.get("method", "unknown")
                self_s      = m.get("self_s", 0)
                note        = m.get("note", "")
                if note:
                    print(f"      {i}. {method_name}")
                    print(f"         → {note}")
                else:
                    inclusive_s = m.get("inclusive_s", 0)
                    print(f"      {i}. {method_name:<60} self={self_s:.3f}s  inclusive={inclusive_s:.3f}s")

        if entry["impacted_services"]:
            print(f"    Impacted Services: {', '.join(entry['impacted_services'])}")

        if entry["evidence"]:
            print(f"    Evidence:")
            for ev in entry["evidence"][:3]:
                print(f"      → {ev}")
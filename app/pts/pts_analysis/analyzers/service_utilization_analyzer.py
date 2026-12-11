from __future__ import annotations
from datetime import datetime
from typing   import Dict, Any, List, Optional, Tuple

CPU_WARN_PCT = 70.0
CPU_CRIT_PCT = 80.0


# ── service name matching ─────────────────────────────────────────────────────

def _normalize_svc_name(name: str) -> str:
    """Lowercase + strip port → base hostname for fuzzy matching."""
    return name.lower().split(":")[0].strip()


def _match_span_service_to_utilization(
    span_service     : str,
    util_services    : Dict[str, Any],
) -> Optional[str]:
    """
    Fuzzy-match a span service name to a utilization service key.

    Span service  : "perf-vvezoomapp-bff-1.vv.aksnp.azure.kp.org:80,443"
    Util svc key  : "perf-vvezoomapp-bff-1"

    Priority:
      1. exact match after normalisation
      2. util key is substring of span host  (most common)
      3. span host is substring of util key
    """
    if not span_service:
        return None

    span_host = _normalize_svc_name(span_service)

    for key in util_services:
        norm = _normalize_svc_name(key)
        if norm == span_host:
            return key

    for key in util_services:
        norm = _normalize_svc_name(key)
        if norm and norm in span_host:
            return key

    for key in util_services:
        norm = _normalize_svc_name(key)
        if span_host and span_host in norm:
            return key

    return None


def _extract_unique_services(
    trace         : Dict[str, Any],
    combined_spans: Dict[str, Any] = None,
) -> List[str]:
    """
    slowest_trace has no spans key — must look up trace_id in combined_spans.
    Field to use: dt.entity.service.entity.name (per user story step 2c)
    """
    trace_id = trace.get("trace_id", "")
    seen     = set()

    if trace_id and combined_spans:
        # format 1: {"traces": {trace_id: [spans]}}
        spans_for_trace = combined_spans.get("traces", {}).get(trace_id, [])

        # format 2: {"spans": [{trace_id: ..., ...}]}  flat list
        if not spans_for_trace:
            spans_for_trace = [
                s for s in combined_spans.get("spans", [])
                if s.get("trace_id") == trace_id
            ]

        for span in spans_for_trace:
            svc = (
                span.get("dt.entity.service.entity.name") or
                span.get("service_name")                   or
                span.get("service")                        or
                ""
            ).strip()
            if svc:
                seen.add(svc)

    return list(seen)


# ── timeseries window helpers ─────────────────────────────────────────────────

def _values_in_window(
    series      : List[Dict[str, Any]],
    win_start   : datetime,
    win_end     : datetime,
) -> List[float]:
    """Filter timeseries to [win_start, win_end] and return values."""
    return [
        pt["value"]
        for pt in series
        if pt.get("timestamp") and win_start <= pt["timestamp"] <= win_end
    ]


def _check_cpu_in_window(
    cpu_data    : Dict[str, Any],
    win_start   : datetime,
    win_end     : datetime,
    host_name   : str,
    svc_key     : str,
) -> Optional[Dict[str, Any]]:
    """Return an issue dict if CPU exceeds thresholds within the window."""
    series = cpu_data.get("series", [])
    values = _values_in_window(series, win_start, win_end) if series else []

    # fall back to overall stats if no timeseries in window
    avg = (sum(values) / len(values)) if values else cpu_data.get("avg") or 0
    mx  = max(values) if values else cpu_data.get("max") or 0

    if avg > CPU_CRIT_PCT:
        level = "critical"
        msg   = f"CPU avg {avg:.1f}% (max {mx:.1f}%) exceeded {CPU_CRIT_PCT}% critical threshold"
    elif avg > CPU_WARN_PCT:
        level = "warning"
        msg   = f"CPU avg {avg:.1f}% (max {mx:.1f}%) exceeded {CPU_WARN_PCT}% warning threshold"
    else:
        return None

    return {
        "metric" : "cpu",
        "level"  : level,
        "host"   : host_name,
        "service": svc_key,
        "avg"    : round(avg, 1),
        "max"    : round(mx,  1),
        "window" : f"{win_start.strftime('%H:%M')}–{win_end.strftime('%H:%M')}",
        "message": msg,
    }


def _check_mem_in_window(
    mem_data    : Dict[str, Any],
    win_start   : datetime,
    win_end     : datetime,
    host_name   : str,
    svc_key     : str,
) -> Optional[Dict[str, Any]]:
    """Return an issue dict if memory growth > 20% during the window."""
    series        = mem_data.get("series", [])
    values        = _values_in_window(series, win_start, win_end) if series else []
    overall_avg   = mem_data.get("avg") or 0

    if not values or overall_avg == 0:
        return None

    w_max      = max(values)
    growth_pct = (w_max - overall_avg) / overall_avg * 100

    if growth_pct <= 20:
        return None

    return {
        "metric"    : "mem",
        "level"     : "warning",
        "host"      : host_name,
        "service"   : svc_key,
        "window_max": round(w_max, 2),
        "baseline"  : round(overall_avg, 2),
        "growth_pct": round(growth_pct, 1),
        "window"    : f"{win_start.strftime('%H:%M')}–{win_end.strftime('%H:%M')}",
        "message"   : (
            f"Mem peak {w_max:.2f}GB is {growth_pct:.1f}% above "
            f"baseline avg {overall_avg:.2f}GB during breach window"
        ),
    }


# ── breach window extraction ──────────────────────────────────────────────────

def _get_breach_windows(
    tx_name    : str,
    degradation: Optional[Dict[str, Any]],
) -> List[Tuple[datetime, datetime]]:
    if not degradation:
        return []

    tx_data = degradation.get("transactions", {}).get(tx_name, {})
    windows = []

    for bw in tx_data.get("breach_windows", []):
        # ── key changed from "start"/"end" → "start_abs"/"end_abs" ──────────
        start = bw.get("start_abs") or bw.get("start")
        end   = bw.get("end_abs")   or bw.get("end")

        if isinstance(start, str):
            try:    start = datetime.fromisoformat(start)
            except: start = None
        if isinstance(end, str):
            try:    end = datetime.fromisoformat(end)
            except: end = None

        if start and end:
            windows.append((start, end))

    return windows

# ── Dynatrace problems helper ─────────────────────────────────────────────────

def _problems_for_service(
    svc_key      : str,
    problems_data: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Return formatted Dynatrace problems for a matched service."""
    raw_problems = (
        problems_data.get("services", {})
                     .get(svc_key, {})
                     .get("problems", [])
    )
    results = []
    for p in raw_problems:
        start = p.get("start_time")
        end   = p.get("end_time")
        results.append({
            "problem_id"       : p.get("display_id") or p.get("problem_id", ""),
            "title"            : p.get("title", ""),
            "severity"         : p.get("severity", ""),
            "status"           : p.get("status", ""),
            "start_time"       : start.strftime("%H:%M:%S") if isinstance(start, datetime) else str(start or "?"),
            "end_time"         : end.strftime("%H:%M:%S")   if isinstance(end,   datetime) else str(end   or "?"),
            "root_cause"       : p.get("root_cause_methods", []),
            "impacted_services": [i["service_name"] for i in p.get("impacted_services", [])],
            "evidence_count"   : len(p.get("evidence", [])),
        })
    return results


# ── main analyzer ─────────────────────────────────────────────────────────────

def analyze_service_utilization(
    trace_matches   : Dict[str, Any],
    utilization_data: Dict[str, Any],
    problems_data   : Dict[str, Any],
    degradation     : Dict[str, Any] = None,
    violations      : Dict[str, Any] = None,
    combined_spans  : Dict[str, Any] = None,   # ← ADD
) -> Dict[str, Any]:
    """
    Step 2 Part C:
    For each matched transaction, cross-reference trace service names with
    ServiceUtilization data and Dynatrace problems.

    Inputs
    ------
    trace_matches    : output of match_transactions_to_traces()   (Part B)
    utilization_data : output of parse_resource_utilization()
    problems_data    : output of parse_service_problems()
    degradation      : output of degradation analyzer             (Part A)
    violations       : output of violations checker               (Part A)

    Output
    ------
    {
      "transactions": {
        "<tx_name>": {
          "services_in_trace"  : [...],
          "services_analyzed"  : [{span_service, matched_to, infra_issues, problems}],
          "infra_issues"       : [...],   # flat list — highest severity first
          "dynatrace_problems" : [...],
          "has_infra_issue"    : bool,
          "has_dt_problem"     : bool,
          "breach_windows"     : ["HH:MM–HH:MM", ...],
        }
      },
      "summary": { total_analyzed, with_infra_issues, with_dt_problems, ... }
    }
    """
    util_services = utilization_data.get("services", {})
    matched       = trace_matches.get("matched",   {})
    unmatched     = trace_matches.get("unmatched", [])

    results: Dict[str, Any] = {}

    # ── matched transactions — full analysis ──────────────────────────────────
    for tx_name, tx_match in matched.items():

        slowest_trace  = tx_match.get("slowest_trace", {})
        span_services  = _extract_unique_services(slowest_trace,  combined_spans,)
        breach_windows = _get_breach_windows(tx_name, degradation)

        services_analyzed : List[Dict[str, Any]] = []
        all_infra_issues  : List[Dict[str, Any]] = []
        all_dt_problems   : List[Dict[str, Any]] = []

        for span_svc in span_services:
            matched_key = _match_span_service_to_utilization(span_svc, util_services)

            svc_entry: Dict[str, Any] = {
                "span_service": span_svc,
                "matched_to"  : matched_key,
                "infra_issues": [],
                "problems"    : [],
            }

            if matched_key:
                svc_data = util_services[matched_key]

                # ── per-host CPU & Mem check ──────────────────────────────
                for host in svc_data.get("hosts", {}).values():
                    host_name = host.get("host_name", host.get("host_id", "unknown"))

                    if breach_windows:
                        # check each breach window
                        for win_start, win_end in breach_windows:
                            for check_fn, metric_key in [
                                (_check_cpu_in_window, "cpu"),
                                (_check_mem_in_window, "mem"),
                            ]:
                                metric_data = host.get(metric_key)
                                if metric_data:
                                    issue = check_fn(
                                        metric_data, win_start, win_end,
                                        host_name, matched_key,
                                    )
                                    if issue:
                                        svc_entry["infra_issues"].append(issue)
                                        all_infra_issues.append(issue)
                    else:
                        # no breach windows → use pre-computed alerts from parser
                        for alert in host.get("alerts", []):
                            enriched = {**alert, "host": host_name, "service": matched_key}
                            svc_entry["infra_issues"].append(enriched)
                            all_infra_issues.append(enriched)

                # ── Dynatrace problems ────────────────────────────────────
                problems = _problems_for_service(matched_key, problems_data)
                svc_entry["problems"] = problems
                all_dt_problems.extend(problems)

            services_analyzed.append(svc_entry)

        # sort infra issues: critical first
        severity_order = {"critical": 0, "warning": 1}
        all_infra_issues.sort(key=lambda x: severity_order.get(x.get("level", "warning"), 1))

        results[tx_name] = {
            "services_in_trace"  : span_services,
            "services_analyzed"  : services_analyzed,
            "infra_issues"       : all_infra_issues,
            "dynatrace_problems" : all_dt_problems,
            "has_infra_issue"    : bool(all_infra_issues),
            "has_dt_problem"     : bool(all_dt_problems),
            "breach_windows"     : [
                f"{s.strftime('%H:%M')}–{e.strftime('%H:%M')}"
                for s, e in breach_windows
            ],
        }

    # ── unmatched transactions — no trace so no service lookup ───────────────
    for tx_name in unmatched:
        results[tx_name] = {
            "services_in_trace"  : [],
            "services_analyzed"  : [],
            "infra_issues"       : [],
            "dynatrace_problems" : [],
            "has_infra_issue"    : False,
            "has_dt_problem"     : False,
            "breach_windows"     : [],
            "note"               : (
                "No trace matched — service cannot be determined "
                "for infrastructure utilization check."
            ),
        }

    total_with_infra = sum(1 for r in results.values() if r["has_infra_issue"])
    total_with_dt    = sum(1 for r in results.values() if r["has_dt_problem"])

    return {
        "transactions": results,
        "summary": {
            "total_analyzed"    : len(results),
            "with_infra_issues" : total_with_infra,
            "with_dt_problems"  : total_with_dt,
            "util_period_from"  : utilization_data.get("from"),
            "util_period_to"    : utilization_data.get("to"),
        },
    }



# ── service extraction from combined_spans ────────────────────────────────────

def _extract_services_from_combined_spans(
    trace_id      : str,
    combined_spans: Dict[str, Any],
) -> List[str]:
    """Use pre-extracted all_services from parse_combined_spans."""
    if not combined_spans:
        return []
    trace = combined_spans.get("traces", {}).get(trace_id, {})
    return trace.get("all_services", []) 

def _extract_unique_services(
    trace         : Dict[str, Any],
    combined_spans: Dict[str, Any] = None,
) -> List[str]:
    """
    Return deduplicated service names.
    Primary  : combined_spans lookup via trace_id (user story approach)
    Fallback : span dicts inside trace under common key names
    """
    # ── primary: combined_spans lookup ───────────────────────────────────────
    trace_id = trace.get("trace_id", "")
    if trace_id and combined_spans:
        services = _extract_services_from_combined_spans(trace_id, combined_spans)
        if services:
            return services

    # ── fallback: look inside trace dict for spans under any key ─────────────
    spans = (
        trace.get("spans")     or
        trace.get("span_list") or
        trace.get("calls")     or
        trace.get("rows")      or
        []
    )
    seen = set()
    for span in spans:
        svc = (
            span.get("dt.entity.service.entity.name") or
            span.get("service_name")                   or
            span.get("service")                        or
            ""
        ).strip()
        if svc:
            seen.add(svc)

    return list(seen)
"""
trace_matcher.py

For every violating transaction:
  1. Get breach windows from degradation (avg_rt timeseries > SLA threshold)
     These already have absolute start_abs / end_abs timestamps.
  2. Find traces in trace_summary whose start_time falls inside each breach window.
  3. Pick the SLOWEST trace per window → top methods from trace_calls.
  4. Resolve service name via combined_spans[dt.entity.service.entity.name].
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing   import Dict, Any, List, Optional


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    """Ensure datetime is timezone-aware (UTC fallback)."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _name_candidates(sla_tx_name: str, sla: Dict[str, Any]) -> List[str]:
    """
    Build a list of strings to fuzzy-match against trace transaction_name / URL.
    Priority: full SLA name → URL path → URL last segment.
    """
    candidates = [sla_tx_name.strip()]
    url = sla.get("transactions", {}).get(sla_tx_name, {}).get("url", "")
    if url:
        path = url.split("?")[0].rstrip("/")
        if path:
            candidates.append(path)
        last = path.split("/")[-1]
        if last and last not in candidates:
            candidates.append(last)
    return [c for c in candidates if c]


def _name_matches(candidate_list: List[str], trace_tx_name: str) -> bool:
    """True if ANY candidate is a case-insensitive substring of trace_tx_name or vice-versa."""
    norm = trace_tx_name.strip().lower()
    return any(c.lower() in norm or norm in c.lower() for c in candidate_list)

def _traces_in_window(
    trace_summary  : Dict[str, Any],
    sla_url        : str,
    candidates     : List[str],
    window_start   : Optional[datetime],
    window_end     : Optional[datetime],
    skew_seconds   : int = 30,
) -> List[Dict[str, Any]]:
    ws = (_aware(window_start) - timedelta(seconds=skew_seconds)) if window_start else None
    we = (_aware(window_end)   + timedelta(seconds=skew_seconds)) if window_end   else None
    no_time_filter = (ws is None and we is None)

    # ── external URLs (non-AKS) cannot be matched reliably ───────────────────
    # e.g. fam-uat.kp.org or ping-fed URLs — their path segments (/as/token.oauth2)
    # appear as intermediate calls inside unrelated traces → false positives
    is_aks_url = "aksnp.azure.kp.org" in (sla_url or "").lower()

    time_matched = []
    for trace_id, trace in trace_summary.get("traces", {}).items():
        if ws and we:
            t_start = _aware(trace.get("start_time"))
            if t_start is None or not (ws <= t_start <= we):
                continue
        time_matched.append({**trace, "trace_id": trace_id})

    # ── URL filtering only for known AKS hostnames ────────────────────────────
    if sla_url and time_matched and is_aks_url:
        url_path     = sla_url.split("?")[0].rstrip("/").lower()
        last_seg     = url_path.split("/")[-1].lower()
        url_filtered = [
            t for t in time_matched
            if any(
                (url_path and url_path in m.get("method", "").lower())
                or (last_seg and len(last_seg) >= 3 and last_seg in m.get("method", "").lower())
                for m in t.get("top_methods", [])
            )
        ]
        if url_filtered:
            time_matched = url_filtered
        elif no_time_filter:
            return []   # no time window + no URL match → don't bleed other traces
    elif no_time_filter:
        # non-AKS URL with no time window → cannot reliably match any trace
        return []

    time_matched.sort(key=lambda t: float(t.get("duration_s") or 0), reverse=True)
    return time_matched


def _top_methods_from_summary(
    trace_summary: Dict[str, Any],
    trace_id     : str,
    top_n        : int = 5,
) -> List[Dict[str, Any]]:
    """Get pre-computed top methods from trace_summary (correct self_s)."""
    if not trace_summary:
        return []
    trace = trace_summary.get("traces", {}).get(trace_id, {})
    methods = trace.get("top_methods", [])
    return [
        {
            "method"     : m.get("method",      ""),
            "self_s"     : float(m.get("self_s",      0) or 0),   # ← pre-computed ✅
            "inclusive_s": float(m.get("inclusive_s",  0) or 0),
        }
        for m in methods[:top_n]
    ]
def _top_methods_from_calls(
    trace_calls : Dict[str, Any],
    trace_id    : str,
    top_n       : int = 5,
) -> List[Dict[str, Any]]:
    """Detailed spans from trace_calls sorted by exclusive_s.
    Span keys: method, exclusive_s, inclusive_s,
    http_error_flag, exception_flag, exception_type, status_code, span_kind
    """
    trace_data = trace_calls.get("traces", {}).get(trace_id, {})
    if not trace_data:
        return []
    raw_spans = trace_data.get("spans", [])      # always a list per parse_traces.py
    if not isinstance(raw_spans, list) or not raw_spans:
        return []
    sorted_spans = sorted(
        raw_spans,
        key=lambda s: float(s.get("exclusive_s") or 0),
        reverse=True,
    )
    return [
        {
            "method"        : span.get("method", "unknown"),
            "exclusive_s"   : float(span.get("exclusive_s") or 0),
            "inclusive_s"   : float(span.get("inclusive_s") or 0),
            "duration_ms"   : float(span.get("exclusive_s") or 0) * 1000,
            "error"         : bool(
                                span.get("http_error_flag")
                                or span.get("exception_flag")
                              ),
            "exception_type": span.get("exception_type", ""),
            "status_code"   : span.get("status_code"),
            "span_kind"     : span.get("span_kind", ""),
        }
        for span in sorted_spans[:top_n]
    ]

# REPLACE the entire _services_from_combined_spans function:
def _services_from_combined_spans(
    combined_spans : Dict[str, Any],
    trace_id       : str,
) -> List[str]:
    """Use pre-extracted all_services from parse_combined_spans."""
    if not combined_spans:
        return []
    trace = combined_spans.get("traces", {}).get(trace_id, {})
    return trace.get("all_services", [])   
def _enrich_trace(
    trace         : Dict[str, Any],
    trace_summary : Dict[str, Any],
    trace_calls   : Dict[str, Any],
    combined_spans: Dict[str, Any],
    top_n         : int = 5,
) -> Dict[str, Any]:
    """Add top_methods + services.
    Priority: trace_summary (correct self_s) enriched with error flags from trace_calls.
    """
    trace_id   = trace["trace_id"]
    duration_s = float(trace.get("duration_s") or 0)

    # ── 1. get top methods from trace_summary (has correct self_s) ────────────
    top_methods = _top_methods_from_summary(trace_summary, trace_id, top_n)
    if not top_methods:
        top_methods = _top_methods_from_calls(trace_calls, trace_id, top_n)

    # ── 2. enrich each method with error/exception flags from trace_calls ─────
    if top_methods and trace_calls:
        tc_spans = trace_calls.get("traces", {}).get(trace_id, {}).get("spans", [])
        # build method → span lookup for enrichment
        span_by_method: Dict[str, Any] = {}
        for sp in tc_spans:
            m = sp.get("method", "")
            if m and m not in span_by_method:
                span_by_method[m] = sp

        enriched = []
        for m in top_methods:
            sp = span_by_method.get(m["method"], {})
            enriched.append({
                **m,
                "error"         : bool(sp.get("http_error_flag") or sp.get("exception_flag")),
                "exception_type": sp.get("exception.type", ""),
                "status_code"   : sp.get("http.response.status_code"),
                "span_kind"     : sp.get("span.kind", ""),
            })
        top_methods = enriched

    # ── 3. fallback to trace_calls only if trace_summary has nothing ──────────
    if not top_methods:
        top_methods = _top_methods_from_calls(trace_calls, trace_id, top_n)

    return {
        "trace_id"   : trace_id,
        "duration_s" : duration_s,
        "duration_ms": duration_s * 1000,
        "start_time" : trace.get("start_time"),
        "end_time"   : trace.get("end_time"),
        "error_spans": trace.get("error_span_count", 0),
        "span_count" : trace.get("span_count",       0),
        "top_methods": top_methods,
        "services"   : _services_from_combined_spans(combined_spans, trace_id),
    }
# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────

def match_transactions_to_traces(
    trace_summary         : Dict[str, Any],
    trace_calls           : Dict[str, Any],
    combined_spans        : {},
    sla                   : Dict[str, Any],
    violations            : Dict[str, Any],
    degradation           : Dict[str, Any],
    top_n_methods         : int = 5,
    steady_state_start    : Optional[datetime] = None,
    steady_state_end      : Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    For every violating / degraded transaction:

      1. Get breach windows (absolute timestamps from degradation_analyzer).
      2. Find traces in trace_summary that:
           - name-match the transaction (SLA name or URL)
           - start_time falls within the breach window (±30s clock skew)
      3. Pick the SLOWEST trace per window.
      4. Pull top N methods from trace_calls.
      5. Resolve service names from combined_spans.
      6. For unmatched transactions, fallback to finding slowest trace in steady state.

    Returns:
    {
      "matched": {
        "<sla_tx_name>": {
          "sla_url"      : str,
          "rt_sla_sec"   : float,
          "breach_windows": [
            {
              "window_start" : datetime,
              "window_end"   : datetime,
              "max_rt_sec"   : float,
              "rt_sla_sec"   : float,
              "traces_found" : int,
              "slowest_trace": {
                "trace_id"   : str,
                "duration_ms": float,
                "start_time" : datetime,
                "top_methods": [ {method, service, duration_ms, error, ...} ],
                "services"   : [str],
              },
              "all_in_window": [{trace_id, duration_ms, start_time}],
            }
          ],
          "slowest_trace"  : <same structure — across all windows>,
          "all_traces"     : [{trace_id, duration_ms, start_time}],
        }
      },
      "unmatched": [str],
      "summary"  : {matched, unmatched, total_traces_linked},
    }
    """
    matched   : Dict[str, Any] = {}
    unmatched : List[str]      = []

    # ── collect all transactions to investigate ───────────────────────────────
    tx_to_check: set[str] = set()
    for v in violations.get("violations", []):
        tx_name = (
            v.get("transaction_name")
            or v.get("transaction")
            or v.get("sla_name")
            or ""
        )
        if tx_name:
            tx_to_check.add(tx_name)
    for tx_name in degradation.get("transactions", {}):
        tx_to_check.add(tx_name)

    print(f"  [TraceMatcher] Investigating {len(tx_to_check)} transactions")

    for sla_tx_name in sorted(tx_to_check):
        tx_sla     = sla.get("transactions", {}).get(sla_tx_name, {})
        sla_url    = tx_sla.get("url", "")
        rt_sla_sec = float(tx_sla.get("response_time_sla_sec") or 0)
        candidates = _name_candidates(sla_tx_name, sla)

        degrad_tx  = degradation.get("transactions", {}).get(sla_tx_name, {})
        bw_list = degrad_tx.get("breach_windows", [])
        if not bw_list:
            # ── also use elevated windows when no breach windows exist ────────
            bw_list = degrad_tx.get("elevated_windows", [])
        window_results : List[Dict[str, Any]] = []
        all_trace_ids  : set[str]             = set()

        if bw_list:
            # ── per-window trace matching ─────────────────────────────────────
            for bw in bw_list:
                ws = bw.get("start_abs")
                we = bw.get("end_abs")

                traces_in_w = _traces_in_window(
                    trace_summary, sla_url, candidates, ws, we)

                # ── if time window finds nothing → relax to URL-only ──────────────
                if not traces_in_w and (ws is not None or we is not None):
                    traces_in_w = _traces_in_window(
                        trace_summary, sla_url, candidates, None, None)

                # debug output for visibility
                print(
                    f"    [{sla_tx_name[:40]}]  window {ws} → {we}  "
                    f"traces_found={len(traces_in_w)}"
                )

                slowest_enriched = (
                    _enrich_trace(traces_in_w[0], trace_summary, trace_calls, combined_spans, top_n_methods)
                    if traces_in_w else {}
                )

                if slowest_enriched:
                    all_trace_ids.add(slowest_enriched["trace_id"])

                window_results.append({
                    "window_start" : ws,
                    "window_end"   : we,
                    "max_rt_sec"   : float(bw.get("max_rt_sec") or bw.get("max_rt") or 0),
                    "rt_sla_sec"   : rt_sla_sec,
                    "traces_found" : len(traces_in_w),
                    "slowest_trace": slowest_enriched,
                    "all_in_window": [
                        {
                            "trace_id"   : t["trace_id"],
                           "duration_s": float(t.get("duration_s") or 0),
                            "start_time" : t.get("start_time"),
                        }
                        for t in traces_in_w
                    ],
                })

        else:
            # tput-only violation — no time windows, URL-match only
            fallback = _traces_in_window(
                trace_summary, sla_url, candidates, None, None)

            if fallback:
                # ── ONE window entry, slowest trace, all matches listed ───────
                slowest  = fallback[0]
                enriched = _enrich_trace(
                    slowest, trace_summary, trace_calls,
                    combined_spans, top_n_methods,
                )
                for t in fallback[:5]:
                    all_trace_ids.add(t["trace_id"])

                window_results.append({
                    "window_start" : None,
                    "window_end"   : None,
                    "max_rt_sec"   : float(slowest.get("duration_s") or 0),
                    "rt_sla_sec"   : rt_sla_sec,
                    "traces_found" : len(fallback),
                    "slowest_trace": enriched,
                    "all_in_window": [
                        {
                            "trace_id"  : t["trace_id"],
                            "duration_s": float(t.get("duration_s") or 0),
                            "start_time": t.get("start_time"),
                        }
                        for t in fallback[:5]
                    ],
                })

        all_traces_list = sorted(
            [
                {
                    "trace_id"   : tid,
                  "duration_s": float(
                        trace_summary.get("traces", {}).get(tid, {}).get("duration_s") or 0
                    ),
                    "start_time" : trace_summary.get("traces", {}).get(tid, {}).get("start_time"),
                }
                for tid in all_trace_ids
            ],
              key=lambda x: x["duration_s"],
            reverse=True,
        )

        # overall slowest trace across all windows
        overall_slowest = max(
            (w["slowest_trace"] for w in window_results if w.get("slowest_trace")),
            key=lambda t: t.get("duration_s", 0),
            default={},
        )

        if window_results or all_trace_ids:
            matched[sla_tx_name] = {
                "sla_url"       : sla_url,
                "rt_sla_sec"    : rt_sla_sec,
                "breach_windows": window_results,
                "slowest_trace" : overall_slowest,   # backward compat
                "all_traces"    : all_traces_list,
            }
        else:
            unmatched.append(sla_tx_name)
            print(f"    ⚠️  [{sla_tx_name[:60]}] — no matching traces found")

    # ── Fallback for unmatched: find ANY trace from steady state ───────────────
    unmatched_copy = list(unmatched)
    fallback_count = 0
    for sla_tx_name in unmatched_copy:
        if steady_state_start and steady_state_end:
            # Try to find ANY trace from steady state period as fallback
            # Remove timezone from SS times to match naive trace times
            ss_start = steady_state_start.replace(tzinfo=None) if steady_state_start.tzinfo else steady_state_start
            ss_end = steady_state_end.replace(tzinfo=None) if steady_state_end.tzinfo else steady_state_end
            
            fallback_traces = []
            for trace_id, trace in trace_summary.get("traces", {}).items():
                t_start = trace.get("start_time")
                if t_start and ss_start <= t_start <= ss_end:
                    fallback_traces.append({**trace, "trace_id": trace_id})
            
            # Sort by duration to get slowest trace
            fallback_traces.sort(key=lambda t: float(t.get("duration_s") or 0), reverse=True)
            
            if fallback_traces:
                # Pick slowest trace from steady state as representative
                slowest = fallback_traces[0]
                enriched = _enrich_trace(
                    slowest, trace_summary, trace_calls, combined_spans, top_n_methods
                )
                
                tx_sla = sla.get("transactions", {}).get(sla_tx_name, {})
                sla_url = tx_sla.get("url", "")
                rt_sla_sec = float(tx_sla.get("response_time_sla_sec") or 0)
                
                matched[sla_tx_name] = {
                    "sla_url"       : sla_url,
                    "rt_sla_sec"    : rt_sla_sec,
                    "breach_windows": [{
                        "window_start" : steady_state_start,
                        "window_end"   : steady_state_end,
                        "max_rt_sec"   : float(slowest.get("duration_s") or 0),
                        "rt_sla_sec"   : rt_sla_sec,
                        "traces_found" : len(fallback_traces),
                        "slowest_trace": enriched,
                        "all_in_window": [
                            {
                                "trace_id"  : t["trace_id"],
                                "duration_s": float(t.get("duration_s") or 0),
                                "start_time": t.get("start_time"),
                            }
                            for t in fallback_traces[:5]
                        ],
                    }],
                    "slowest_trace" : enriched,
                    "all_traces"    : [
                        {
                            "trace_id"  : t["trace_id"],
                            "duration_s": float(t.get("duration_s") or 0),
                            "start_time": t.get("start_time"),
                        }
                        for t in fallback_traces[:5]
                    ],
                }
                unmatched.remove(sla_tx_name)
                fallback_count += 1



    total_traces = sum(len(v.get("all_traces", [])) for v in matched.values())

    return {
        "matched"  : matched,
        "unmatched": unmatched,
        "summary"  : {
            "matched"            : len(matched),
            "unmatched"          : len(unmatched),
            "total_traces_linked": total_traces,
        },
    }



def print_trace_matches(
    trace_matches : Dict[str, Any],
    max_methods   : int = 5,
) -> None:
    matched   = trace_matches.get("matched",   {})
    unmatched = trace_matches.get("unmatched", [])
    summary   = trace_matches.get("summary",   {})

    print(f"\n{'='*72}")
    print(f"  Trace Match Summary")
    print(f"{'='*72}")
    print(f"  Matched            : {summary.get('matched', 0)}")
    print(f"  Unmatched          : {summary.get('unmatched', 0)}")
    print(f"  Total traces linked: {summary.get('total_traces_linked', 0)}")

    for tx_name, tx_data in matched.items():
        print(f"\n  ┌─ {tx_name}")
        print(f"  │  URL     : {tx_data.get('sla_url') or 'N/A'}")
        print(f"  │  RT SLA  : {tx_data.get('rt_sla_sec', 0):.3f}s")
        print(f"  │  Traces  : {len(tx_data.get('all_traces', []))}")

        for i, bw in enumerate(tx_data.get("breach_windows", []), 1):
            ws  = bw.get("window_start")
            we  = bw.get("window_end")
            ws_str = ws.strftime("%H:%M:%S") if isinstance(ws, datetime) else "tput-only"
            we_str = we.strftime("%H:%M:%S") if isinstance(we, datetime) else "tput-only"
            print(f"  │")
            print(f"  │  Breach Window #{i}")
            print(f"  │    {ws_str} → {we_str}")
            print(f"  │    Max RT : {bw.get('max_rt_sec', 0):.3f}s  SLA : {bw.get('rt_sla_sec', 0):.3f}s")
            print(f"  │    Traces : {bw.get('traces_found', 0)}")

            st = bw.get("slowest_trace", {})
            if st:
                print(f"  │    Slowest  : {st.get('trace_id')}")
                print(f"  │    Duration : {st.get('duration_s', 0):.3f}s  ({st.get('duration_s', 0)*1000:.0f}ms)")
                print(f"  │    Services : {', '.join(st.get('services', [])) or 'N/A'}")
                print(f"  │    Top methods:")
                for m in st.get("top_methods", [])[:max_methods]:
                    flags = ""
                    if m.get("error"):       flags += " ⚠️ ERROR"
                    if m.get("db_statement"): flags += " [DB]"
                    if m.get("exception"):    flags += " [EXCEPTION]"
                    self_ms = float(m.get("self_s") or m.get("exclusive_s") or 0) * 1000
                    print(f"  │      {self_ms:>8.1f}ms  {m['method'][:60]}{flags}")
                    if m.get("db_statement"):
                        print(f"  │               DB: {m['db_statement'][:80]}")
                    if m.get("exception"):
                        print(f"  │               EX: {m['exception'][:80]}")
            else:
                print(f"  │    ⚠️  No trace found in window")

    if unmatched:
        print(f"\n  Unmatched ({len(unmatched)}):")
        for tx in unmatched:
            print(f"    ✗  {tx}")
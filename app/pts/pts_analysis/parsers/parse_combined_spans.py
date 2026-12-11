import csv, re
from collections import defaultdict
from typing import Dict, Any, List, Optional


def parse_combined_spans(file_path: str) -> Dict[str, Any]:
    """
    Parse combined_spans.csv to extract:
      1. trace_id → primary service name  (for "Service Belongs To" column)
      2. trace_id → all services involved  (for impacted service chain)
      3. trace_id → host names             (for utilization correlation)
      4. url_path → service name mapping   (for unmatched trace lookup)

    Strategy for "primary service":
      - Find the first SERVER span (span.kind='server') that is NOT the ingress
        (i.e., dt.entity.service.entity.name does not end with ':80,443')
      - That service is the entry-point application service for the trace.

    Returns:
        {
            "total_spans"  : int,
            "total_traces" : int,
            "traces": {
                "trace_id": {
                    "trace_id"        : str,
                    "primary_service" : str,   # first non-ingress server span service
                    "all_services"    : List[str],
                    "hosts"           : List[str],
                    "entry_url"       : str,   # url.path of first span
                    "spans"           : [
                        {
                            "span_id"     : str,
                            "service"     : str,
                            "host"        : str,
                            "url_path"    : str,
                            "span_kind"   : str,
                            "method_label": str,
                            "duration_s"  : float,
                            "status_code" : int,
                            "is_failed"   : bool,
                            "has_error"   : bool,
                            "exception"   : str,
                        },
                        ...
                    ]
                },
                ...
            },
            "service_url_map": {
                "/snow"                                     : "perf-vve-bff-zoomapp-*-*-*-*",
                "/direct/mid/gv/conference/validate"        : "perf-vve-bff-conference-*-*-*-*",
                ...
            }
        }
    """
    traces: Dict[str, Dict] = {}
    service_url_map: Dict[str, str] = {}
    total_spans = 0

    with open(file_path, encoding="utf-8") as f:
        reader = csv.DictReader(f)

        for row in reader:
            total_spans += 1
            trace_id  = row.get("trace.id", "").strip()
            if not trace_id:
                continue

            service   = row.get("dt.entity.service.entity.name", "").strip()
            host      = row.get("dt.entity.host.entity.name", "").strip()
            url_path  = row.get("url.path", "").strip()
            span_kind = row.get("span.kind", "").strip().lower()
            method    = row.get("method_label", "").strip()
            span_id   = row.get("span.id", "").strip()
            duration  = _safe_float(row.get("duration_s"))
            status    = _safe_int(row.get("http_status_int"))
            is_failed = row.get("request.is_failed", "False").strip() == "True"
            exception = row.get("span.events[0][exception.message]", "").strip()
            has_error = bool(exception) or is_failed

            span_entry = {
                "span_id"     : span_id,
                "service"     : service,
                "host"        : host,
                "url_path"    : url_path,
                "span_kind"   : span_kind,
                "method_label": method,
                "duration_s"  : duration,
                "status_code" : status,
                "is_failed"   : is_failed,
                "has_error"   : has_error,
                "exception"   : exception,
            }

            if trace_id not in traces:
                traces[trace_id] = {
                    "trace_id"       : trace_id,
                    "primary_service": None,
                    "all_services"   : [],
                    "hosts"          : [],
                    "entry_url"      : url_path,
                    "spans"          : [],
                }

            trace = traces[trace_id]
            trace["spans"].append(span_entry)

            # track unique services and hosts
            if service and service not in trace["all_services"]:
                trace["all_services"].append(service)

            if host and host not in trace["hosts"]:
                trace["hosts"].append(host)

            # ── primary service: first non-ingress server span ─────────────────
            if (
                span_kind == "server"
                and service
                and not service.endswith(":80,443")
            ):
                # ── capture ALL server span URLs → service map ─────────────────
                if url_path and url_path.lower() not in service_url_map:
                    service_url_map[url_path.lower()] = service

                # ── set primary service from first server span only ────────────
                if trace["primary_service"] is None:
                    trace["primary_service"] = service

    # post-process: fill primary_service fallback
    for trace in traces.values():
        if trace["primary_service"] is None and trace["all_services"]:
            # fallback: first non-ingress service
            for svc in trace["all_services"]:
                if not svc.endswith(":80,443"):
                    trace["primary_service"] = svc
                    break

    total_traces = len(traces)
    print(f"[Debug] Parsed {total_spans:,} spans across {total_traces:,} traces from combined_spans.csv")
    print(f"[Debug] Unique URL→service mappings: {len(service_url_map)}")

    # sample output
    for url, svc in list(service_url_map.items())[:5]:
        print(f"  {url:<55} → {svc}")

    return {
        "total_spans"    : total_spans,
        "total_traces"   : total_traces,
        "traces"         : traces,
        "service_url_map": service_url_map,
    }


def get_service_for_trace(
    trace_id: str,
    combined_spans: Dict[str, Any],
) -> Optional[str]:
    """Get the primary service name for a given trace_id."""
    trace = combined_spans.get("traces", {}).get(trace_id)
    return trace["primary_service"] if trace else None


def get_service_for_url(
    url_path: str,
    combined_spans: Dict[str, Any],
) -> Optional[str]:
    """
    Look up the service that handles a given URL path.
    Handles:
    - exact match
    - partial match (endswith)
    - parameterized patterns: {param} matches any single path segment
    """
    url_map   = combined_spans["service_url_map"]
    url_lower = url_path.lower().strip()

    # exact match
    if url_lower in url_map:
        return url_map[url_lower]

    # partial match — endswith either direction
    for known_url, svc in url_map.items():
        if url_lower.endswith(known_url) or known_url.endswith(url_lower):
            return svc

    # parameterized match — {param} acts as single path-segment wildcard
    # e.g. /{p_launchtype}/sca/gv/conference/validate
    #   →  /[^/]+/sca/gv/conference/validate
    if "{" in url_lower:
        parts          = re.split(r'\{[^}]+\}', url_lower)
        escaped_parts  = [re.escape(p) for p in parts]
        regex_pattern  = '[^/]+'.join(escaped_parts)
        for known_url, svc in url_map.items():
            if re.fullmatch(regex_pattern, known_url):
                return svc

    return None


# ── helpers ────────────────────────────────────────────────────────────────────
def _safe_float(val: Any) -> Optional[float]:
    try:
        return float(val) if val not in (None, "", "nan") else None
    except (ValueError, TypeError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    try:
        return int(float(val)) if val not in (None, "", "nan") else None
    except (ValueError, TypeError):
        return None
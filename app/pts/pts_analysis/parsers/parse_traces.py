import csv
from datetime import datetime
from typing import Dict, Any, List, Optional


def parse_trace_summary(file_path: str) -> Dict[str, Any]:
    """
    Parse trace_summary.csv.

    Returns:
        {
            "traces": {
                "6fe379a7199738e044e01bd534957487": {
                    "trace_id"           : str,
                    "start_time"         : datetime,
                    "end_time"           : datetime,
                    "duration_s"         : float,
                    "span_count"         : int,
                    "error_span_count"   : int,
                    "max_self_s"         : float,
                    "top_methods"        : [
                        {
                            "method"      : str,  # e.g., "POST /kap/kp_integration_services/api_create_transaction"
                            "self_s"      : float,
                            "inclusive_s" : float,
                        },
                        ...  # up to 5 methods
                    ],
                    "source_file"        : str,
                },
                ...
            },
            "meta": {
                "total_traces"   : int,
                "source_file"    : str,
            }
        }
    """
    traces: Dict[str, Dict[str, Any]] = {}

    with open(file_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)

        for row in reader:
            trace_id = row["trace.id"].strip()

            top_methods_str = row.get("max_top_method_self_s", "").strip()
            top_methods     = _parse_top_methods(top_methods_str)

            traces[trace_id] = {
                "trace_id"         : trace_id,
                "start_time"       : _parse_timestamp(row.get("trace_start_time")),
                "end_time"         : _parse_timestamp(row.get("trace_end_time")),
                "duration_s"       : _safe_float(row.get("trace_duration_s")),
                "span_count"       : _safe_int(row.get("span_count")),
                "error_span_count" : _safe_int(row.get("http_error_span_count")),
                "max_self_s"       : _safe_float(row.get("max_self_s")),
                "top_methods"      : top_methods,
                "source_file"      : row.get("source_files", "").strip(),
            }

    print(f"[Debug] Parsed {len(traces)} traces from trace_summary")

    return {
        "traces": traces,
        "meta": {
            "total_traces": len(traces),
            "source_file" : file_path,
        },
    }


def parse_trace_calls(file_path: str) -> Dict[str, Any]:
    """
    Parse trace_calls.csv — detailed span data per trace.

    Returns:
        {
            "traces": {
                "008542df0575c74610483d14063d0404": {
                    "trace_id": str,
                    "spans": [
                        {
                            "span_id"        : str,
                            "parent_id"      : str,
                            "method"         : str,
                            "span_kind"      : str,  # server, client, etc.
                            "start_time"     : datetime,
                            "end_time"       : datetime,
                            "inclusive_s"    : float,
                            "exclusive_s"    : float,
                            "status_code"    : int,
                            "http_error_flag": bool,
                            "exception_flag" : bool,
                            "exception_type" : str,
                            "ordered_index"  : int,
                        },
                        ...
                    ],
                },
                ...
            },
            "meta": {
                "total_traces"   : int,
                "total_spans"    : int,
                "source_file"    : str,
            }
        }
    """
    traces: Dict[str, Dict[str, Any]] = {}
    total_spans = 0

    with open(file_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)

        for row in reader:
            trace_id = row["trace.id"].strip()

            if trace_id not in traces:
                traces[trace_id] = {
                    "trace_id": trace_id,
                    "spans"   : [],
                }

            span = {
                "span_id"        : row.get("span.id", "").strip(),
                "parent_id"      : row.get("span.parent_id", "").strip(),
                "method"         : row.get("method", "").strip(),
                "span_kind"      : row.get("span.kind", "").strip(),
                "start_time"     : _parse_timestamp(row.get("span_start_time")),
                "end_time"       : _parse_timestamp(row.get("span_end_time")),
                "inclusive_s"    : _safe_float(row.get("inclusive_s")),
                "exclusive_s"    : _safe_float(row.get("exclusive_s")),
                "status_code"    : _safe_int(row.get("http.response.status_code")),
                "http_error_flag": _safe_bool(row.get("http_error_flag")),
                "exception_flag" : _safe_bool(row.get("exception_flag")),
                "exception_type" : row.get("exception.type", "").strip(),
                "ordered_index"  : _safe_int(row.get("ordered_index")),
            }

            traces[trace_id]["spans"].append(span)
            total_spans += 1

    # sort spans by ordered_index within each trace
    for trace in traces.values():
        trace["spans"].sort(key=lambda s: s["ordered_index"] or 0)

    print(f"[Debug] Parsed {len(traces)} traces, {total_spans} total spans from trace_calls")

    return {
        "traces": traces,
        "meta": {
            "total_traces": len(traces),
            "total_spans" : total_spans,
            "source_file" : file_path,
        },
    }


def print_trace_summary(data: Dict[str, Any], max_traces: int = 3) -> None:
    """Pretty print trace summary."""
    meta   = data["meta"]
    traces = data["traces"]

    print("=" * 100)
    print("TRACE SUMMARY")
    print("=" * 100)
    print(f"  Source file    : {meta['source_file']}")
    print(f"  Total traces   : {meta['total_traces']}")
    print()

    for i, (trace_id, trace) in enumerate(traces.items()):
        if i >= max_traces:
            print(f"  ... {len(traces) - max_traces} more traces")
            break

        print(f"  Trace ID       : {trace_id}")
        print(f"    Duration     : {trace['duration_s']}s")
        print(f"    Span count   : {trace['span_count']}")
        print(f"    Error spans  : {trace['error_span_count']}")
        print(f"    Max self time: {trace['max_self_s']}s")
        print(f"    Top methods  :")
        for method in trace["top_methods"]:
            print(f"      {method['method']:<60} self={method['self_s']}s  incl={method['inclusive_s']}s")
        print()
    print("=" * 100)


def print_trace_calls(data: Dict[str, Any], max_traces: int = 2, max_spans_per_trace: int = 5) -> None:
    """Pretty print trace calls."""
    meta   = data["meta"]
    traces = data["traces"]

    print("=" * 100)
    print("TRACE CALLS (SPANS)")
    print("=" * 100)
    print(f"  Source file    : {meta['source_file']}")
    print(f"  Total traces   : {meta['total_traces']}")
    print(f"  Total spans    : {meta['total_spans']}")
    print()

    for i, (trace_id, trace) in enumerate(traces.items()):
        if i >= max_traces:
            print(f"  ... {len(traces) - max_traces} more traces")
            break

        spans = trace["spans"]
        print(f"  Trace ID: {trace_id}  ({len(spans)} spans)")
        for j, span in enumerate(spans):
            if j >= max_spans_per_trace:
                print(f"    ... {len(spans) - max_spans_per_trace} more spans")
                break
            print(
                f"    [{span['ordered_index']}] {span['method']:<60} "
                f"excl={span['exclusive_s']}s  incl={span['inclusive_s']}s  "
                f"status={span['status_code']}"
            )
        print()
    print("=" * 100)


# ── helpers ────────────────────────────────────────────────────────────────────
def _parse_top_methods(text: str) -> List[Dict[str, Any]]:
    """
    Parse max_top_method_self_s string:
    "1) POST /kap/... [self=5.053s, incl=5.053s]; 2) POST /as/... [self=0.340s, incl=0.340s]; ..."
    """
    if not text:
        return []

    methods = []
    for item in text.split(";"):
        item = item.strip()
        if not item:
            continue

        # extract method name (before '[')
        if "[" not in item:
            continue
        method_part = item.split("[")[0].strip()
        # remove leading "1) ", "2) " etc.
        if ") " in method_part:
            method_part = method_part.split(") ", 1)[1]

        # extract self and incl times
        self_s = None
        incl_s = None
        if "self=" in item:
            self_s = _extract_seconds(item, "self=")
        if "incl=" in item:
            incl_s = _extract_seconds(item, "incl=")

        methods.append({
            "method"     : method_part,
            "self_s"     : self_s,
            "inclusive_s": incl_s,
        })

    return methods


def _extract_seconds(text: str, prefix: str) -> Optional[float]:
    """Extract float value after prefix, e.g., 'self=5.053s' → 5.053"""
    try:
        start = text.index(prefix) + len(prefix)
        end   = text.index("s", start)
        return float(text[start:end])
    except (ValueError, IndexError):
        return None


def _parse_timestamp(val: Any) -> Optional[datetime]:
    """Parse ISO timestamp, handle multiple formats."""
    if not val:
        return None
    val = str(val).strip()
    # try common formats
    for fmt in [
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%S%z",
    ]:
        try:
            return datetime.strptime(val, fmt)
        except ValueError:
            continue
    return None


def _safe_float(val: Any) -> Optional[float]:
    try:
        return float(val) if val else None
    except (ValueError, TypeError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    try:
        return int(float(val)) if val else None
    except (ValueError, TypeError):
        return None


def _safe_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes")
    return False
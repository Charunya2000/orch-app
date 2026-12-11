import json
from datetime import datetime
from typing import Dict, Any, List, Optional


# ── thresholds (from Jira story) ──────────────────────────────────────────────
CPU_WARN_PCT = 70.0
CPU_CRIT_PCT = 80.0


def parse_resource_utilization(file_path: str) -> Dict[str, Any]:
    """Parse ResourceUtilization.json."""
    with open(file_path, encoding="utf-8") as f:
        raw = json.load(f)

    result_services: Dict[str, Any] = {}

    for svc in raw.get("services", []):
        svc_name  = svc.get("service_name", "unknown")
        all_hosts: Dict[str, Any] = {}

        for sid_entry in svc.get("service_ids", []):
            service_id = sid_entry.get("service_id", "")

            for host_raw in sid_entry.get("hosts", []):
                host_id   = host_raw.get("host_id", "")
                host_name = host_raw.get("host_name", "")

                parsed_host: Dict[str, Any] = {
                    "host_id"   : host_id,
                    "host_name" : host_name,
                    "service_id": service_id,
                }

                for metric in [
                    "cpu", "mem", "disk_usage",
                    "network_bytesRx", "network_bytesTx",
                    "disk_io_read_bytes_per_sec", "disk_io_write_bytes_per_sec",
                    "disk_io_read_time", "disk_io_write_time",
                ]:
                    raw_metric = host_raw.get(metric, {})
                    parsed_host[metric] = _parse_metric(raw_metric) if raw_metric else None

                nt = host_raw.get("network_total", {})
                parsed_host["network_total"] = {
                    "avg": nt.get("avg"),
                    "min": nt.get("min"),
                    "max": nt.get("max"),
                } if nt else None

                parsed_host["alerts"] = _check_thresholds(parsed_host)
                all_hosts[host_id]    = parsed_host

        result_services[svc_name] = {
            "service_name": svc_name,
            "service_id"  : svc.get("service_ids", [{}])[0].get("service_id", ""),
            "host_count"  : svc.get("unique_host_count", len(all_hosts)),
            "hosts"       : all_hosts,
            "summary"     : _summarize_service(all_hosts),
        }

    print(f"[Debug] Parsed {len(result_services)} services from ResourceUtilization.json")

    return {
        "from"          : raw.get("from"),
        "to"            : raw.get("to"),
        "resolution"    : raw.get("resolution", "1m"),
        "total_services": raw.get("total_services", len(result_services)),
        "services"      : result_services,
    }


def parse_service_problems(file_path: str) -> Dict[str, Any]:
    """Parse service_problems.json."""
    with open(file_path, encoding="utf-8") as f:
        raw = json.load(f)

    result_services: Dict[str, Any] = {}

    for svc in raw.get("services", []):
        svc_name = svc.get("service_name", "unknown")
        problems = []

        for prob in svc.get("problems", []):

            # ── evidence ──────────────────────────────────────────────────────
            evidence_raw    = prob.get("evidenceDetails", {}).get("details", [])
            evidence_parsed = []
            root_cause_list = []

            for ev in evidence_raw:
                entity_name   = ev.get("entity", {}).get("name", "")
                grouping_name = (ev.get("groupingEntity") or {}).get("name", "")
                display_name  = ev.get("displayName", "")
                ev_type       = ev.get("evidenceType", "")
                is_root_cause = ev.get("rootCauseRelevant", False)
                svc_label     = grouping_name or entity_name

                if ev_type == "TRANSACTIONAL":
                    before    = ev.get("valueBeforeChangePoint", 0)
                    after     = ev.get("valueAfterChangePoint", 0)
                    unit      = ev.get("unit", "")
                    ev_str    = f"{display_name} on {svc_label}: {before:.2f} → {after:.2f} {unit}"
                elif ev_type == "EVENT":
                    ev_str    = f"{display_name} ({ev.get('eventType', '')}) on {entity_name}"
                else:
                    ev_str    = f"{display_name} on {entity_name}"

                evidence_parsed.append({
                    "type"           : ev_type,
                    "display_name"   : display_name,
                    "entity"         : entity_name,
                    "grouping_entity": grouping_name,
                    "root_cause"     : is_root_cause,
                    "summary"        : ev_str,
                })
                if is_root_cause:
                    root_cause_list.append(ev_str)

            # ── impacted services ──────────────────────────────────────────────
            impacts_raw       = prob.get("impactAnalysis", {}).get("impacts", [])
            impacted_services = []
            for impact in impacts_raw:
                impacted_services.append({
                    "service_name" : impact.get("impactedEntity", {}).get("name", ""),
                    "affected_calls": impact.get("numberOfPotentiallyAffectedServiceCalls", 0),
                })

            problems.append({
                "problem_id"        : prob.get("problemId", ""),
                "display_id"        : prob.get("displayId", ""),
                "title"             : prob.get("title", ""),
                "severity"          : prob.get("severityLevel", ""),
                "status"            : prob.get("status", ""),
                "start_time"        : _epoch_ms_to_datetime(prob.get("startTime")),
                "end_time"          : _epoch_ms_to_datetime(prob.get("endTime")),
                "impact_level"      : prob.get("impactLevel", ""),
                "root_cause_methods": root_cause_list,
                "impacted_services" : impacted_services,
                "evidence"          : evidence_parsed,
            })

        result_services[svc_name] = {
            "service_name" : svc_name,
            "service_ids"  : svc.get("service_ids", []),
            "problem_count": svc.get("problem_count", len(problems)),
            "problems"     : problems,
        }

    print(f"[Debug] Parsed {len(result_services)} services with problems from service_problems.json")

    return {
        "from"                  : raw.get("from"),
        "to"                    : raw.get("to"),
        "total_problems_in_env" : raw.get("total_problems_in_env", 0),
        "total_service_problems": raw.get("total_service_problems", 0),
        "services"              : result_services,
    }


def print_utilization_summary(data: Dict[str, Any], show_alerts_only: bool = False) -> None:
    """Pretty print resource utilization summary."""
    print("=" * 120)
    print("RESOURCE UTILIZATION SUMMARY")
    print("=" * 120)
    print(f"  Period     : {data['from']}  →  {data['to']}")
    print(f"  Resolution : {data['resolution']}")
    print(f"  Services   : {data['total_services']}")
    print()

    for svc_name, svc in data["services"].items():
        summary    = svc["summary"]
        has_alerts = summary["cpu_alerts"] > 0 or summary["mem_alerts"] > 0

        if show_alerts_only and not has_alerts:
            continue

        alert_tag = " ⚠️ ALERTS" if has_alerts else ""
        print(f"  📦 {svc_name}{alert_tag}")
        print(
            f"     Hosts: {svc['host_count']}  |  "
            f"Max CPU: {summary['max_cpu_pct']:.1f}%  |  "
            f"Max Mem: {summary['max_mem_gb']:.1f} GB  |  "
            f"CPU alerts: {summary['cpu_alerts']}  |  "
            f"Mem alerts: {summary['mem_alerts']}"
        )

        for host_id, host in svc["hosts"].items():
            cpu       = host.get("cpu")
            mem       = host.get("mem")
            alerts    = host.get("alerts", [])
            alert_str = f"  ⚠️  {', '.join(a['message'] for a in alerts)}" if alerts else ""
            if cpu and mem:
                print(
                    f"       {host['host_name']:<45}  "
                    f"cpu_avg={cpu['avg']:.1f}%  cpu_max={cpu['max']:.1f}%  "
                    f"mem_avg={mem['avg']:.1f}GB{alert_str}"
                )
            else:
                print(f"       {host['host_name']}")
        print()
    print("=" * 120)


def print_problems_summary(data: Dict[str, Any]) -> None:
    """Pretty print service problems."""
    print("=" * 120)
    print("DYNATRACE SERVICE PROBLEMS")
    print("=" * 120)
    print(f"  Period                 : {data['from']}  →  {data['to']}")
    print(f"  Total problems in env  : {data['total_problems_in_env']}")
    print(f"  Service-related        : {data['total_service_problems']}")
    print()

    for svc_name, svc in data["services"].items():
        print(f"  📦 {svc_name}  ({svc['problem_count']} problems)")
        for prob in svc["problems"]:
            start = prob["start_time"].strftime("%H:%M:%S") if prob["start_time"] else "?"
            end   = prob["end_time"].strftime("%H:%M:%S")   if prob["end_time"]   else "?"
            print(f"     🔴 [{prob['display_id']}] {prob['title']}")
            print(f"        Severity  : {prob['severity']}  |  Status: {prob['status']}")
            print(f"        Time      : {start} → {end}")

            if prob["root_cause_methods"]:
                print(f"        Root cause evidence:")
                for rc in prob["root_cause_methods"]:
                    print(f"          ⚠️  {rc}")

            if prob["impacted_services"]:
                print(f"        Impacted services:")
                for imp in prob["impacted_services"]:
                    print(f"          → {imp['service_name']}  ({imp['affected_calls']:,} affected calls)")

            print(f"        Total evidence items: {len(prob['evidence'])}")
        print()
    print("=" * 120)


# ── internal helpers ──────────────────────────────────────────────────────────
def _parse_metric(raw_metric: Dict) -> Dict[str, Any]:
    """Parse a single metric block with series + avg/min/max."""
    series = []
    for pt in raw_metric.get("series", []):
        ts    = pt.get("ts")
        value = pt.get("value")
        if ts is not None and value is not None:
            series.append({
                "ts"       : ts,
                "timestamp": datetime.fromtimestamp(ts / 1000),
                "value"    : value,
            })
    return {
        "avg"   : raw_metric.get("avg"),
        "min"   : raw_metric.get("min"),
        "max"   : raw_metric.get("max"),
        "series": series,
    }


def _check_thresholds(host: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Check CPU and memory thresholds — return list of alert dicts."""
    alerts = []

    cpu = host.get("cpu")
    if cpu and cpu.get("avg") is not None:
        avg = cpu["avg"]
        mx  = cpu["max"]
        if avg > CPU_CRIT_PCT:
            alerts.append({"metric": "cpu", "level": "critical", "value": avg, "threshold": CPU_CRIT_PCT, "message": f"CPU avg {avg:.1f}% > {CPU_CRIT_PCT}%"})
        elif avg > CPU_WARN_PCT:
            alerts.append({"metric": "cpu", "level": "warning",  "value": avg, "threshold": CPU_WARN_PCT, "message": f"CPU avg {avg:.1f}% > {CPU_WARN_PCT}%"})
        if mx > CPU_CRIT_PCT:
            alerts.append({"metric": "cpu", "level": "critical", "value": mx,  "threshold": CPU_CRIT_PCT, "message": f"CPU max {mx:.1f}% > {CPU_CRIT_PCT}%"})

    mem = host.get("mem")
    if mem and mem.get("avg") is not None and mem.get("max") is not None:
        avg        = mem["avg"]
        mx         = mem["max"]
        growth_pct = ((mx - avg) / avg * 100) if avg > 0 else 0
        if growth_pct > 20:
            alerts.append({"metric": "mem", "level": "warning", "value": mx, "threshold": avg, "message": f"Mem growth {growth_pct:.1f}% during test"})

    return alerts


def _summarize_service(hosts: Dict[str, Any]) -> Dict[str, Any]:
    """Summarize metrics across all hosts for a service."""
    max_cpu    = 0.0
    max_mem    = 0.0
    cpu_alerts = 0
    mem_alerts = 0

    for host in hosts.values():
        cpu = host.get("cpu")
        mem = host.get("mem")
        if cpu and cpu.get("max") is not None:
            max_cpu = max(max_cpu, cpu["max"])
        if mem and mem.get("max") is not None:
            max_mem = max(max_mem, mem["max"])
        for alert in host.get("alerts", []):
            if alert["metric"] == "cpu":
                cpu_alerts += 1
            elif alert["metric"] == "mem":
                mem_alerts += 1

    return {
        "max_cpu_pct": max_cpu,
        "max_mem_gb" : max_mem,
        "cpu_alerts" : cpu_alerts,
        "mem_alerts" : mem_alerts,
    }


def _epoch_ms_to_datetime(epoch_ms: Any) -> Optional[datetime]:
    """Convert epoch milliseconds to datetime."""
    try:
        return datetime.fromtimestamp(int(epoch_ms) / 1000) if epoch_ms else None
    except (ValueError, TypeError):
        return None
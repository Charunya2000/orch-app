from __future__ import annotations
import json
import os
from datetime import datetime
from pathlib  import Path
from typing   import Dict, Any, List


# ── HTML Head ─────────────────────────────────────────────────────────────────

def _html_head() -> str:
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Performance Test SLA Report</title>
<style>
  body       { font-family: Arial, sans-serif; font-size: 13px;
               background: #f5f5f5; margin: 0; padding: 20px; }
  .container { max-width: 1200px; margin: auto; background: #fff;
               padding: 30px; border-radius: 8px;
               box-shadow: 0 2px 8px rgba(0,0,0,0.1); }
  h1         { color: #1a237e; border-bottom: 3px solid #1a237e;
               padding-bottom: 10px; }
  h2         { color: #283593; margin-top: 30px;
               border-left: 4px solid #3949ab; padding-left: 10px; }
  .cards     { display: flex; gap: 15px; margin: 20px 0; }
  .card      { flex: 1; border-radius: 6px; padding: 16px; text-align: center; }
  .card-num  { font-size: 32px; font-weight: bold; }
  .card-lbl  { font-size: 12px; color: #555; margin-top: 4px; }
  .c-blue    { background: #e3f2fd; color: #1565c0; }
  .c-green   { background: #e8f5e9; color: #2e7d32; }
  .c-red     { background: #fce4ec; color: #c62828; }
  .c-orange  { background: #fff3e0; color: #e65100; }
  table      { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 12px; }
  th         { background: #1a237e; color: #fff; padding: 10px 8px; text-align: left; }
  td         { padding: 8px; border-bottom: 1px solid #e0e0e0; vertical-align: top; }
  tr:nth-child(even) { background: #f9f9f9; }
  tr:hover           { background: #e8eaf6; }
  .ok        { color: #2e7d32; font-weight: bold; }
  .fail      { color: #c62828; font-weight: bold; }
  .sub       { font-size: 11px; color: #555; margin-top: 2px; }
  .url       { font-family: monospace; font-size: 10px; color: #555; word-break: break-all; }
</style>
</head>
<body>
<div class="container">"""


# ── Section: Summary Cards ────────────────────────────────────────────────────

def _section_summary(violations_result: Dict[str, Any]) -> str:
    summary    = violations_result["summary"]
    total      = summary["total_checked"]
    passing    = summary["total_passing"]
    violations = total - passing
    no_sla     = len(summary.get("no_sla_entry",  []))
    no_data    = len(summary.get("no_data_in_ss", []))

    return f"""
<h2>📊 Summary</h2>
<table>
  <thead>
    <tr>
      <th style="width:70%">Metric</th>
      <th style="width:30%; text-align:right;">Count</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>Transactions Checked</td>
      <td style="text-align:right;"><b>{total}</b></td>
    </tr>
    <tr>
      <td>Within SLA</td>
      <td style="text-align:right;"><b>{passing}</b></td>
    </tr>
    <tr>
      <td>SLA Violations</td>
      <td style="text-align:right;"><b>{violations}</b></td>
    </tr>
    <tr>
      <td>Unmatched Transactions</td>
      <td style="text-align:right;"><b>{no_sla + no_data}</b></td>
    </tr>
  </tbody>
</table>"""


# ── Section: Passing Transactions ─────────────────────────────────────────────

def _section_passing(violations_result: Dict[str, Any]) -> str:
    passing = violations_result.get("passing", [])
    if not passing:
        return ""

    rows = ""
    for p in sorted(passing, key=lambda x: x["transaction_name"]):
        p95    = p.get("p95_sec")           or 0.0
        rt_sla = p.get("rt_sla_sec")        or 0.0
        actual = p.get("pass_count")        or 0
        target = p.get("throughput_target") or 0
        url    = p.get("url")               or "—"

        rows += f"""
<tr>
  <td><b>{p['transaction_name']}</b><br>
      <span class="url">{url}</span></td>
  <td><span class="ok">✅ Within SLA</span><br>
      <span class="sub">P95: {p95:.2f}s &nbsp;|&nbsp; SLA: {rt_sla:.2f}s</span></td>
  <td><span class="ok">✅ Met</span><br>
      <span class="sub">Actual: {actual:,.0f} &nbsp;|&nbsp; Target: {target:,.0f}</span></td>
</tr>"""

    return f"""
<h2>✅ Transactions Within SLA ({len(passing)})</h2>
<table>
  <thead>
    <tr>
      <th style="width:45%">Transaction Name</th>
      <th style="width:27%">Response Time</th>
      <th style="width:28%">Throughput</th>
    </tr>
  </thead>
  <tbody>{rows}</tbody>
</table>"""


# ── Section: Unmatched Transactions ──────────────────────────────────────────

def _section_unmatched(violations_result: Dict[str, Any]) -> str:
    summary = violations_result.get("summary", {})
    no_sla  = summary.get("no_sla_entry",  [])
    no_data = summary.get("no_data_in_ss", [])

    if not no_sla and not no_data:
        return ""

    html = ""

    if no_sla:
        rows = "\n".join(
            f"<tr><td>{name}</td><td>Found in SteadyState but <b>not in SLA file</b></td></tr>"
            for name in sorted(no_sla)
        )
        html += f"""
<h2>⚠️ Transactions Not Found in SLA File ({len(no_sla)})</h2>
<table>
  <thead>
    <tr>
      <th style="width:60%">Transaction Name</th>
      <th style="width:40%">Reason</th>
    </tr>
  </thead>
  <tbody>{rows}</tbody>
</table>"""

    if no_data:
        rows = "\n".join(
            f"<tr><td>{name}</td><td>Found in SLA file but <b>no SteadyState data</b> — name mismatch or transaction did not run</td></tr>"
            for name in sorted(no_data)
        )
        html += f"""
<h2>⚠️ Transactions Not Found in SteadyState Data ({len(no_data)})</h2>
<table>
  <thead>
    <tr>
      <th style="width:60%">Transaction Name</th>
      <th style="width:40%">Reason</th>
    </tr>
  </thead>
  <tbody>{rows}</tbody>
</table>"""

    return html


# ── Helper: Breach Data Points ────────────────────────────────────────────────

def _breach_windows_html(tx_name: str, degradation: Dict[str, Any]) -> str:
    if not degradation:
        return ""

    tx_deg = degradation.get("transactions", {}).get(tx_name)
    if not tx_deg:
        return ""

    breach_points = tx_deg.get("breach_points", [])
    rt_sla        = tx_deg.get("rt_sla_sec", 0)

    if not breach_points:
        return ""

    rows = ""
    for pt in breach_points:
        ts = pt["timestamp"].strftime("%H:%M:%S") if isinstance(pt["timestamp"], datetime) else str(pt["timestamp"])
        rows += f"""
<tr>
  <td>{ts}</td>
  <td style="color:#c62828;font-weight:bold">{pt['avg_rt_sec']:.3f}s</td>
  <td>{pt['max_rt_sec']:.3f}s</td>
  <td>{rt_sla:.3f}s</td>
  <td style="color:#c62828">+{pt['over_by_sec']:.3f}s</td>
</tr>"""

    return f"""
<details>
  <summary style="cursor:pointer;font-size:11px;color:#c62828;margin-top:4px">
    🔴 {len(breach_points)} data point(s) above SLA — click to expand
  </summary>
  <table style="margin-top:4px;font-size:11px;background:#fff8e1;border:1px solid #ffe082;">
    <thead>
      <tr style="background:#c62828;color:#fff">
        <th>Timestamp</th>
        <th>Avg RT</th>
        <th>Max RT</th>
        <th>SLA</th>
        <th>Over By</th>
      </tr>
    </thead>
    <tbody>{rows}</tbody>
  </table>
</details>"""


# ── Helper: Trace Root Cause ──────────────────────────────────────────────────

def _trace_html(tx_name: str, trace_matches: Dict[str, Any]) -> str:
    if not trace_matches:
        return ""

    match = trace_matches.get("matched", {}).get(tx_name)
    if not match:
        # ── check unmatched list ─────────────────────────────────────────────
        unmatched_list = trace_matches.get("unmatched", [])
        if tx_name in unmatched_list:
            return f"""
<div style="font-size:11px;color:#e65100;background:#fff3e0;
            padding:8px;border-radius:4px;border:1px solid #ffcc80;">
  <b>⚠️ No Trace Found</b><br>
  <span style="color:#555">No matching traces available</span>
</div>"""
        # fallback if tx is not in matched OR unmatched
        return "<span style='font-size:11px;color:#999'>No trace data available</span>"
    slowest = match.get("slowest_trace")
    if not slowest:
        return "<span style='font-size:11px;color:#999'>No trace data</span>"

    trace_id      = slowest.get("trace_id",    "—")
    duration_s    = slowest.get("duration_s",  0)
    error_count   = slowest.get("error_count", 0)
    top_methods   = slowest.get("top_methods", [])
    total_methods = len(top_methods)

    error_badge = ""
    if error_count:
        error_badge = f"<span style='color:#c62828;font-weight:bold'>⚠️ {error_count} error(s)</span><br>"

    method_rows  = ""
    total_self   = 0.0
    for i, m in enumerate(top_methods[:5], 1):
        method      = m.get("method",      "—")
        self_s      = m.get("self_s",      0)
        inclusive_s = m.get("inclusive_s", 0)
        total_self += self_s
        pct       = round(self_s / duration_s * 100, 1) if duration_s else 0
        bar_width = min(int(pct), 100)
        method_rows += f"""
<tr>
  <td style="font-family:monospace;font-size:10px">{i}. {method}</td>
  <td style="text-align:right;color:#c62828;font-weight:bold">{self_s:.3f}s</td>
  <td style="text-align:right;color:#555">{inclusive_s:.3f}s</td>
  <td>
    <div style="background:#e0e0e0;border-radius:3px;height:8px;width:100px">
      <div style="background:#c62828;height:8px;border-radius:3px;width:{bar_width}px"></div>
    </div>
    <span style="font-size:10px;color:#555">{pct}%</span>
  </td>
</tr>"""

    if not method_rows:
        return "<span style='font-size:11px;color:#999'>No span methods available</span>"

    pct_covered = round(total_self / duration_s * 100, 1) if duration_s else 0

    return f"""
<details>
  <summary style="cursor:pointer;font-size:11px;color:#1a237e;margin-top:4px">
    🔍 Trace: {trace_id[:20]}...  ({duration_s:.2f}s total) — click to expand
  </summary>
  {error_badge}
  <table style="margin-top:4px;font-size:11px;background:#e8eaf6;border:1px solid #c5cae9;">
    <thead>
      <tr style="background:#283593;color:#fff">
        <th>Method</th>
        <th>Self Time</th>
        <th>Incl. Time</th>
        <th>% of Total</th>
      </tr>
    </thead>
    <tbody>{method_rows}</tbody>
  </table>
  <span style="font-size:10px;color:#555">
    Top 5 of {total_methods} methods — covering {pct_covered}% of total trace time
  </span>
</details>"""


# ── Section: Violations Table ─────────────────────────────────────────────────



# ── Public Entry Point ────────────────────────────────────────────────────────

def generate_report(
    violations_result: Dict[str, Any],
    run_info         : Dict[str, Any],
    degradation      : Dict[str, Any] = None,
    trace_matches    : Dict[str, Any] = None,
    util_analysis    : Dict[str, Any] = None,    # ← ADD
    rca              : Dict[str, Any] = None,    # ← ADD RCA for impacted services
    common_causes    : List[Dict[str, Any]] = None,   # ← ADD
    key_obs           : Dict[str, Any]      = None,   # ← ADD
    output_dir       : str = "output",
    **kwargs,
) -> Dict[str, str]:

    os.makedirs(output_dir, exist_ok=True)

    html = "\n".join([
        _html_head(),
        _section_key_observations(key_obs or {}),   
        _section_common_causes(common_causes or []),
        _section_summary(violations_result),
        _section_violations(violations_result, degradation, trace_matches, util_analysis, rca),
        _section_passing(violations_result),
        _section_unmatched(violations_result),
        "</div></body></html>",
    ])

    html_path = os.path.join(output_dir, "sla_report.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)

    json_path = os.path.join(output_dir, "sla_report.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(violations_result, f, indent=2, default=str)

    return {"html": html_path, "json": json_path}


def _infra_html(tx_name: str, util_analysis: Dict[str, Any] = None, rca: Dict[str, Any] = None) -> str:
    """Render infra issues and DT problems for a transaction from util_analysis and RCA."""
    # ── collect all infra issues and DT problems ──────────────────────────────
    infra_issues = []
    dt_problems  = []

    # From RCA (primary source for DT problems and infra issues)
    if rca:
        rca_txs = rca.get("transactions", {})
        rca_entry = rca_txs.get(tx_name, {})
        infra_issues.extend(rca_entry.get("infra_issues", []))
        dt_problems.extend(rca_entry.get("dt_problems", []))
    
    # From util_analysis (fallback)
    if util_analysis and not dt_problems:
        tx_util = util_analysis.get("transactions", {}).get(tx_name, {})
        infra_issues.extend(tx_util.get("infra_issues", []))
        dt_problems.extend(tx_util.get("dynatrace_problems", []))

    if not infra_issues and not dt_problems:
        msg = "✅ No infrastructure issues detected"
        return f"<span style='font-size:11px;color:#2e7d32'>{msg}</span>"

    # ── render infra issues (CPU / Mem) ───────────────────────────────────────
    issue_html = ""
    for issue in infra_issues:
        level   = issue.get("level", "warning").upper()
        metric  = issue.get("metric", "").upper()
        host    = issue.get("host",    "unknown")
        message = issue.get("message", "")
        window  = issue.get("window",  "")
        color   = "#c62828" if level == "CRITICAL" else "#e65100"
        icon    = "🔴" if level == "CRITICAL" else "🟡"
        issue_html += f"""
<div style="font-size:11px;color:{color};margin-bottom:3px">
  {icon} <b>[{metric}]</b> {message}
</div>"""

    # ── render DT problems ────────────────────────────────────────────────────
    dt_html = ""
    for prob in dt_problems:
        title    = prob.get("title",    "")
        severity = prob.get("severity", "")
        status   = prob.get("status",   "")
        icon = "🔴" if severity == "CRITICAL" else "🟡" if severity == "PERFORMANCE" else "🔵"
        dt_html += f"""
<div style="font-size:11px;color:#6a1b9a;margin-bottom:3px">
  {icon} <b>{title}</b>
  <div style="color:#555;font-size:9px;margin-top:2px">
    {severity} | {status}
  </div>
</div>"""

    return f"<div>{issue_html}{dt_html}</div>"


def _impacted_services_html(tx_name: str, util_analysis: Dict[str, Any] = None, rca: Dict[str, Any] = None) -> str:
    """Render service name + impacted services column from util_analysis and RCA."""
    # ── primary service name ──────────────────────────────────────────────────
    service_name = "—"
    if util_analysis:
        tx_util = util_analysis.get("transactions", {}).get(tx_name, {})
        services_analyzed = tx_util.get("services_analyzed", [])
        matched_services  = [
            s["matched_to"] for s in services_analyzed if s.get("matched_to")
        ]
        if matched_services:
            service_name = matched_services[0]

    # ── impacted services from RCA + util_analysis ─────────────────────────────
    impacted = []
    
    # From RCA
    if rca:
        rca_txs = rca.get("transactions", {})
        rca_entry = rca_txs.get(tx_name, {})
        impacted.extend(rca_entry.get("impacted_services", []))
        
        # From DT problems in RCA
        for prob in rca_entry.get("dt_problems", []):
            impacted.extend(prob.get("impacted_services", []))
    
    # From util_analysis (fallback)
    if util_analysis and not impacted:
        tx_util = util_analysis.get("transactions", {}).get(tx_name, {})
        for prob in tx_util.get("dynatrace_problems", []):
            impacted.extend(prob.get("impacted_services", []))
    
    impacted = list(dict.fromkeys(impacted))  # dedupe, preserve order

    svc_html = ""
    if service_name != "—":
        svc_html = f"<div style='font-size:11px;color:#1565c0;margin-bottom:4px'>📦 {service_name}</div>"
    else:
        svc_html = "<div style='font-size:11px;color:#999;margin-bottom:4px'>Service not resolved</div>"

    imp_html = ""
    if impacted:
        imp_items = "".join(
            f"<div style='font-size:10px;color:#555'>↳ {s}</div>"
            for s in impacted[:5]
        )
        more = f"<div style='font-size:10px;color:#999'>+{len(impacted)-5} more</div>" \
               if len(impacted) > 5 else ""
        imp_html = f"""
<details style="margin-top:4px">
  <summary style="cursor:pointer;font-size:11px;color:#6a1b9a">
    🔗 {len(impacted)} impacted service(s)
  </summary>
  {imp_items}{more}
</details>"""

    return f"<div>{svc_html}{imp_html}</div>"


# ── Section: Violations Table ─────────────────────────────────────────────────

def _section_violations(
    violations_result: Dict[str, Any],
    degradation      : Dict[str, Any] = None,
    trace_matches    : Dict[str, Any] = None,
    util_analysis    : Dict[str, Any] = None,    # ← ADD
    rca              : Dict[str, Any] = None,    # ← ADD RCA data
) -> str:
    violations = violations_result.get("violations", [])
    if not violations:
        return ""

    rows = ""
    for v in violations:
        tx_name = v["transaction_name"]
        url     = v.get("url") or "—"

        # ── response time cell ────────────────────────────────────────────────
        p95    = v.get("p95_sec")    or 0.0
        rt_sla = v.get("rt_sla_sec") or 0.0
        if v["rt_breach"]:
            breach_by = v.get("rt_breach_by_sec") or 0.0
            pct_over  = round(breach_by / rt_sla * 100, 1) if rt_sla else 0.0
            rt_cell   = f"""<span class="fail">❌ Breached</span><br>
<span class="sub">P95: <b>{p95:.2f}s</b> &nbsp;|&nbsp; SLA: {rt_sla:.2f}s</span><br>
<span class="sub" style="color:#c62828">+{breach_by:.2f}s over ({pct_over:+.1f}%)</span>
{_breach_windows_html(tx_name, degradation)}"""
        else:
            rt_cell = f"""<span class="ok">✅ Within SLA</span><br>
<span class="sub">P95: {p95:.2f}s &nbsp;|&nbsp; SLA: {rt_sla:.2f}s</span>"""

        # ── throughput cell ───────────────────────────────────────────────────
        actual     = v.get("pass_count")               or 0
        target     = v.get("throughput_target")        or 0
        tput_cause = v.get("throughput_cause")         or ""
        tput_rec   = v.get("throughput_recommendation") or ""

        if v["throughput_breach"]:
            short_by  = v.get("throughput_short_by") or 0
            short_pct = round(short_by / target * 100, 1) if target else 0.0

            badge_color = {
                "RT_DEGRADATION": "#c62828",
                "PACING"        : "#e65100",
                "LOAD_CAPACITY" : "#f57f17",
                "BORDERLINE"    : "#2e7d32",
            }.get(tput_cause, "#555")
            badge_icon = {
                "RT_DEGRADATION": "🔴",
                "PACING"        : "⚠️",
                "LOAD_CAPACITY" : "🟡",
                "BORDERLINE"    : "ℹ️",
            }.get(tput_cause, "ℹ️")
            badge_html = f"""
<div style="margin-top:6px;padding:5px 8px;background:#fff8e1;
     border-left:3px solid {badge_color};border-radius:3px;
     font-size:0.82em;color:{badge_color}">
  {badge_icon} <b>{tput_cause}</b>: {tput_rec}
</div>""" if tput_rec else ""

            tp_cell = f"""<span class="fail">❌ Shortfall</span><br>
<span class="sub">Actual: <b>{actual:,.0f}</b> &nbsp;|&nbsp; Target: {target:,.0f}</span><br>
<span class="sub" style="color:#e65100">{short_by:,.0f} short (-{short_pct:.1f}%)</span>
{badge_html}"""
        else:
            tp_cell = f"""<span class="ok">✅ Met</span><br>
<span class="sub">Actual: {actual:,.0f} &nbsp;|&nbsp; Target: {target:,.0f}</span>"""

        # ── trace root cause cell ─────────────────────────────────────────────
        trace_cell = _trace_html(tx_name, trace_matches)

        # ── Part C: service + impacted services cell ──────────────────────────
        service_cell = _impacted_services_html(tx_name, util_analysis, rca)

        # ── Part C: infra issues + DT problems cell ───────────────────────────
        infra_cell = _infra_html(tx_name, util_analysis, rca)

        rows += f"""
<tr>
  <td><b>{tx_name}</b><br>
      <span class="url">{url}</span></td>
  <td>{rt_cell}</td>
  <td>{tp_cell}</td>
  <td>{trace_cell}</td>
  <td>{service_cell}</td>
  <td>{infra_cell}</td>
</tr>"""

    return f"""
<h2>❌ SLA Violations ({len(violations)})</h2>
<div style="max-height:500px;overflow-y:auto;border:1px solid #ddd;border-radius:6px;
     box-shadow:0 1px 3px rgba(0,0,0,0.1)">
  <table style="width:100%;border-collapse:collapse;">
    <thead style="position:sticky;top:0;background:#1a237e;color:#fff;z-index:10">
      <tr>
        <th style="width:18%;padding:10px 8px;text-align:left">Transaction Name</th>
        <th style="width:16%;padding:10px 8px;text-align:left">Response Time</th>
        <th style="width:16%;padding:10px 8px;text-align:left">Throughput</th>
        <th style="width:20%;padding:10px 8px;text-align:left">Root Cause (Trace)</th>
        <th style="width:15%;padding:10px 8px;text-align:left">Service / Impacted</th>
        <th style="width:15%;padding:10px 8px;text-align:left">Infra &amp; DT Issues</th>
      </tr>
    </thead>
    <tbody>{rows}</tbody>
  </table>
</div>"""



def generate_sla_section_html(
    violations_result: Dict[str, Any],
    degradation      : Dict[str, Any] = None,
    trace_matches    : Dict[str, Any] = None,
    util_analysis    : Dict[str, Any] = None,
    rca              : Dict[str, Any] = None,
    common_causes    : List[Dict[str, Any]] = None,
) -> str:
    """
    Return the SLA compliance section as a self-contained HTML string.

    Designed to be embedded inside a larger report (e.g. pts_report.py)
    without writing any files.

    Args:
        violations_result : output of check_sla_violations() or
                            check_sla_violations_async() — both are compatible.
        degradation       : optional — adds breach-window drill-down rows.
        trace_matches     : optional — adds trace root cause column.
        util_analysis     : optional — adds service/infra column.
        rca               : optional — adds impacted services and infra/DT issues.
        common_causes     : optional — adds cross-transaction common root cause section.

    Returns:
        HTML string (no <html>/<body> wrapper — embeddable fragment).
    """
    if not violations_result:
        return ""

    # ── run metadata bar (only present from async/blob version) ───────────────
    run_id    = violations_result.get("run_id")
    ss_dur    = violations_result.get("steady_state_duration_minutes")
    scale     = violations_result.get("throughput_scale_factor", 1.0)

    meta_html = ""
    if any(x is not None for x in (run_id, ss_dur)):
        run_id_str = str(run_id) if run_id is not None else "N/A"
        ss_str     = f"{ss_dur:.1f} min" if ss_dur is not None else "N/A"
        meta_html  = f"""
<div style="display:flex; gap:20px; margin:10px 0 20px; flex-wrap:wrap;">
  <div style="background:#e3f2fd; border-radius:6px; padding:10px 18px; text-align:center;">
    <div style="font-size:18px; font-weight:bold; color:#1565c0;">{run_id_str}</div>
    <div style="font-size:11px; color:#555;">Run ID</div>
  </div>
  <div style="background:#e3f2fd; border-radius:6px; padding:10px 18px; text-align:center;">
    <div style="font-size:18px; font-weight:bold; color:#1565c0;">{ss_str}</div>
    <div style="font-size:11px; color:#555;">Steady State Duration</div>
  </div>
  <div style="background:#e3f2fd; border-radius:6px; padding:10px 18px; text-align:center;">
    <div style="font-size:18px; font-weight:bold; color:#1565c0;">{scale:.2f}×</div>
    <div style="font-size:11px; color:#555;">Throughput Scale Factor</div>
  </div>
</div>"""

    section_html = "\n".join([
        meta_html,
        _section_summary(violations_result),
        _section_common_causes(common_causes or []),
        _section_violations(violations_result, degradation, trace_matches, util_analysis, rca),
        _section_passing(violations_result),
        _section_unmatched(violations_result),
    ])

    return f"""
<div class="sla-scroll-shell">
  <div class="sla-scroll-top" aria-hidden="true">
    <div class="sla-scroll-top-inner"></div>
  </div>
  <div class="sla-scroll-card">
    <div class="sla-scroll-content">
      {section_html}
    </div>
  </div>
</div>"""
def _section_common_causes(common_causes: List[Dict[str, Any]]) -> str:
    if not common_causes:
        return ""

    rows = ""
    for i, c in enumerate(common_causes, 1):
        method        = c.get("method",         "—")
        self_s        = c.get("max_self_s",      0.0)
        trace_id      = c.get("trace_id",        "—")
        affected_tx   = c.get("affected_tx",     [])
        affected_count= c.get("affected_count",  0)

        # color by self_s severity
        if self_s >= 3.0:
            self_color = "#c62828"
        elif self_s >= 1.0:
            self_color = "#e65100"
        else:
            self_color = "#2e7d32"

        # affected transactions as pill badges
        tx_badges = "".join(
            f'<span style="display:inline-block;margin:2px 3px;padding:2px 7px;'
            f'background:#e8eaf6;border-radius:10px;font-size:0.78em;color:#283593">'
            f'{tx}</span>'
            for tx in affected_tx
        )

        rows += f"""
<tr>
  <td style="text-align:center;font-weight:bold;color:#555">#{i}</td>
  <td style="font-family:monospace;font-size:0.88em">{method}</td>
  <td style="text-align:center;font-weight:bold;color:{self_color}">{self_s:.3f}s</td>
  <td style="font-family:monospace;font-size:0.82em;color:#555;word-break:break-all">
    <code>{trace_id}</code>
  </td>
  <td>
    <span style="font-size:0.82em;color:#555;font-weight:bold">
      {affected_count} transaction{"s" if affected_count != 1 else ""}
    </span><br>
    {tx_badges}
  </td>
</tr>"""

    return f"""
<h2 style="margin-top:40px;color:#1a237e;border-bottom:2px solid #3949ab;padding-bottom:6px">
  🔍 Common Root Causes
  <span style="font-size:0.7em;font-weight:normal;color:#555;margin-left:12px">
    Grouped by method — sorted by self time (most expensive first)
  </span>
</h2>
<table style="width:100%;border-collapse:collapse;font-size:0.9em">
  <thead>
    <tr style="background:#3949ab;color:#fff">
      <th style="padding:10px;width:40px">Rank</th>
      <th style="padding:10px;text-align:left">Method</th>
      <th style="padding:10px;width:90px">Self Time</th>
      <th style="padding:10px;width:280px">Trace ID</th>
      <th style="padding:10px;text-align:left">Affected Transactions</th>
    </tr>
  </thead>
  <tbody>
    {rows}
  </tbody>
</table>"""



def _section_key_observations(key_obs: Dict[str, Any]) -> str:
    if not key_obs:
        return ""

    health  = key_obs.get("test_health",        {})
    methods = key_obs.get("critical_methods",   [])
    probs   = key_obs.get("dt_problems",        [])
    alerts  = key_obs.get("utilization_alerts", [])

    total   = health.get("total_transactions",    0)
    passing = health.get("passing",               0)
    failing = health.get("total_violations",      0)
    rt_v    = health.get("rt_violations",         0)
    tp_v    = health.get("throughput_violations", 0)
    comp_f  = health.get("complete_failures",     0)

    health_pct  = round(passing / total * 100, 1) if total else 0.0
    health_color = "#c62828" if health_pct < 70 else "#e65100" if health_pct < 90 else "#2e7d32"

    # ── Card 1: Test Health ───────────────────────────────────────────────────
    card_health = f"""
<div style="flex:1;min-width:220px;background:#fff;border-radius:8px;
     box-shadow:0 1px 4px rgba(0,0,0,.15);padding:18px 20px">
  <div style="font-size:0.8em;font-weight:700;color:#555;text-transform:uppercase;
       letter-spacing:.05em;margin-bottom:10px">🏥 Test Health</div>
  <div style="font-size:2.2em;font-weight:800;color:{health_color}">{health_pct}%</div>
  <div style="font-size:0.82em;color:#777;margin-bottom:12px">
    {passing} of {total} transactions passing
  </div>
  <table style="width:100%;font-size:0.82em;border-collapse:collapse">
    <tr>
      <td style="padding:3px 0;color:#555">RT Violations</td>
      <td style="text-align:right;font-weight:700;color:#c62828">{rt_v}</td>
    </tr>
    <tr>
      <td style="padding:3px 0;color:#555">Throughput Violations</td>
      <td style="text-align:right;font-weight:700;color:#e65100">{tp_v}</td>
    </tr>
    <tr>
      <td style="padding:3px 0;color:#555">Complete Failures</td>
      <td style="text-align:right;font-weight:700;color:#b71c1c">{comp_f}</td>
    </tr>
    <tr>
      <td style="padding:3px 0;color:#555">Passing</td>
      <td style="text-align:right;font-weight:700;color:#2e7d32">{passing}</td>
    </tr>
  </table>
</div>"""

    # ── Card 2: Critical Methods ──────────────────────────────────────────────
    method_rows = ""
    for i, m in enumerate(methods, 1):
        method    = m.get("method",         "—")
        self_s    = m.get("max_self_s",     0.0)
        trace_id  = m.get("trace_id",       "—")
        count     = m.get("affected_count", 0)
        short_tr  = f"{trace_id[:12]}..." if len(trace_id) > 12 else trace_id
        col       = "#c62828" if self_s >= 3 else "#e65100" if self_s >= 1 else "#2e7d32"
        method_rows += f"""
<tr style="border-bottom:1px solid #f0f0f0">
  <td style="padding:6px 4px;font-weight:700;color:#888">#{i}</td>
  <td style="padding:6px 4px;font-family:monospace;font-size:0.82em;
       word-break:break-all">{method}</td>
  <td style="padding:6px 4px;text-align:center;font-weight:700;
       color:{col};white-space:nowrap">{self_s:.3f}s</td>
  <td style="padding:6px 4px;font-size:0.78em;color:#888;white-space:nowrap">
    <code title="{trace_id}">{short_tr}</code>
  </td>
  <td style="padding:6px 4px;text-align:center;font-size:0.82em;
       color:#283593">{count} tx</td>
</tr>"""

    card_methods = f"""
<div style="flex:2;min-width:320px;background:#fff;border-radius:8px;
     box-shadow:0 1px 4px rgba(0,0,0,.15);padding:18px 20px">
  <div style="font-size:0.8em;font-weight:700;color:#555;text-transform:uppercase;
       letter-spacing:.05em;margin-bottom:10px">🔥 Top Critical Methods</div>
  <table style="width:100%;border-collapse:collapse">
    <thead>
      <tr style="border-bottom:2px solid #e8eaf6">
        <th style="padding:4px;font-size:0.78em;color:#888;width:30px">#</th>
        <th style="padding:4px;font-size:0.78em;color:#888;text-align:left">Method</th>
        <th style="padding:4px;font-size:0.78em;color:#888">Self Time</th>
        <th style="padding:4px;font-size:0.78em;color:#888">Trace</th>
        <th style="padding:4px;font-size:0.78em;color:#888">Affected</th>
      </tr>
    </thead>
    <tbody>{method_rows}</tbody>
  </table>
</div>"""

    # ── Card 3: Dynatrace Problems ────────────────────────────────────────────
    sev_color = {
        "PERFORMANCE" : "#e65100",
        "AVAILABILITY": "#c62828",
        "ERROR"       : "#c62828",
        "RESOURCE"    : "#f57f17",
    }
    prob_rows = ""
    for p in probs:
        sev     = p.get("severityLevel", "")
        title   = p.get("title",         "—")
        svcs    = ", ".join(p.get("affected_services",   [])[:3])
        more    = f" +{len(p['affected_services'])-3} more" if len(p.get("affected_services",[])) > 3 else ""
        ev      = ", ".join(p.get("root_cause_evidence", [])[:2]) or "—"
        color   = sev_color.get(sev, "#555")
        status  = p.get("status", "")
        status_badge = (
            f'<span style="background:#ffebee;color:#c62828;padding:1px 6px;'
            f'border-radius:8px;font-size:0.75em">{status}</span>'
            if status == "OPEN" else
            f'<span style="background:#e8f5e9;color:#2e7d32;padding:1px 6px;'
            f'border-radius:8px;font-size:0.75em">{status}</span>'
        )
        prob_rows += f"""
<div style="border-left:3px solid {color};padding:8px 10px;
     margin-bottom:8px;background:#fafafa;border-radius:0 4px 4px 0">
  <div style="font-weight:700;color:{color};font-size:0.88em">
    {title} &nbsp;{status_badge}
  </div>
  <div style="font-size:0.78em;color:#555;margin-top:3px">
    <b>Services:</b> {svcs}{more}
  </div>
  <div style="font-size:0.78em;color:#555;margin-top:2px">
    <b>Evidence:</b> {ev}
  </div>
</div>"""

    if not prob_rows:
        prob_rows = '<div style="color:#2e7d32;font-size:0.85em">✅ No Dynatrace problems detected</div>'

    # ── Card 4: Utilization Alerts ────────────────────────────────────────────
    util_rows = ""
    for a in alerts[:5]:
        col = "#c62828" if a["status"] == "CRITICAL" else "#e65100"
        util_rows += f"""
<div style="display:flex;justify-content:space-between;align-items:center;
     padding:5px 0;border-bottom:1px solid #f0f0f0;font-size:0.82em">
  <span style="color:#333">{a['service']}</span>
  <span style="font-weight:700;color:{col}">
    {a['metric']} avg {a['avg_pct']}% / max {a['max_pct']}%
  </span>
</div>"""

    if not util_rows:
        util_rows = '<div style="color:#2e7d32;font-size:0.85em">✅ All services within utilization thresholds</div>'

    card_issues = f"""
<div style="flex:1.5;min-width:280px;background:#fff;border-radius:8px;
     box-shadow:0 1px 4px rgba(0,0,0,.15);padding:18px 20px">
  <div style="font-size:0.8em;font-weight:700;color:#555;text-transform:uppercase;
       letter-spacing:.05em;margin-bottom:10px">⚡ Dynatrace Problems</div>
  {prob_rows}
  <div style="font-size:0.8em;font-weight:700;color:#555;text-transform:uppercase;
       letter-spacing:.05em;margin:14px 0 8px">📊 Utilization Alerts</div>
  {util_rows}
</div>"""

    return f"""
<h2 style="margin-top:32px;color:#1a237e;border-bottom:2px solid #3949ab;
    padding-bottom:6px">
  📋 Key Observations
</h2>
<div style="display:flex;flex-wrap:wrap;gap:16px;margin-bottom:32px">
  {card_health}
  {card_methods}
  {card_issues}
</div>"""
"""
Local test runner — Phase 1
Run from pts_analysis directory:
    python3 test_local.py
"""
import sys
from pathlib import Path
from analyzers.sla_checker import check_sla_violations, print_violations

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parsers.parse_runinfo    import parse_runinfo, print_runinfo
from parsers.parse_sla        import parse_sla, print_sla
from parsers.parse_loadrunner import parse_duration_file, print_duration
from parsers.parse_loadrunner import parse_duration_file, print_duration
from parsers.name_matcher     import build_name_mapping  
from parsers.parse_avg_response_time import parse_avg_response_time, print_avg_response_time
from analyzers.degradation_analyzer import find_degradation_windows, print_degradation_windows
from parsers.parse_traces import (
    parse_trace_summary,
    parse_trace_calls,
    print_trace_summary,
    print_trace_calls,
)
from analyzers.trace_matcher import match_transactions_to_traces, print_trace_matches
from analyzers.root_cause import assemble_root_cause, assemble_common_causes
from analyzers.key_observations import assemble_key_observations
from parsers.parse_utilization import (
    parse_resource_utilization,
    parse_service_problems,
    print_utilization_summary,
    print_problems_summary,
)
from parsers.parse_combined_spans import parse_combined_spans, get_service_for_trace, get_service_for_url
from analyzers.service_utilization_analyzer import analyze_service_utilization  # ← ADD
from analyzers.root_cause import assemble_root_cause, print_root_cause
from output.report_generator import generate_report

# ── file paths ────────────────────────────────────────────────────────────────
FILES_DIR        = Path(__file__).resolve().parents[1] / "files"
RUNINFO_PATH     = FILES_DIR / "RunInfo.txt"
SLA_PATH         = FILES_DIR / "VVE_SLAs_052026_ReFormatted_v2.xlsx"
STEADY_STATE_PATH = FILES_DIR / "SteadyStateDuration.xlsx"
AVG_RT_PATH = FILES_DIR / "Raw Data - Average Transaction Response Time.csv"
TRACE_SUMMARY_PATH = FILES_DIR / "trace_summary.csv"
TRACE_CALLS_PATH   = FILES_DIR / "trace_calls.csv"
UTIL_DIR = FILES_DIR / "ServicesUtilization"
COMBINED_SPANS_PATH  = FILES_DIR / "combined_spans.csv"   # ← add this


# ── Step 1: Parse RunInfo ─────────────────────────────────────────────────────
print("\n[Step 1] Parsing RunInfo.txt ...")
runinfo = parse_runinfo(str(RUNINFO_PATH))
print_runinfo(runinfo)

# ── Step 2: Parse SLA file ────────────────────────────────────────────────────
print("\n[Step 2] Parsing SLA file ...")
sla = parse_sla(str(SLA_PATH), throughput_scale_factor=runinfo["throughput_scale_factor"])
print_sla(sla)

# ── Step 3: Parse SteadyStateDuration ────────────────────────────────────────
print("\n[Step 3] Parsing SteadyStateDuration.xlsx ...")
steady = parse_duration_file(str(STEADY_STATE_PATH))
print_duration(steady)


# ── Spot check ────────────────────────────────────────────────────────────────
print("\n[Spot Check] VVE_01_BFF_Conference_Validate_API_Direct_01")
t = steady["transactions"].get("VVE_01_BFF_Conference_Validate_API_Direct_01")
s = sla["transactions"].get("VVE_01_BFF_Conference_Validate_API_Direct_01")
if t and s:
    rt_breach      = t["p95_sec"] > s["response_time_sla_sec"]
    tput_breach    = t["pass_count"] < s["throughput_target_scaled"]
    print(f"  P95              : {t['p95_sec']} sec")
    print(f"  RT SLA           : {s['response_time_sla_sec']} sec  → {'❌ BREACH' if rt_breach else '✅ OK'}")
    print(f"  Pass count       : {t['pass_count']}")
    print(f"  Scaled target    : {s['throughput_target_scaled']}  → {'❌ BREACH' if tput_breach else '✅ OK'}")


# ── Step 4: Build name mapping ────────────────────────────────────────────────
print("\n[Step 4] Building SLA ↔ SteadyState name mapping ...")
name_map = build_name_mapping(
    sla_names    = list(sla["transactions"].keys()),
    steady_names = list(steady["transactions"].keys()),
)
print(f"\n  Total mapped transactions: {len(name_map)}")

# ── Step 5: Check SLA violations ──────────────────────────────────────────────
print("\n[Step 5] Checking SLA violations ...")
violations = check_sla_violations(sla, steady, name_map)
print_violations(violations)


# ── Step 6: Parse Average Response Time timeseries ────────────────────────────
print("\n[Step 6] Parsing Average Transaction Response Time CSV ...")
avg_rt = parse_avg_response_time(
    file_path               = str(AVG_RT_PATH),
    test_start_time         = runinfo["test_start_time"],
    steady_state_start_time = runinfo["steady_state_start_time"],
    steady_state_end_time   = runinfo["steady_state_end_time"],
)
print_avg_response_time(avg_rt, max_points=3)

# ── Step 7: Find degradation windows ─────────────────────────────────────────
degradation = find_degradation_windows(avg_rt, sla, name_map)

# ── DEBUG: check which transactions have breach windows ───────────────────────
print("\n[Debug] Degradation keys:")
for k, v in degradation["transactions"].items():
    bw = len(v.get("breach_windows", []))
    ew = len(v.get("elevated_windows", []))
    if bw or ew:
        print(f"  ✅ {k}  breach={bw}  elevated={ew}")
    else:
        print(f"  ⬜ {k}  no windows")


# ── Step 8: Parse trace files ─────────────────────────────────────────────────
trace_summary = parse_trace_summary(str(TRACE_SUMMARY_PATH))
trace_calls   = parse_trace_calls(str(TRACE_CALLS_PATH))

print_trace_summary(trace_summary, max_traces=2)
print_trace_calls(trace_calls, max_traces=2, max_spans_per_trace=5)

combined_spans = parse_combined_spans(str(COMBINED_SPANS_PATH))

# ── DEBUG: confirm combined_spans structure ────────────────────────────────────
print(f"\n[Debug] combined_spans top-level keys: {list(combined_spans.keys())}")
# inspect trace_calls structure correctly
tc_traces = trace_calls.get("traces", {})
first_tc_id    = next(iter(tc_traces))
first_tc_trace = tc_traces[first_tc_id]                  # dict, not string
first_tc_spans = first_tc_trace.get("spans", [])         # list of dicts
print(f"[Debug] trace_calls first id   : {first_tc_id}")
print(f"[Debug] trace_calls trace keys : {list(first_tc_trace.keys())}")
print(f"[Debug] spans count            : {len(first_tc_spans)}")
if first_tc_spans:
    first_span = first_tc_spans[0]
    print(f"[Debug] first span keys        : {list(first_span.keys())}")
    print(f"[Debug] first span method      : {first_span.get('method')}")
    print(f"[Debug] first span exclusive_s : {first_span.get('exclusive_s')}")
    print(f"[Debug] first span http_error  : {first_span.get('http_error_flag')}")
    print(f"[Debug] first span exception   : {first_span.get('exception_type')}")
# ── Step 9: Match violations + degradation to traces ──────────────────────────
print("\n[Step 9] Matching violating + degraded transactions to traces ...")
trace_matches = match_transactions_to_traces(
    trace_summary         = trace_summary,
    trace_calls           = trace_calls,
    combined_spans        = combined_spans,
    sla                   = sla,
    violations            = violations,
    degradation           = degradation,
    steady_state_start    = runinfo["steady_state_start_time"],
    steady_state_end      = runinfo["steady_state_end_time"],
)
print_trace_matches(trace_matches)

# ── DEBUG: check slowest_trace structure ──────────────────────────────────────
print("\n[Debug] slowest_trace keys for first matched tx:")
for tx_name, tx_data in list(trace_matches.get("matched", {}).items())[:1]:
    slowest = tx_data.get("slowest_trace", {})
    print(f"  slowest_trace keys: {list(slowest.keys())}")
    print(f"  trace_id: {slowest.get('trace_id')}")

# ── Step 10: Parse resource utilization ───────────────────────────────────────
print("\n[Step 10] Parsing resource utilization ...")
utilization = parse_resource_utilization(str(UTIL_DIR / "ResourceUtilization.json"))
print_utilization_summary(utilization, show_alerts_only=False)

# ── Step 11: Parse service problems ───────────────────────────────────────────
print("\n[Step 11] Parsing service problems ...")
problems = parse_service_problems(str(UTIL_DIR / "service_problems.json"))
print_problems_summary(problems)

# ── Step 12: Service utilization analysis ─────────────────────────────────────
print("\n[Step 12] Analyzing service utilization ...")
util_analysis = analyze_service_utilization(
    combined_spans   = combined_spans,
    utilization_data = utilization,
    trace_matches    = trace_matches,
    problems_data    = problems,
)
# ── Step 13: Combined spans service mapping ────────────────────────────────────
print("\n[Step 13] Combined spans service mapping ...")
print(f"  Total traces in combined_spans: {len(combined_spans.get('traces', {}))}")
sample_tid = next(iter(combined_spans.get("traces", {})), None)
if sample_tid:
    print(f"  Sample trace_id : {sample_tid}")
    print(f"  Service name    : {get_service_for_trace(sample_tid, combined_spans)}")


# ── Step 14: Assemble Root Cause Analysis ─────────────────────────────────────
print("\n[Step 14] Assembling root cause analysis ...")
rca = assemble_root_cause(
    violations     = violations,
    degradation    = degradation,
    trace_matches  = trace_matches,
    combined_spans = combined_spans,          
    utilization    = utilization,
    problems       = problems,
    util_analysis  = util_analysis,
    sla            = sla,
)
print_root_cause(rca)
common_causes = assemble_common_causes(rca)
print(f"\n[Step 14b] Common causes found: {len(common_causes)}")

key_obs = assemble_key_observations(
    violations_result = violations,
    common_causes     = common_causes,
    problems_path     = str(FILES_DIR / "ServicesUtilization" / "service_problems.json"),
    util_path         = str(FILES_DIR / "ServicesUtilization" / "ResourceUtilization.json"),
)
print(f"\n[Step 14c] Key observations assembled")
print(f"  dt_problems      : {len(key_obs['dt_problems'])}")
print(f"  util_alerts      : {len(key_obs['utilization_alerts'])}")

# ── Step 15 (was 14): Generate Report ─────────────────────────────────────────
print("\n[Step 15] Generating reports ...")
OUTPUT_DIR = Path(__file__).resolve().parents[1] / "output"
report_paths = generate_report(
    violations_result = violations,
    degradation       = degradation,
    trace_matches     = trace_matches,
    util_analysis     = util_analysis,   # ← ADD
    rca               = rca,              # ← ADD RCA for impacted services
    run_info          = runinfo,
    key_obs           = key_obs,           # ← ADD
    common_causes     = common_causes,    # ← ADD THIS
    output_dir        = str(OUTPUT_DIR),
)
print(f"  HTML → {report_paths['html']}")
print(f"  JSON → {report_paths['json']}")
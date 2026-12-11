import re
from datetime import datetime, timedelta
from typing import Dict, Any


def parse_runinfo(file_path: str) -> Dict[str, Any]:
    """
    Parse RunInfo.txt and return extracted time boundaries.

    Expected format:
        RunID:30048
        TestStartTime:06/03/2026 10:16:10-07:00
        TestEndTime:06/03/2026 10:46:48-07:00
        SteadyStateStartTime:00:10:00          <- offset from TestStartTime
        SteadyStateEndTime:00:30:00            <- offset from TestStartTime
    """
    raw: Dict[str, str] = {}

    with open(file_path, "r") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            # partition on first colon only so timestamps are kept intact
            key, sep, value = line.partition(":")
            if sep:
                raw[key.strip()] = value.strip()

    # ------------------------------------------------------------------ helpers
    def parse_abs_datetime(s: str) -> datetime:
        """
        Parse  MM/DD/YYYY HH:MM:SS±HH:MM  →  aware datetime.
        Example: 06/03/2026 10:16:10-07:00
        """
        match = re.match(
            r"(\d{2})/(\d{2})/(\d{4}) (\d{2}:\d{2}:\d{2})([+-]\d{2}:\d{2})",
            s,
        )
        if not match:
            raise ValueError(f"Cannot parse datetime string: '{s}'")
        month, day, year, time_part, tz_part = match.groups()
        iso = f"{year}-{month}-{day}T{time_part}{tz_part}"
        return datetime.fromisoformat(iso)

    def parse_duration(s: str) -> timedelta:
        """Parse  HH:MM:SS  offset string → timedelta."""
        parts = s.split(":")
        if len(parts) != 3:
            raise ValueError(f"Cannot parse duration string: '{s}'")
        h, m, sec = int(parts[0]), int(parts[1]), int(parts[2])
        return timedelta(hours=h, minutes=m, seconds=sec)

    # ------------------------------------------------------------------ parse
    run_id = int(raw["RunID"])
    test_start = parse_abs_datetime(raw["TestStartTime"])
    test_end = parse_abs_datetime(raw["TestEndTime"])

    ss_start_offset = parse_duration(raw["SteadyStateStartTime"])
    ss_end_offset = parse_duration(raw["SteadyStateEndTime"])

    steady_state_start = test_start + ss_start_offset
    steady_state_end = test_start + ss_end_offset

    # ------------------------------------------------------------------ derived
    test_duration_s = (test_end - test_start).total_seconds()
    ss_duration_s = (steady_state_end - steady_state_start).total_seconds()

    result = {
        "run_id": run_id,
        "test_start_time": test_start,
        "test_end_time": test_end,
        "steady_state_start_time": steady_state_start,
        "steady_state_end_time": steady_state_end,
        "test_duration_seconds": test_duration_s,
        "test_duration_minutes": round(test_duration_s / 60, 2),
        "steady_state_duration_seconds": ss_duration_s,
        "steady_state_duration_minutes": round(ss_duration_s / 60, 2),
        "steady_state_duration_hours": round(ss_duration_s / 3600, 4),
        # used later when scaling throughput SLA
        "throughput_scale_factor": ss_duration_s / 3600,
    }

    return result


def print_runinfo(info: Dict[str, Any]) -> None:
    """Pretty print parsed RunInfo for validation."""
    print("=" * 55)
    print("RUN INFO")
    print("=" * 55)
    print(f"  Run ID                  : {info['run_id']}")
    print(f"  Test Start              : {info['test_start_time']}")
    print(f"  Test End                : {info['test_end_time']}")
    print(f"  Test Duration           : {info['test_duration_minutes']} min")
    print(f"  Steady State Start      : {info['steady_state_start_time']}")
    print(f"  Steady State End        : {info['steady_state_end_time']}")
    print(f"  Steady State Duration   : {info['steady_state_duration_minutes']} min")
    print(f"  Throughput Scale Factor : {info['throughput_scale_factor']}  (ss_hours / 1 hour)")
    print("=" * 55)
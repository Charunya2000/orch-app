"""
WLS Job Registration Script
------------------------------
Registers the timestamp-writer test job with the KP Workload Scheduler (WLS).

Schedule: Aug 10 2026 (today) → Aug 12 2026 23:59:59 Pacific Time
Cron:     every 5 minutes during that window

Usage:
    python3 -m app.wls.register_job [register|trigger|list|delete|test-local]

    --local   Point APP_HOST to http://0.0.0.0:8080 (local dev server)
              Use this to verify the endpoint works before deploying.
              Note: WLS is a cloud service and cannot reach localhost.
              The register/trigger actions always target the WLS dev portal.
"""

import argparse
import json
import os
import sys
from pathlib import Path

# Load _config/config.properties when running locally
_config = Path(__file__).parent.parent.parent / "_config" / "config.properties"
if _config.exists():
    with open(_config) as f:
        for line in f:
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip())

try:
    import requests
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except ImportError:
    print("[ERROR] requests not installed.")
    sys.exit(1)

# ── Config ──────────────────────────────────────────────────────────────────
WLS_BASE       = "https://dev-aisvcwls-web-1.aisvc.aksnp.azure.kp.org"
WLS_TOKEN      = os.environ.get("WORKLOAD_SCHEDULER_ACCES_TOKEN", "")
APP_HOST_DEV   = "https://dev-aisvcms-bff-1.aisvc.aksnp.azure.kp.org"
APP_HOST_LOCAL = "http://0.0.0.0:8080"

JOB_NAME   = "aisvc-wls-timestamp-writer"
JOB_GROUP  = "aisvc-dev"
# JOB_URL is resolved at runtime based on --local flag (see main block)

# Every 5 minutes — easy to observe during a 2-day experiment
CRON = "0 */5 * * * ?"

# Experiment window: Aug 10 2026 00:00 PT → Aug 12 2026 23:59 PT
# Pacific Daylight Time = UTC-7  →  Aug 13 2026 06:59 UTC
START_TIME = "2026-08-10T07:00:00Z"   # Aug 10 00:00 PDT in UTC
END_TIME   = "2026-08-13T06:59:59Z"   # Aug 12 23:59 PDT in UTC

HEADERS = {
    "Authorization": f"Bearer {WLS_TOKEN}",
    "Content-Type": "application/json",
    "Accept": "application/json",
}

# WLS v4 API paths (try both; exact path varies by deployment)
JOBS_PATHS = ["/api/jobs", "/scheduler/api/jobs"]


def _post(path: str, payload: dict) -> requests.Response:
    return requests.post(f"{WLS_BASE}{path}", headers=HEADERS, json=payload,
                         timeout=15, verify=False)


def _get(path: str) -> requests.Response:
    return requests.get(f"{WLS_BASE}{path}", headers=HEADERS, timeout=15, verify=False)


def _delete(path: str) -> requests.Response:
    return requests.delete(f"{WLS_BASE}{path}", headers=HEADERS, timeout=10, verify=False)


def register(job_url: str):
    payload = {
        "jobName":        JOB_NAME,
        "jobGroup":       JOB_GROUP,
        "cronExpression": CRON,
        "jobType":        "REST",
        "url":            job_url,
        "httpMethod":     "POST",
        "startTime":      START_TIME,
        "endTime":        END_TIME,
        "description":    (
            "WLS timestamp-writer experiment. "
            "Writes test_<ts>.txt to hptsapis/wls/test/ in Azure Blob. "
            "Runs Aug 10-12 2026."
        ),
        "headers": {},
    }
    print(f"\n[REGISTER] {JOB_NAME}")
    print(f"  URL    : {job_url}")
    print(f"  Cron   : {CRON}  (every 5 min)")
    print(f"  Window : {START_TIME}  →  {END_TIME}")
    for path in JOBS_PATHS:
        r = _post(path, payload)
        print(f"  POST {path} → {r.status_code}")
        print(f"  {r.text[:400]}")
        if r.status_code in (200, 201):
            return
    print("\n[HINT] If 404/405, check the correct API path via the WLS Swagger:")
    print(f"  {WLS_BASE}/swagger-ui.html")

def test_local(app_host: str):
    """Call /api/wls/run directly on localhost — simulates what WLS would send."""
    url = f"{app_host}/api/wls/run"
    print(f"\n[TEST-LOCAL] calling {url}")
    try:
        r = requests.post(url, timeout=15)
        print(f"  Status : {r.status_code}")
        print(f"  Body   : {r.text[:400]}")
        if r.status_code == 200:
            print("\n  OK — check the blob was written:")
            print(f"  GET {app_host}/api/wls/history")
    except Exception as exc:
        print(f"  ERROR: {exc}")
        print("  Is the app running locally? python3 -m run")


def trigger():
    """Fire the job once immediately (manual test)."""
    print(f"\n[TRIGGER] {JOB_NAME}")
    for path in [
        f"/api/jobs/{JOB_GROUP}/{JOB_NAME}/trigger",
        f"/api/jobs/{JOB_NAME}/trigger",
        f"/scheduler/api/jobs/{JOB_NAME}/trigger",
    ]:
        r = _post(path, {})
        print(f"  POST {path} → {r.status_code}: {r.text[:200]}")
        if r.status_code in (200, 204):
            return


def list_jobs():
    print(f"\n[LIST JOBS]")
    for path in JOBS_PATHS:
        r = _get(path)
        print(f"  GET {path} → {r.status_code}")
        if r.status_code == 200:
            print(json.dumps(r.json(), indent=2)[:1500])
            return
        print(f"  {r.text[:200]}")


def delete():
    print(f"\n[DELETE] {JOB_NAME}")
    for path in [
        f"/api/jobs/{JOB_GROUP}/{JOB_NAME}",
        f"/api/jobs/{JOB_NAME}",
    ]:
        r = _delete(path)
        print(f"  DELETE {path} → {r.status_code}: {r.text[:200]}")
        if r.status_code in (200, 204):
            return


def pause():
    """Pause the job — stops firing but keeps it registered (resumable)."""
    print(f"\n[PAUSE] {JOB_NAME}")
    for path in [
        f"/api/jobs/{JOB_GROUP}/{JOB_NAME}/pause",
        f"/api/jobs/{JOB_NAME}/pause",
    ]:
        r = _post(path, {})
        print(f"  POST {path} → {r.status_code}: {r.text[:200]}")
        if r.status_code in (200, 204):
            return


def resume():
    """Resume a previously paused job."""
    print(f"\n[RESUME] {JOB_NAME}")
    for path in [
        f"/api/jobs/{JOB_GROUP}/{JOB_NAME}/resume",
        f"/api/jobs/{JOB_NAME}/resume",
    ]:
        r = _post(path, {})
        print(f"  POST {path} → {r.status_code}: {r.text[:200]}")
        if r.status_code in (200, 204):
            return


if __name__ == "__main__":
    if not WLS_TOKEN:
        print("[ERROR] WORKLOAD_SCHEDULER_ACCES_TOKEN not set")
        sys.exit(1)

    parser = argparse.ArgumentParser(description="WLS timestamp-writer job manager")
    parser.add_argument("action", nargs="?", default="register",
                        choices=["register", "trigger", "list", "delete",
                                 "pause", "resume", "test-local"])
    parser.add_argument("--local", action="store_true",
                        help="Use localhost:8080 as app host (test-local action only)")
    args = parser.parse_args()

    app_host = APP_HOST_LOCAL if args.local else APP_HOST_DEV
    job_url  = f"{app_host}/api/wls/run"

    if args.action == "test-local":
        test_local(app_host)
    elif args.action == "register":
        register(job_url)
    elif args.action == "trigger":
        trigger()
    elif args.action == "list":
        list_jobs()
    elif args.action == "pause":
        pause()
    elif args.action == "resume":
        resume()
    elif args.action == "delete":
        delete()

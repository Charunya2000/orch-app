# WLS Timestamp-Writer Experiment

## What This Is

A minimal end-to-end test that proves KP Workload Scheduler (WLS) can trigger a REST endpoint on this app on a defined cron schedule.

**Experiment:** Every 5 minutes WLS calls `POST /api/wls/run`. The endpoint writes a plain-text file to Azure Blob Storage at:

```
container : hptsapis
path      : wls/test/test_<YYYYMMDDTHHMMSSZ>.txt
content   : WLS test job fired at <timestamp> UTC
```

**Schedule window:** Aug 10 2026 (today) → Aug 12 2026 23:59 Pacific Time

---

## Files

| File | Purpose |
|------|---------|
| `router.py` | FastAPI router — the 3 endpoints WLS calls |
| `register_job.py` | Script to register / trigger / list / delete the WLS job |
| `README.md` | This file |

---

## Step 1 — Wire the router into the app

In `app/_appcourse.py`, inside `create_app()`:

```python
# WLS (Workload Scheduler) experiment
from app.wls.router import wls_router
app.include_router(wls_router, prefix="/api/wls", tags=["WLS Experiment"])
```

Then restart the app. Verify the endpoint is alive:

```bash
curl {base_url}/api/wls/health
# → {"status": "ok", "service": "wls-timestamp-writer"}
```

---

## Step 2 — Register the job with WLS

```bash
python3 -m app.wls.register_job register
```

This sends:

```json
{
  "jobName":        "aisvc-wls-timestamp-writer",
  "jobGroup":       "aisvc-dev",
  "cronExpression": "0 */5 * * * ?",
  "jobType":        "REST",
  "url":            "https://dev-aisvcms-bff-1.aisvc.aksnp.azure.kp.org/api/wls/run",
  "httpMethod":     "POST",
  "startTime":      "2026-08-10T07:00:00Z",
  "endTime":        "2026-08-13T06:59:59Z"
}
```

> **startTime / endTime** are in UTC. Aug 12 23:59 PDT = Aug 13 06:59 UTC.

---

## Step 3 — Manually trigger to verify before waiting for cron

```bash
python3 -m app.wls.register_job trigger
```

Then immediately check that a file appeared in blob storage:

```bash
# Via the app API
curl {base_url}/api/wls/history
```

Or open Azure Storage Explorer:
`hptsapis → wls → test → test_<timestamp>.txt`

---

## Step 4 — Monitor during the window

Check blob history any time:

```
GET /api/wls/history?limit=50
```

Expected response:
```json
{
  "count": 12,
  "files": [
    { "name": "wls/test/test_20260810T150000Z.txt", "last_modified": "2026-08-10T15:00:01Z" },
    ...
  ]
}
```

---

## Step 5 — Clean up after Aug 12

```bash
python3 -m app.wls.register_job delete
```

Then remove the router include from `_appcourse.py` once the experiment is complete.

---

## Endpoints

| Method | Path | Called by |
|--------|------|-----------|
| POST | `/api/wls/run` | WLS on cron schedule |
| GET | `/api/wls/health` | WLS health probe / manual check |
| GET | `/api/wls/history?limit=N` | Manual — lists blob files created |

---

## Cron Reference

| Expression | Meaning |
|-----------|---------|
| `0 */5 * * * ?` | Every 5 minutes |
| `0 0 * * * ?` | Every hour |
| `0 0 8 * * ?` | Daily at 8 AM UTC |

---

## WLS Portal

Portal: `https://dev-aisvcwls-web-1.aisvc.aksnp.azure.kp.org`  
Login: NUID `p168817`  
Token env var: `WORKLOAD_SCHEDULER_ACCES_TOKEN`

---

## Notes

- The endpoint returns `200` immediately and uploads the blob in a background task. This is required by WLS — it times out calls after ~1 minute.
- If the WLS API path differs from `/api/jobs`, run `python3 -m app._prep.scheduler.wls_explore` first to discover the correct path and update `register_job.py`.

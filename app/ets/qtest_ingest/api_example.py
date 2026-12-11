"""
FastAPI Integration Example

Shows how to integrate the qTest ingestion router into your FastAPI application.
"""

# In your main FastAPI app (e.g., app/main.py or app/_app.py):

from fastapi import FastAPI
from app.ets.qtest_ingest import ingest_router

app = FastAPI(title="Orchestration API")

# Mount the qTest ingestion router
app.include_router(
    ingest_router,
    prefix="/api/v1",
)

# Now available at:
#   POST   /api/v1/ingest/trigger      - Trigger ingestion
#   GET    /api/v1/ingest/status/{id}  - Check task status
#   GET    /api/v1/ingest/summary/{id} - Get results summary
#   GET    /api/v1/ingest/health       - Health check
#   GET    /api/v1/ingest/tasks        - List tasks


# ============================================================================
# Example Usage
# ============================================================================

"""
1. TRIGGER FULL IMPORT (dry run)
POST /api/v1/ingest/trigger
{
  "project_ids": [484, 1045],
  "mode": "full",
  "db_name": "qtest_projects_v2",
  "concurrency": 3,
  "dry_run": true
}

Response:
{
  "task_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "pending",
  "progress": {"queued": true}
}


2. CHECK STATUS
GET /api/v1/ingest/status/550e8400-e29b-41d4-a716-446655440000

Response:
{
  "task_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "running",
  "started_at": "2026-05-25T10:30:00Z",
  "progress": {"running": true}
}


3. GET SUMMARY (after completion)
GET /api/v1/ingest/summary/550e8400-e29b-41d4-a716-446655440000

Response:
{
  "task_id": "550e8400-e29b-41d4-a716-446655440000",
  "mode": "auto",
  "full_import_count": 2,
  "incremental_count": 3,
  "total_projects": 5,
  "total_testcases": 1250,
  "total_modules": 45,
  "duration_seconds": 125.3,
  "success": true,
  "errors": []
}


4. HEALTH CHECK
GET /api/v1/ingest/health

Response:
{
  "status": "healthy",
  "timestamp": "2026-05-25T10:35:00Z",
  "active_tasks": 1
}


5. LIST TASKS
GET /api/v1/ingest/tasks?status=completed&limit=5

Response:
[
  {
    "task_id": "550e8400-e29b-41d4-a716-446655440000",
    "status": "completed",
    "started_at": "2026-05-25T10:30:00Z",
    "completed_at": "2026-05-25T10:32:05Z",
    "progress": {"full_import_count": 2, "incremental_count": 3}
  },
  ...
]
"""

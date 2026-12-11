"""
Production qTest Ingestion Pipeline
====================================

A robust, production-grade implementation for syncing qTest project data into MongoDB.

Features:
---------
✅ Full import for new projects (parallel workers)
✅ Incremental sync for existing projects (delta-based on last modified date)
✅ Configurable MongoDB collection names
✅ Comprehensive error handling and logging
✅ Built-in index management for query performance
✅ Batch processing for API requests and DB inserts
✅ Support for both incremental and force-full syncs
✅ CLI with progress reporting and summaries
✅ FastAPI async endpoints for programmatic triggering
✅ Background task execution with status polling
✅ Dry-run validation and testing


Running the Ingestion
=====================

3 ways to run:

1. **Command-line (CLI)**
   python -m app.ets.qtest_ingest.cli

2. **FastAPI Endpoints**
   POST /api/v1/ingest/trigger
   GET  /api/v1/ingest/status/{task_id}
   GET  /api/v1/ingest/summary/{task_id}

3. **Programmatically**
   from app.ets.qtest_ingest import IngestionConfig, QTestIngestionEngine
   
4. **Dry-run Testing**
   python -m app.ets.qtest_ingest.dry_run [--project-ids 484,1045]


Collection Naming
=================

Production collection names in database `qtest_projects_v2`:

  projects_meta   : Project metadata and sync history (summary per project)
  modules_tree    : Module hierarchy and structure  
  testcases_v2    : Full test case details with steps and properties

Legacy mode (for backward compatibility):
  projects
  modules
  testcases


Architecture
============

The implementation is organized into modular components:

  config.py
    ├─ IngestionConfig      : Complete configuration (loads from app.config.Config)
    ├─ QTestCollections     : Configurable collection naming
    └─ from_global_config() : Load from centralized app.config.Config

  utils.py
    ├─ Global config access : QTEST_URL, QTEST_API_TOKEN, MONGO_CONN_STR
    ├─ get_qtest_headers()  : HTTP headers for API requests
    └─ validate_config()    : Config validation helper

  models.py
    ├─ ProjectMetadata      : Project summary document model
    ├─ ModuleNode           : Module hierarchy node model
    ├─ TestCase             : Complete test case model with steps
    ├─ TestCaseProperties   : Extracted test properties
    └─ SyncResult           : Operation result tracking

  ingestion.py
    ├─ QTestIngestionEngine : Main ingestion orchestrator
    ├─ API request helpers  : qTest API communication
    ├─ Data normalization   : qTest → MongoDB conversion
    ├─ Full import logic    : Complete data reload
    ├─ Incremental sync     : Delta-based updates
    └─ Index management     : Performance optimization

  cli.py
    ├─ Command-line interface
    ├─ Argument parsing
    └─ Result reporting

  api.py
    ├─ FastAPI router (async endpoints)
    ├─ Background task execution
    ├─ Task status tracking
    ├─ Dry-run support
    └─ Health checks

  dry_run.py
    ├─ Configuration validation
    ├─ API connectivity tests
    ├─ Sample data fetching
    └─ Index creation verification


Usage Examples
==============

# 1. Run all projects (full import + incremental)
python -m app.ets.qtest_ingest.cli

# 2. Sync specific projects with full import
python -m app.ets.qtest_ingest.cli --project-ids 484,1045 --full

# 3. Use custom database for testing/development
python -m app.ets.qtest_ingest.cli --db-name qtest_projects_v2_dev

# 4. Increase logging and parallelism
python -m app.ets.qtest_ingest.cli --log-level DEBUG --full-import-concurrency 5

# 5. Use legacy collection names for migration
python -m app.ets.qtest_ingest.cli --legacy-collections


FastAPI Integration
====================

The ingestion pipeline exposes async endpoints via FastAPI for programmatic control:

**Mount in your FastAPI app:**
```python
from fastapi import FastAPI
from app.ets.qtest_ingest import ingest_router

app = FastAPI()
app.include_router(ingest_router, prefix="/api/v1")
```

**Available Endpoints:**

POST /api/v1/ingest/trigger
  Trigger async ingestion task
  Body: {
    "project_ids": [484, 1045],      # Optional: specific projects or null for all
    "mode": "auto",                   # "auto", "full", or "incremental"
    "db_name": "qtest_projects_v2",   # MongoDB database name
    "concurrency": 3,                 # Parallel workers (1-10)
    "dry_run": false                  # Validate without writing to DB
  }
  Response: { "task_id": "...", "status": "pending" }

GET /api/v1/ingest/status/{task_id}
  Get current task status
  Response: { "task_id": "...", "status": "running", "progress": {...} }

GET /api/v1/ingest/summary/{task_id}
  Get results summary (after completion)
  Response: { 
    "task_id": "...", 
    "full_import_count": 2,
    "incremental_count": 3,
    "total_testcases": 1250,
    "total_modules": 45,
    "duration_seconds": 125.3,
    "success": true
  }

GET /api/v1/ingest/health
  Health check
  Response: { "status": "healthy", "active_tasks": 1 }

GET /api/v1/ingest/tasks?status=completed&limit=5
  List tasks (filter by status, limit results)
  Response: [{ "task_id": "...", "status": "completed", ... }]

**Example Client Usage:**
```python
import requests
import time

# Trigger ingestion
response = requests.post(
    "http://localhost:8000/api/v1/ingest/trigger",
    json={
        "project_ids": [484, 1045],
        "mode": "full",
        "dry_run": False,
    }
)
task_id = response.json()["task_id"]

# Poll status
while True:
    status_resp = requests.get(f"http://localhost:8000/api/v1/ingest/status/{task_id}")
    status = status_resp.json()["status"]
    print(f"Status: {status}")
    if status in ["completed", "failed"]:
        break
    time.sleep(2)

# Get summary
summary_resp = requests.get(f"http://localhost:8000/api/v1/ingest/summary/{task_id}")
summary = summary_resp.json()
print(f"Result: {summary['full_import_count']} full, {summary['incremental_count']} incremental")
```


Dry-Run Testing
===============

Validate configuration and test API connectivity without writing to MongoDB:

```bash
# Test configuration only
python -m app.ets.qtest_ingest.dry_run --dry-api-calls

# Test specific projects
python -m app.ets.qtest_ingest.dry_run --project-ids 484,1045

# Verbose output
python -m app.ets.qtest_ingest.dry_run --verbose

# Super dry-run (only config validation)
python -m app.ets.qtest_ingest.dry_run --dry-api-calls
```

**Tests performed:**
1. Configuration validation (required env vars)
2. API connectivity (fetch projects list)
3. Project data fetch (sample modules and test cases)
4. Index creation logic


Programmatic Usage
===================

from app.ets.qtest_ingest import (
    IngestionConfig,
    QTestIngestionEngine,
)
from app._getConfig import setProcessEnvironment

# Set up Azure keyvault access
setProcessEnvironment()

# Create config from global app.config.Config
config = IngestionConfig.from_global_config(
    db_name="qtest_projects_v2",
    use_legacy_collections=False,
)

# Run ingestion
engine = QTestIngestionEngine(config)
try:
    summary = engine.run(
        project_ids=[484, 1045],  # Optional: specific projects
        force_full=False,          # Optional: force full import
    )
    print(summary)
finally:
    engine.close()


Environment Variables
=======================

Configuration is managed centrally via app.config.Config, which supports:

**Remote (Azure Keyvault) Mode:**
All settings via `host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.{setting}`

  - ...mongodb.connString       → AZURE_COSMOS_STRING
  - ...qtest.token             → QTEST_API_TOKEN
  - ...qtest.url               → QTEST_URL (optional, has default)

**Local / Development Mode:**
Simple environment variables:

  AZURE_COSMOS_STRING           : MongoDB connection string (required)
  QTEST_URL                     : qTest API base URL (default: https://qtest.appl.kp.org)
  QTEST_API_TOKEN               : qTest API bearer token (required)
  QTEST_PROJECT_ID              : Default project ID (default: 484)
  QTEST_DB_NAME                 : MongoDB database name (default: qtest_projects_v2)


Configuration from Environment
================================

# Centralized config via app.config.Config
config = IngestionConfig.from_global_config()

# Override database name
config = IngestionConfig.from_global_config(db_name="qtest_projects_v2_custom")

# Use legacy collection names for backward compatibility
config = IngestionConfig.from_global_config(use_legacy_collections=True)


MongoDB Indexes
================

Automatically created for performance:

Projects collection:
  - projectId (unique)
  - updatedAt (for sorting/filtering by last sync)

Modules collection:
  - (qtestModuleId, projectId) (unique compound index)
  - (projectId, name)

Test cases collection:
  - (qtestId, projectId) (unique compound index)
  - (projectId, type)
  - (projectId, moduleId)
  - (pid, projectId)
  - name


Sync Strategy
==============

FULL IMPORT
-----------
When:
  - Project doesn't exist in MongoDB
  - User specifies --full flag
  - Last sync date is missing

Process:
  1. Delete all documents for the project
  2. Fetch all modules recursively
  3. Fetch all test cases per module
  4. Fetch full details via search API in batches
  5. Insert normalized documents
  6. Create/update project metadata
  7. Refresh indexes

INCREMENTAL SYNC
----------------
When:
  - Project exists with last updated timestamp
  - No --full flag specified

Process:
  1. Fetch all modules (refresh)
  2. Upsert modules with new/changed data
  3. Search for test cases modified since last sync
  4. Upsert test cases with new/changed data
  5. Update project metadata with new counts
  6. Refresh indexes

Advantages:
  ✅ Faster for existing projects
  ✅ Preserves history and relationships
  ✅ Reduces API calls
  ✅ Lower database I/O


Error Handling
===============

The engine implements resilient error handling:

  - API failures: Logs warning, continues with best-effort
  - Network timeouts: Configurable request timeout
  - Database errors: Logged with context
  - Batch processing: Continues if individual batch fails
  - User interruption: Graceful shutdown on Ctrl+C

All results include success/error status for downstream processing.


Monitoring and Logging
======================

Structured logging with levels:
  - DEBUG: Detailed operation info
  - INFO: Progress and summaries
  - WARNING: Recoverable issues
  - ERROR: Failures and exceptions

Example output:
  2026-05-25 10:30:45 - app.ets.qtest_ingest.ingestion - INFO - Full import completed: ✅ MyProject (full): 1250 test cases, 45 modules (12.3s)


Performance Considerations
===========================

API Request Batching:
  - Test case details: 50 IDs per request (configurable)
  - DB inserts: 100 documents per batch
  - Pagination: 200 items per page (configurable)

Parallelism:
  - Full imports: 3 concurrent workers (configurable)
  - Incremental syncs: Sequential (API-limited)

Recommended Tuning:
  - Small projects (< 100 test cases): 1 worker
  - Medium projects (100-1000): 3 workers (default)
  - Large projects (> 1000): 5 workers

Database Performance:
  - Indexes created automatically
  - Unique constraints prevent duplicates
  - Batch inserts for throughput


Troubleshooting
================

Issue: "Missing required configuration"
  → Check AZURE_COSMOS_STRING, QTEST_URL, QTEST_API_TOKEN environment variables

Issue: "Connection timeout"
  → Increase QTEST_REQUEST_TIMEOUT or check network connectivity

Issue: "Duplicate key error"
  → Database inconsistency; try --full for affected project

Issue: "Memory usage high"
  → Reduce batch size or concurrent workers

Issue: "API rate limiting"
  → Reduce concurrent workers or add delays between requests


Migration from Prep Version
=============================

To migrate from app._prep.qtest_ingestion to app.ets.qtest_ingest:

1. Option A: Use new collection names (recommended)
   - New data goes to projects_meta, modules_tree, testcases_v2 (database: qtest_projects_v2)
   - Old data remains in projects, modules, testcases (database: qtest_projects)

2. Option B: Keep old collection names
   - Run with --legacy-collections flag
   - Uses projects, modules, testcases as before

3. Option C: Migrate data
   - Export old collections
   - Create new collections with better structure
   - Import with new names


Version
=======

Production Grade qTest Ingestion: v1.0.0
Replaces: app._prep.qtest_ingestion (prep version)
Recommended for: Production deployments
"""

from .config import IngestionConfig, QTestCollections
from .ingestion import QTestIngestionEngine
from .models import SyncResult

__all__ = [
    "IngestionConfig",
    "QTestCollections", 
    "QTestIngestionEngine",
    "SyncResult",
]

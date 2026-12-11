"""
FastAPI router for qTest ingestion pipeline.

Provides async endpoints to trigger, monitor, and control qTest data ingestion
into MongoDB with support for full imports, incremental syncs, and dry runs.
"""

import asyncio
import logging
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional, Dict, Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, BackgroundTasks
from pydantic import BaseModel, Field

from .config import IngestionConfig
from .ingestion import QTestIngestionEngine
from .utils import validate_config

logger = logging.getLogger(__name__)

# Create router
ingest_router = APIRouter(prefix="/ingest", tags=["qtest-ingestion"])

# Global ingestion state tracking
_ingestion_tasks: Dict[str, Dict[str, Any]] = {}
_INGESTION_TIMEOUT_SECONDS = 3600  # 1 hour


# ============================================================================
# Enums & Models
# ============================================================================

class IngestMode(str, Enum):
    """Ingestion mode"""
    FULL = "full"
    INCREMENTAL = "incremental"
    AUTO = "auto"  # Full for new projects, incremental for existing


class IngestionRequest(BaseModel):
    """Request to trigger ingestion"""
    project_ids: Optional[List[int]] = Field(
        None, description="Specific project IDs to sync (None = all projects)"
    )
    mode: IngestMode = Field(
        IngestMode.AUTO, description="Ingestion mode (auto/full/incremental)"
    )
    db_name: str = Field(
        "qtest_projects_v2", description="MongoDB database name"
    )
    concurrency: int = Field(
        3, description="Parallel workers for full imports (1-10)"
    )
    dry_run: bool = Field(
        False, description="Perform dry run without writing to MongoDB"
    )


class IngestionStatus(BaseModel):
    """Current ingestion task status"""
    task_id: str = Field(..., description="Unique task ID")
    status: str = Field(
        ..., description="Status: pending, running, completed, failed"
    )
    started_at: Optional[datetime] = Field(None, description="Start time")
    completed_at: Optional[datetime] = Field(None, description="Completion time")
    progress: Dict[str, Any] = Field(default_factory=dict, description="Progress info")
    error: Optional[str] = Field(None, description="Error message if failed")


class IngestionSummary(BaseModel):
    """Ingestion execution summary"""
    task_id: str = Field(..., description="Task ID")
    mode: str = Field(..., description="Ingestion mode used")
    full_import_count: int = Field(0, description="Number of full imports")
    incremental_count: int = Field(0, description="Number of incremental syncs")
    total_projects: int = Field(0, description="Total projects synced")
    total_testcases: int = Field(0, description="Total test cases in DB")
    total_modules: int = Field(0, description="Total modules in DB")
    duration_seconds: float = Field(0, description="Total duration in seconds")
    success: bool = Field(True, description="Whether ingestion succeeded")
    errors: List[str] = Field(default_factory=list, description="Error messages")


# ============================================================================
# Async Ingestion Execution
# ============================================================================

async def _run_ingestion_async(
    task_id: str,
    config: IngestionConfig,
    project_ids: Optional[List[int]],
    force_full: bool,
    dry_run: bool,
) -> None:
    """
    Run ingestion in background task.
    
    Updates global _ingestion_tasks with progress and results.
    """
    task_info = _ingestion_tasks[task_id]
    
    try:
        task_info["status"] = "running"
        task_info["started_at"] = datetime.now(timezone.utc).isoformat()
        
        logger.info(f"[{task_id}] Starting ingestion: dry_run={dry_run}")
        
        # Run ingestion in executor to avoid blocking
        loop = asyncio.get_running_loop()
        
        if dry_run:
            # For dry run, just validate config and log
            config.validate()
            result = {
                "full_import_results": [],
                "incremental_results": [],
                "db_counts": {"projects": 0, "modules": 0, "testcases": 0},
                "total_duration_seconds": 0,
            }
            logger.info(f"[{task_id}] Dry run validation passed")
        else:
            # Execute real ingestion
            engine = QTestIngestionEngine(config)
            try:
                result = await loop.run_in_executor(
                    None,
                    lambda: engine.run(
                        project_ids=project_ids,
                        force_full=force_full,
                    ),
                )
            finally:
                engine.close()
        
        # Process results
        full_results = result.get("full_import_results", [])
        incr_results = result.get("incremental_results", [])
        
        errors = []
        for r in full_results + incr_results:
            if not r.get("success"):
                errors.append(f"{r.get('project_name', 'unknown')}: {r.get('error', 'unknown')}")

        partial_projects = []
        for r in full_results + incr_results:
            if r.get("success") and r.get("partial"):
                partial_projects.append(
                    {
                        "project_id": r.get("project_id"),
                        "project_name": r.get("project_name"),
                        "sync_type": r.get("sync_type"),
                        "warnings": r.get("warnings") or [],
                    }
                )
        
        task_info["status"] = "completed"
        task_info["completed_at"] = datetime.now(timezone.utc).isoformat()
        task_info["result"] = {
            "full_import_count": len([r for r in full_results if r.get("success")]),
            "incremental_count": len([r for r in incr_results if r.get("success")]),
            "total_projects": len(full_results) + len(incr_results),
            "total_testcases": result.get("db_counts", {}).get("testcases", 0),
            "total_modules": result.get("db_counts", {}).get("modules", 0),
            "duration_seconds": result.get("total_duration_seconds", 0),
            "success": len(errors) == 0,
            "errors": errors,
            "partial_project_count": len(partial_projects),
            "partial_projects": partial_projects,
        }
        
        logger.info(
            f"[{task_id}] Ingestion completed: "
            f"{task_info['result']['full_import_count']} full, "
            f"{task_info['result']['incremental_count']} incremental"
        )
        
    except Exception as exc:
        logger.exception(f"[{task_id}] Ingestion failed: {exc}")
        task_info["status"] = "failed"
        task_info["completed_at"] = datetime.now(timezone.utc).isoformat()
        task_info["error"] = str(exc)


# ============================================================================
# Endpoints
# ============================================================================

@ingest_router.post("/trigger", response_model=IngestionStatus)
async def trigger_ingestion(
    request: IngestionRequest,
    background_tasks: BackgroundTasks,
) -> IngestionStatus:
    """
    Trigger qTest ingestion pipeline.
    
    Runs asynchronously in background. Returns task ID for status polling.
    
    Args:
        request: Ingestion request parameters
        background_tasks: FastAPI background tasks
        
    Returns:
        IngestionStatus with task_id for tracking
    """
    # Validate config
    if not validate_config():
        raise HTTPException(
            status_code=500,
            detail="Missing required configuration (AZURE_COSMOS_STRING, QTEST_URL, QTEST_API_TOKEN)",
        )
    
    # Validate concurrency
    if not 1 <= request.concurrency <= 10:
        raise HTTPException(
            status_code=400,
            detail="concurrency must be between 1 and 10",
        )
    
    # Create task ID and track state
    task_id = str(uuid4())
    _ingestion_tasks[task_id] = {
        "status": "pending",
        "started_at": None,
        "completed_at": None,
        "result": None,
        "error": None,
    }
    
    # Create config
    config = IngestionConfig.from_global_config(db_name=request.db_name)
    config.full_import_concurrency = request.concurrency
    
    # Determine force_full based on mode
    force_full = request.mode == IngestMode.FULL
    
    # Schedule background task
    background_tasks.add_task(
        _run_ingestion_async,
        task_id=task_id,
        config=config,
        project_ids=request.project_ids,
        force_full=force_full,
        dry_run=request.dry_run,
    )
    
    logger.info(
        f"Ingestion triggered: task_id={task_id}, mode={request.mode}, "
        f"projects={request.project_ids or 'all'}, dry_run={request.dry_run}"
    )
    
    return IngestionStatus(
        task_id=task_id,
        status="pending",
        progress={"queued": True},
    )


@ingest_router.get("/status/{task_id}", response_model=IngestionStatus)
async def get_ingestion_status(task_id: str) -> IngestionStatus:
    """
    Get status of an ingestion task.
    
    Args:
        task_id: Task ID from trigger response
        
    Returns:
        Current IngestionStatus
    """
    task_info = _ingestion_tasks.get(task_id)
    if not task_info:
        raise HTTPException(
            status_code=404,
            detail=f"Task {task_id} not found",
        )
    
    progress = {}
    if task_info.get("status") == "running":
        progress["running"] = True
    elif task_info.get("status") == "completed":
        progress.update(task_info.get("result", {}))
    
    return IngestionStatus(
        task_id=task_id,
        status=task_info.get("status", "unknown"),
        started_at=task_info.get("started_at"),
        completed_at=task_info.get("completed_at"),
        progress=progress,
        error=task_info.get("error"),
    )


@ingest_router.get("/summary/{task_id}", response_model=IngestionSummary)
async def get_ingestion_summary(task_id: str) -> IngestionSummary:
    """
    Get summary of completed ingestion task.
    
    Args:
        task_id: Task ID from trigger response
        
    Returns:
        IngestionSummary with results
    """
    task_info = _ingestion_tasks.get(task_id)
    if not task_info:
        raise HTTPException(
            status_code=404,
            detail=f"Task {task_id} not found",
        )
    
    if task_info.get("status") != "completed" and task_info.get("status") != "failed":
        raise HTTPException(
            status_code=400,
            detail=f"Task {task_id} is still {task_info.get('status')}",
        )
    
    result = task_info.get("result", {})
    
    return IngestionSummary(
        task_id=task_id,
        mode="unknown",
        full_import_count=result.get("full_import_count", 0),
        incremental_count=result.get("incremental_count", 0),
        total_projects=result.get("total_projects", 0),
        total_testcases=result.get("total_testcases", 0),
        total_modules=result.get("total_modules", 0),
        duration_seconds=result.get("duration_seconds", 0),
        success=result.get("success", False),
        errors=result.get("errors", []),
    )


@ingest_router.get("/health")
async def health_check() -> Dict[str, Any]:
    """
    Health check for ingestion service.
    
    Validates configuration and connectivity.
    """
    try:
        if not validate_config():
            return {
                "status": "unhealthy",
                "reason": "Missing required configuration",
            }
        
        return {
            "status": "healthy",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "active_tasks": len(
                [t for t in _ingestion_tasks.values() if t.get("status") == "running"]
            ),
        }
    except Exception as exc:
        logger.exception("Health check failed")
        return {
            "status": "unhealthy",
            "reason": str(exc),
        }


@ingest_router.get("/tasks")
async def list_tasks(
    status: Optional[str] = Query(None, description="Filter by status"),
    limit: int = Query(10, ge=1, le=100, description="Max results"),
) -> List[IngestionStatus]:
    """
    List ingestion tasks.
    
    Args:
        status: Filter by status (pending/running/completed/failed)
        limit: Maximum results to return
        
    Returns:
        List of IngestionStatus
    """
    results = []
    for task_id, task_info in sorted(
        _ingestion_tasks.items(),
        key=lambda x: x[1].get("started_at", ""),
        reverse=True,
    )[:limit]:
        if status and task_info.get("status") != status:
            continue
        
        results.append(
            IngestionStatus(
                task_id=task_id,
                status=task_info.get("status", "unknown"),
                started_at=task_info.get("started_at"),
                completed_at=task_info.get("completed_at"),
                progress=task_info.get("result", {}),
                error=task_info.get("error"),
            )
        )
    
    return results

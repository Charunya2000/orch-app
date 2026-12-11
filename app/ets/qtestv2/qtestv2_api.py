"""
FastAPI router for qTest v2 — MongoDB-backed endpoints.

Mirrors the v1 qTest API surface but queries pre-loaded MongoDB documents
instead of calling the qTest API directly, enabling richer aggregations,
full-text search, and faster responses.

Endpoints
---------
GET  /projects                       — all distinct projects
GET  /project-details/{project_id}   — modules + test-case counts per module
GET  /module-details/{module_id}     — test cases under a module
POST /testcase-details               — full detail for one or more test cases
GET  /search                         — regex search across name/description/steps
GET  /project-stats/{project_id}     — aggregated stats (counts by module)
GET  /health                         — MongoDB connectivity check
"""

import asyncio
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Union

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ._utils import (
    get_all_projects,
    get_project_summary,
    get_module_test_cases,
    get_test_case_details,
    search_test_cases,
    list_test_cases,
    find_by_identifier,
    search_by_name,
    get_project_stats,
    health_check,
)
from ._db import _get_client, DB_NAME, COLLECTION_NAME

logger = logging.getLogger(__name__)

qtestv2_router = APIRouter()

# ---------------------------------------------------------------------------
# Shared semaphore — limits concurrent MongoDB operations
# ---------------------------------------------------------------------------
_SEM = asyncio.Semaphore(10)


async def _run(func, *args, **kwargs):
    """Run a synchronous utility inside the thread pool with a semaphore."""
    async with _SEM:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: func(*args, **kwargs))


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class ProjectInfo(BaseModel):
    id: str
    name: str


class ModuleSummary(BaseModel):
    id: str
    name: str
    type: str = "module"
    test_case_count: int


class TestCaseItem(BaseModel):
    id: str
    name: str
    pid: str = ""
    order: Optional[int] = None
    type: str = "test_case"


class TestStep(BaseModel):
    id: Optional[int] = None
    description: str = ""
    expected: str = ""
    order: Optional[int] = None


class TestCaseDetail(BaseModel):
    id: str
    name: str
    pid: str = ""
    description: str = ""
    precondition: str = ""
    moduleName: str = ""
    moduleId: Optional[int] = None
    projectName: str = ""
    projectId: Optional[int] = None
    created_date: str = ""
    last_modified_date: str = ""
    test_steps: List[TestStep] = Field(default_factory=list)


class SearchResult(BaseModel):
    id: str
    name: str
    pid: str = ""
    moduleName: str = ""
    projectName: str = ""
    description: str = ""


class ModuleStats(BaseModel):
    id: str
    name: str
    test_case_count: int


# ---------------------------------------------------------------------------
# Response envelopes
# ---------------------------------------------------------------------------

class ProjectsResponse(BaseModel):
    success: bool
    total_projects: int
    projects: List[ProjectInfo]


class ProjectDetailsResponse(BaseModel):
    success: bool
    project_id: str
    total_modules: int
    total_test_cases: int
    modules: List[ModuleSummary]


class ModuleDetailsResponse(BaseModel):
    success: bool
    module_id: str
    test_cases_count: int
    test_cases: List[TestCaseItem]


class TestCaseDetailsResponse(BaseModel):
    success: bool
    total_found: int
    test_cases: List[TestCaseDetail]


class SearchResponse(BaseModel):
    success: bool
    query: str
    total_found: int
    results: List[SearchResult]


class ProjectStatsResponse(BaseModel):
    success: bool
    project_id: str
    total_test_cases: int
    total_modules: int
    modules: List[ModuleStats]


class ListResponse(BaseModel):
    success: bool
    project_id: str
    skip: int
    limit: int
    count: int
    results: List[SearchResult]


class FindByIdResponse(BaseModel):
    success: bool
    identifier: str
    total_found: int
    test_cases: List[TestCaseDetail]


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class TestCaseRequest(BaseModel):
    test_case_ids: Union[str, List[str]] = Field(
        ..., description="qTest numeric ID(s) or pid(s) like 'TC-378'"
    )
    project_id: str = Field(..., description="qTest project ID")


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@qtestv2_router.get(
    "/projects",
    response_model=ProjectsResponse,
    summary="Get all qTest projects from MongoDB",
)
async def list_projects():
    try:
        projects = await _run(get_all_projects)
        return ProjectsResponse(
            success=True,
            total_projects=len(projects),
            projects=[ProjectInfo(**p) for p in projects],
        )
    except Exception as e:
        logger.error(f"list_projects error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@qtestv2_router.get(
    "/project-details/{project_id}",
    response_model=ProjectDetailsResponse,
    summary="Get modules and test-case counts for a project",
)
async def get_project_details(project_id: str):
    try:
        modules = await _run(get_project_summary, project_id)
        total_tcs = sum(m["test_case_count"] for m in modules)
        return ProjectDetailsResponse(
            success=bool(modules),
            project_id=project_id,
            total_modules=len(modules),
            total_test_cases=total_tcs,
            modules=[ModuleSummary(**m) for m in modules],
        )
    except Exception as e:
        logger.error(f"get_project_details error (project={project_id}): {e}")
        raise HTTPException(status_code=500, detail=str(e))


@qtestv2_router.get(
    "/module-details/{module_id}",
    response_model=ModuleDetailsResponse,
    summary="Get test cases under a specific module",
)
async def get_module_details(
    module_id: str,
    project_id: str = Query(..., description="qTest project ID"),
    limit: int = Query(300, ge=1, le=1000, description="Max test cases to return"),
):
    try:
        test_cases = await _run(get_module_test_cases, module_id, project_id, limit)
        return ModuleDetailsResponse(
            success=bool(test_cases),
            module_id=module_id,
            test_cases_count=len(test_cases),
            test_cases=[TestCaseItem(**tc) for tc in test_cases],
        )
    except Exception as e:
        logger.error(f"get_module_details error (module={module_id}): {e}")
        raise HTTPException(status_code=500, detail=str(e))


@qtestv2_router.post(
    "/testcase-details",
    response_model=TestCaseDetailsResponse,
    summary="Get full test case details including steps",
)
async def get_testcase_details(request: TestCaseRequest):
    try:
        ids = request.test_case_ids
        if isinstance(ids, str):
            ids = [ids]
        docs = await _run(get_test_case_details, ids, request.project_id)
        test_cases = []
        for doc in docs:
            steps = [TestStep(**s) for s in doc.get("test_steps", [])]
            test_cases.append(
                TestCaseDetail(
                    **{k: v for k, v in doc.items() if k != "test_steps"},
                    test_steps=steps,
                )
            )
        return TestCaseDetailsResponse(
            success=bool(test_cases),
            total_found=len(test_cases),
            test_cases=test_cases,
        )
    except Exception as e:
        logger.error(f"get_testcase_details error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@qtestv2_router.get(
    "/search",
    response_model=SearchResponse,
    summary="Search test cases by name, description, or step text",
)
async def search(
    q: str = Query("", description="Search term (case-insensitive)"),
    project_id: Optional[str] = Query(None, description="Filter by project ID"),
    module_id: Optional[str] = Query(None, description="Filter by module ID"),
    limit: int = Query(50, ge=1, le=200, description="Max results"),
):
    try:
        results = await _run(search_test_cases, q, project_id, module_id, limit)
        return SearchResponse(
            success=True,
            query=q,
            total_found=len(results),
            results=[SearchResult(**r) for r in results],
        )
    except Exception as e:
        logger.error(f"search error (q='{q}'): {e}")
        raise HTTPException(status_code=500, detail=str(e))


@qtestv2_router.get(
    "/project-stats/{project_id}",
    response_model=ProjectStatsResponse,
    summary="Aggregated test-case statistics per module for a project",
)
async def project_stats(project_id: str):
    try:
        stats = await _run(get_project_stats, project_id)
        if not stats:
            return ProjectStatsResponse(
                success=False,
                project_id=project_id,
                total_test_cases=0,
                total_modules=0,
                modules=[],
            )
        return ProjectStatsResponse(
            success=True,
            project_id=stats["projectId"],
            total_test_cases=stats["total_test_cases"],
            total_modules=stats["total_modules"],
            modules=[ModuleStats(**m) for m in stats["modules"]],
        )
    except Exception as e:
        logger.error(f"project_stats error (project={project_id}): {e}")
        raise HTTPException(status_code=500, detail=str(e))


@qtestv2_router.get(
    "/testcases/{project_id}",
    response_model=ListResponse,
    summary="List test cases for a project (paginated, no text filter)",
)
async def list_testcases(
    project_id: str,
    module_id: Optional[str] = Query(None, description="Filter by module ID"),
    skip: int = Query(0, ge=0, description="Number of records to skip"),
    limit: int = Query(20, ge=1, le=200, description="Max results to return"),
):
    try:
        results = await _run(list_test_cases, project_id, module_id, skip, limit)
        return ListResponse(
            success=True,
            project_id=project_id,
            skip=skip,
            limit=limit,
            count=len(results),
            results=[SearchResult(**r) for r in results],
        )
    except Exception as e:
        logger.error(f"list_testcases error (project={project_id}): {e}")
        raise HTTPException(status_code=500, detail=str(e))


@qtestv2_router.get(
    "/find/{identifier}",
    response_model=FindByIdResponse,
    summary="Find a test case by pid (TC-378) or numeric qtestId",
)
async def find_testcase(
    identifier: str,
    project_id: Optional[str] = Query(None, description="Narrow by project ID"),
):
    try:
        docs = await _run(find_by_identifier, identifier, project_id)
        test_cases = []
        for doc in docs:
            steps = [TestStep(**s) for s in doc.get("test_steps", [])]
            test_cases.append(
                TestCaseDetail(
                    **{k: v for k, v in doc.items() if k != "test_steps"},
                    test_steps=steps,
                )
            )
        return FindByIdResponse(
            success=bool(test_cases),
            identifier=identifier,
            total_found=len(test_cases),
            test_cases=test_cases,
        )
    except Exception as e:
        logger.error(f"find_testcase error (id={identifier}): {e}")
        raise HTTPException(status_code=500, detail=str(e))


@qtestv2_router.get(
    "/search-by-name",
    response_model=SearchResponse,
    summary="Search by test case name (CosmosDB-safe single-field regex)",
)
async def search_by_name_endpoint(
    q: str = Query(..., description="Search term — matched against name then description"),
    project_id: Optional[str] = Query(None, description="Filter by project ID"),
    module_id: Optional[str] = Query(None, description="Filter by module ID"),
    limit: int = Query(20, ge=1, le=200, description="Max results"),
):
    try:
        results = await _run(search_by_name, q, project_id, module_id, limit)
        return SearchResponse(
            success=True,
            query=q,
            total_found=len(results),
            results=[SearchResult(**r) for r in results],
        )
    except Exception as e:
        logger.error(f"search_by_name error (q='{q}'): {e}")
        raise HTTPException(status_code=500, detail=str(e))


@qtestv2_router.get(
    "/health",
    summary="MongoDB connectivity check",
)
async def health():
    try:
        ok = await _run(health_check)
        return {
            "success": True,
            "status": "healthy" if ok else "unhealthy",
            "backend": "mongodb",
            "timestamp": str(datetime.utcnow()),
        }
    except Exception as e:
        return {
            "success": False,
            "status": "unhealthy",
            "backend": "mongodb",
            "error": str(e),
            "timestamp": str(datetime.utcnow()),
        }


@qtestv2_router.get(
    "/debug/inspect",
    summary="[DEBUG] Inspect MongoDB — lists all databases, collections, and a sample doc",
)
async def debug_inspect():
    """
    Call this once to find the correct DB_NAME and COLLECTION_NAME.
    Remove or restrict this endpoint before deploying to production.
    """
    def _inspect():
        client = _get_client()

        # All databases
        all_dbs = client.list_database_names()

        # Collections per database
        db_map = {}
        for db_name in all_dbs:
            try:
                db_map[db_name] = client[db_name].list_collection_names()
            except Exception:
                db_map[db_name] = []

        col = client[DB_NAME][COLLECTION_NAME]

        # Count
        count = 0
        try:
            count = col.count_documents({})
        except Exception:
            pass

        # Sample docs — show all fields with real values
        samples = []
        try:
            for doc in col.find().limit(3):
                doc.pop("_id", None)
                samples.append({k: str(v)[:200] for k, v in doc.items()})
        except Exception as e:
            samples = [{"error": str(e)}]

        # Distinct type values so we know the exact filter to use
        distinct_types = []
        try:
            distinct_types = col.distinct("type")
        except Exception:
            pass

        # Distinct projectId values (first 10)
        distinct_projects = []
        try:
            distinct_projects = col.distinct("projectId")[:10]
        except Exception:
            pass

        return {
            "configured": {"db": DB_NAME, "collection": COLLECTION_NAME},
            "total_documents": count,
            "distinct_type_values": distinct_types,
            "distinct_project_ids": distinct_projects,
            "sample_documents": samples,
            "all_databases": all_dbs,
            "collections_by_db": db_map,
        }

    try:
        result = await _run(_inspect)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

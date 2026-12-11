"""
FastAPI router for qTest API endpoints
Provides access to qTest project modules and test cases
"""
import logging
import asyncio
import random
from datetime import datetime
from typing import List, Optional, Union
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

# Import qTest utility functions
from ._utils import (
    get_all_project_modules,
    get_module_children, 
    get_test_case_details_func,
    test_connection,
    get_all_qtest_project_ids
)

# Configure logging
logger = logging.getLogger(__name__)

# Create router
qtest_router = APIRouter()

# Global qTest concurrency limit (simultaneous outbound calls to qTest API)
_QTEST_MAX_CONCURRENT = 3
_qtest_sem = asyncio.Semaphore(_QTEST_MAX_CONCURRENT)


# To enable: set cache_key=f"project:{project_id}:..." in endpoint calls
_qtest_cache: dict = {}
_QTEST_CACHE_TTL_SECONDS = 300


def _cache_get(key: str):
    """Retrieve cached value if exists and not expired"""
    entry = _qtest_cache.get(key)
    if not entry:
        return None
    expires, value = entry
    if expires < datetime.utcnow().timestamp():
        _qtest_cache.pop(key, None)
        return None
    return value


def _cache_set(key: str, value):
    """Store value in cache with TTL"""
    _qtest_cache[key] = (datetime.utcnow().timestamp() + _QTEST_CACHE_TTL_SECONDS, value)


async def _call_qtest(func, cache_key: Optional[str] = None, *args, **kwargs):
    """
    Acquire semaphore, run sync qTest utility with retry/backoff.
    Optionally caches result if cache_key provided.
    
    Args:
        func: Synchronous qTest utility function to call
        cache_key: Optional cache key for result caching (None = caching disabled)
        *args, **kwargs: Arguments to pass to func
    
    Returns:
        Result from func or cached result
    """
    # Check cache first (only if cache_key provided)
    if cache_key:
        cached = _cache_get(cache_key)
        if cached is not None:
            logger.debug(f"Cache hit for {cache_key}")
            return cached

    # Acquire semaphore and execute with retry/backoff
    async with _qtest_sem:
        base_delay = 0.4
        attempts = 0
        while True:
            attempts += 1
            try:
                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(None, lambda: func(*args, **kwargs))
                # Cache on success (only if cache_key provided)
                if cache_key:
                    _cache_set(cache_key, result)
                    logger.debug(f"Cached result for {cache_key}")
                return result
            except Exception as e:
                # Retry limited times for transient issues
                if attempts >= 3:
                    logger.error(f"Failed after {attempts} attempts: {str(e)}")
                    raise
                # Exponential backoff with jitter
                delay = base_delay * (2 ** (attempts - 1)) + random.uniform(0, 0.2)
                logger.warning(f"Attempt {attempts} failed, retrying in {delay:.2f}s: {str(e)}")
                await asyncio.sleep(delay)


# Pydantic Models for Request/Response Schemas

class QTestItem(BaseModel):
    """Basic qTest item (module or test case)"""
    id: str = Field(..., description="Item ID")
    name: str = Field(..., description="Item name")
    type: str = Field(..., description="Item type: 'module' or 'test_case'")


class TestStep(BaseModel):
    """Test case step"""
    id: int = Field(..., description="Step ID")
    description: str = Field(..., description="Step description")
    expected: str = Field(..., description="Expected result")


class TestCaseDetail(BaseModel):
    """Detailed test case with steps"""
    id: int = Field(..., description="Test case ID")
    name: str = Field(..., description="Test case name")
    description: str = Field(..., description="Test case description")
    test_steps: List[TestStep] = Field(default_factory=list, description="List of test steps")


class ProjectDetailsResponse(BaseModel):
    """Response for project details endpoint"""
    success: bool = Field(..., description="Request success status")
    total_items: int = Field(..., description="Total number of items")
    modules_count: int = Field(..., description="Number of modules")
    test_cases_count: int = Field(..., description="Number of test cases")
    items: List[QTestItem] = Field(..., description="List of all project items")


class ModuleDetailsResponse(BaseModel):
    """Response for module details endpoint"""
    success: bool = Field(..., description="Request success status")
    module_id: str = Field(..., description="Module ID")
    children_count: int = Field(..., description="Number of child items")
    children: List[QTestItem] = Field(..., description="List of child items")


class TestCaseDetailsResponse(BaseModel):
    """Response for test case details endpoint"""
    success: bool = Field(..., description="Request success status")
    total_found: int = Field(..., description="Number of test cases found")
    test_cases: List[TestCaseDetail] = Field(..., description="List of test case details")


class ProjectInfo(BaseModel):
    """Basic project info"""
    id: str = Field(..., description="Project ID")
    name: str = Field(..., description="Project name")


class QTestProjectsResponse(BaseModel):
    """Response for qTest projects listing"""
    success: bool = Field(..., description="Request success status")
    total_projects: int = Field(..., description="Total number of projects")
    projects: List[ProjectInfo] = Field(default_factory=list, description="List of qTest projects")


# Request models for POST endpoints
class TestCaseRequest(BaseModel):
    """Request model for test case details"""
    test_case_ids: Union[str, List[str]] = Field(..., description="Test case ID(s)")
    project_id: str = Field(..., description="qTest project ID (required)")


# API Endpoints

@qtest_router.get(
    "/project-details/{project_id}",
    response_model=ProjectDetailsResponse,
    summary="Get all project modules and test cases",
    description="Retrieve modules and test cases from the qTest project with optional limit (default 100)"
)
async def get_project_details(
    project_id: str,
    limit: int = Query(100, description="Maximum number of combined items (modules + test cases) to return. Default 100.")
):
    """
    Get all project modules and test cases
    
    Args:
        project_id: qTest project ID (required)
        
    Returns:
        ProjectDetailsResponse: All project items with counts
    """
    try:
        if limit <= 0:
            raise HTTPException(status_code=400, detail="limit must be > 0")
        logger.info(f"Getting project details for project {project_id} with limit {limit}")
        
        # Get all project items with concurrency control (caching disabled)
        items = await _call_qtest(
            get_all_project_modules,
            cache_key=None,
            project_id=project_id
        )
        
        if not items:
            return ProjectDetailsResponse(
                success=False,
                total_items=0,
                modules_count=0,
                test_cases_count=0,
                items=[]
            )
        
        # Apply limit (minimalistic: slice after fetch to avoid schema changes)
        if len(items) > limit:
            logger.debug(f"Truncating items from {len(items)} to limit {limit}")
            items = items[:limit]

        # Count modules and test cases within returned slice
        modules_count = sum(1 for item in items if item["type"] == "module")
        test_cases_count = sum(1 for item in items if item["type"] == "test_case")
        
        # Convert to Pydantic models
        qtest_items = [QTestItem(**item) for item in items]
        
        return ProjectDetailsResponse(
            success=True,
            total_items=len(items),
            modules_count=modules_count,
            test_cases_count=test_cases_count,
            items=qtest_items
        )
        
    except Exception as e:
        logger.error(f"Error getting project details: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get project details: {str(e)}")


@qtest_router.get(
    "/module-details/{module_id}",
    response_model=ModuleDetailsResponse,
    summary="Get module children (1 level)",
    description="Retrieve direct children (modules and test cases) under a specific module with optional limit"
)
async def get_module_details(
    module_id: str,
    project_id: str = Query(..., description="qTest project ID (required)"),
    limit: int = Query(300, description="Maximum number of child items to return (modules + test cases). Default 300.")
):
    """
    Get all direct children under a specific module
    
    Args:
        module_id: Module ID to get children for
        project_id: qTest project ID (required)
        
    Returns:
        ModuleDetailsResponse: Module children with count
    """
    if limit <= 0:
        raise HTTPException(status_code=400, detail="limit must be > 0")
    try:
        logger.info(f"Getting module details for module {module_id} in project {project_id} with limit {limit}")

        children = await _call_qtest(
            get_module_children,
            cache_key=None,
            module_id=module_id,
            project_id=project_id,
            limit=limit
        )

        if not children:
            return ModuleDetailsResponse(
                success=False,
                module_id=module_id,
                children_count=0,
                children=[]
            )

        qtest_children = [QTestItem(**child) for child in children]

        return ModuleDetailsResponse(
            success=True,
            module_id=module_id,
            children_count=len(qtest_children),
            children=qtest_children
        )
    except Exception as e:
        logger.error(f"Error getting module details: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get module details: {str(e)}")


@qtest_router.post(
    "/testcase-details",
    response_model=TestCaseDetailsResponse,
    summary="Get test case details with steps",
    description="Retrieve detailed information for one or more test cases including test steps"
)
async def get_testcase_details(
    request: TestCaseRequest
):
    """
    Get detailed test case information including test steps
    
    Args:
        request: TestCaseRequest object containing test_case_ids and project_id
        
    Returns:
        TestCaseDetailsResponse: Test case details with steps
    """
    try:
        # Extract from request
        test_case_ids = request.test_case_ids
        project_id = request.project_id
        
        # Validate project_id is provided
        if not project_id:
            raise HTTPException(status_code=422, detail="project_id is required in request body")
        
        # Handle single string input
        if isinstance(test_case_ids, str):
            test_case_ids = [test_case_ids]
            
        logger.info(f"Getting test case details for {len(test_case_ids)} test cases in project {project_id}")
        
        # Get test case details with concurrency control (no cache key due to variable IDs)
        test_cases = await _call_qtest(
            get_test_case_details_func,
            cache_key=None,
            test_case_ids=test_case_ids,
            project_id=project_id
        )
        
        if not test_cases:
            return TestCaseDetailsResponse(
                success=False,
                total_found=0,
                test_cases=[]
            )
        
        # Convert to Pydantic models
        test_case_details = []
        for tc in test_cases:
            # Convert test steps
            steps = [TestStep(**step) for step in tc.get("test_steps", [])]
            
            test_case_details.append(TestCaseDetail(
                id=tc["id"],
                name=tc["name"],
                description=tc["description"],
                test_steps=steps
            ))
        
        return TestCaseDetailsResponse(
            success=True,
            total_found=len(test_cases),
            test_cases=test_case_details
        )
        
    except Exception as e:
        logger.error(f"Error getting test case details: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get test case details: {str(e)}")


@qtest_router.get(
    "/health",
    summary="Health check",
    description="Check qTest API connection health"
)
async def health_check():
    """
    Health check endpoint to test qTest connection
    
    Returns:
        dict: Health status and connection info
    """
    try:
        logger.info("Performing qTest health check")
        is_connected = test_connection()
        return {
            "success": True,
            "status": "healthy" if is_connected else "unhealthy",
            "connection": "connected" if is_connected else "disconnected",
            "timestamp": str(datetime.now())
        }
    except Exception as e:
        logger.error(f"Health check failed: {str(e)}")
        return {
            "success": False,
            "status": "unhealthy",
            "connection": "error",
            "error": str(e),
            "timestamp": str(datetime.now())
        }


@qtest_router.get(
    "/qtest-details",
    response_model=QTestProjectsResponse,
    summary="Get all qTest projects",
    description="Return all available qTest project IDs with their names"
)
async def get_qtest_projects():
    """Retrieve all qTest projects as id/name pairs using utility function."""
    try:
        logger.info("Fetching all qTest projects")
        
        # Get projects with concurrency control (caching disabled)
        id_name_map = await _call_qtest(
            get_all_qtest_project_ids,
            cache_key=None
        )

        if not id_name_map:
            return QTestProjectsResponse(success=False, total_projects=0, projects=[])

        projects = [ProjectInfo(id=pid, name=name) for pid, name in id_name_map.items()]
        return QTestProjectsResponse(success=True, total_projects=len(projects), projects=projects)
    except Exception as e:
        logger.error(f"Error fetching qTest projects: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch qTest projects: {e}")

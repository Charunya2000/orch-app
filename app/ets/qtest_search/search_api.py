"""
FastAPI router for qTest testcase search.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.ets.qtest_ingest.utils import validate_config

from .search import QTestSearchEngine

logger = logging.getLogger(__name__)

search_router = APIRouter(prefix="/search", tags=["qtest-search"])

_search_engine: Optional[QTestSearchEngine] = None


def _engine() -> QTestSearchEngine:
    global _search_engine
    if _search_engine is None:
        _search_engine = QTestSearchEngine()
    return _search_engine


class SearchFiltersModel(BaseModel):
    project_id: Optional[int] = Field(default=None)
    project_ids: Optional[List[int]] = Field(default=None)  # UI sends project_ids list
    module_id: Optional[int] = Field(default=None)
    module_path: Optional[str] = Field(default=None)
    qtest_id: Optional[int] = Field(default=None)
    status: Optional[List[str]] = Field(default=None)
    tc_type: Optional[List[str]] = Field(default=None)
    priority: Optional[List[str]] = Field(default=None)
    automation: Optional[List[str]] = Field(default=None)
    market: Optional[List[str]] = Field(default=None)
    shared: Optional[List[str]] = Field(default=None)
    name: Optional[str] = Field(default=None)
    has_steps: Optional[bool] = Field(default=None)
    has_description: Optional[bool] = Field(default=None)
    has_automation_content: Optional[bool] = Field(default=None)


class SearchRequest(BaseModel):
    query: str = Field(default="", description="Free-text or structured testcase search query")
    filters: SearchFiltersModel = Field(default_factory=SearchFiltersModel)
    mode: str = Field(default="similar", description="Ranking mode: exact, contains, similar")
    limit: int = Field(default=25, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class SearchResponse(BaseModel):
    query: str
    limit: int
    offset: int
    total: int
    results: List[Dict[str, Any]]
    filters: Dict[str, Any]


class ProjectListResponse(BaseModel):
    projects: List[Dict[str, Any]]


class ModuleListResponse(BaseModel):
    project_id: int
    parent_id: Optional[int]
    modules: List[Dict[str, Any]]


class FacetsResponse(BaseModel):
    project_id: int
    status: List[str]
    priority: List[str]
    tc_type: List[str]


@search_router.get("/health")
async def health() -> Dict[str, Any]:
    if not validate_config():
        raise HTTPException(status_code=500, detail="Missing required qTest/Mongo configuration")
    return {"status": "healthy", "timestamp": datetime.now(timezone.utc).isoformat()}


@search_router.post("", response_model=SearchResponse)
async def search(request: SearchRequest) -> SearchResponse:
    if not validate_config():
        raise HTTPException(status_code=500, detail="Missing required configuration (AZURE_COSMOS_STRING, QTEST_URL, QTEST_API_TOKEN)")

    engine = _engine()
    try:
        # UI sends project_ids:[484]; fall back to project_id scalar if present
        effective_project_id = request.filters.project_id or (
            request.filters.project_ids[0] if request.filters.project_ids else None
        )
        page = engine.search(
            request.query,
            project_id=effective_project_id,
            module_id=request.filters.module_id,
            module_path=request.filters.module_path,
            qtest_id=request.filters.qtest_id,
            filters=request.filters.model_dump(exclude_none=True),
            mode=request.mode,
            limit=request.limit,
            offset=request.offset,
        )
        return SearchResponse(**page.to_dict())
    except Exception as exc:
        logger.exception("qTest search failed: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@search_router.get("/projects", response_model=ProjectListResponse)
async def list_projects(
    q: Optional[str] = Query(default=None, description="Optional project name filter"),
    limit: int = Query(default=200, ge=1, le=500),
) -> ProjectListResponse:
    if not validate_config():
        raise HTTPException(status_code=500, detail="Missing required configuration")
    engine = _engine()
    try:
        return ProjectListResponse(projects=engine.list_projects(limit=limit, query=q))
    except Exception as exc:
        logger.exception("Project listing failed: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@search_router.get("/projects/{project_id}/modules", response_model=ModuleListResponse)
async def list_modules(project_id: int, parent_id: Optional[int] = Query(default=None)) -> ModuleListResponse:
    if not validate_config():
        raise HTTPException(status_code=500, detail="Missing required configuration")
    engine = _engine()
    try:
        modules = engine.list_modules(project_id=project_id, parent_id=parent_id)
        return ModuleListResponse(project_id=project_id, parent_id=parent_id, modules=modules)
    except Exception as exc:
        logger.exception("Module listing failed: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@search_router.get("/projects/{project_id}/facets", response_model=FacetsResponse)
async def list_facets(project_id: int) -> FacetsResponse:
    if not validate_config():
        raise HTTPException(status_code=500, detail="Missing required configuration")
    engine = _engine()
    try:
        facets = engine.list_facets(project_id=project_id)
        return FacetsResponse(project_id=project_id, **facets)
    except Exception as exc:
        logger.exception("Facets listing failed: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@search_router.get("/testcases/{project_id}/{qtest_id}")
async def get_testcase(project_id: int, qtest_id: int) -> Dict[str, Any]:
    if not validate_config():
        raise HTTPException(status_code=500, detail="Missing required configuration")
    engine = _engine()
    try:
        doc = engine.get_testcase(project_id=project_id, qtest_id=qtest_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Testcase not found")
        return doc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Testcase fetch failed: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

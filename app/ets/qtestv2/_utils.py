"""
MongoDB query utilities for qTest v2.

All public functions return plain dicts/lists — no pymongo types leak out.
The router layer converts them to Pydantic models.
"""

import logging
from typing import Any, Dict, List, Optional, Union

from ._db import get_testcases_collection, ping

logger = logging.getLogger(__name__)

_FULL_PROJECTION = {
    "qtestId": 1, "name": 1, "pid": 1, "order": 1,
    "moduleId": 1, "moduleName": 1,
    "projectId": 1, "projectName": 1,
    "description": 1, "precondition": 1,
    "testSteps": 1, "created_date": 1, "last_modified_date": 1,
}

# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

def health_check() -> bool:
    return ping()


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------

def get_all_projects() -> List[Dict[str, Any]]:
    """
    Return all distinct projects as {id, name} pairs.
    Uses an aggregation to deduplicate by projectId.
    """
    try:
        col = get_testcases_collection()
        pipeline = [
            {"$match": {"type": "qtest-testcase"}},
            {
                "$group": {
                    "_id": "$projectId",
                    "name": {"$first": "$projectName"},
                }
            },
            {"$sort": {"name": 1}},
        ]
        results = list(col.aggregate(pipeline))
        return [
            {"id": str(doc["_id"]), "name": doc.get("name", "")}
            for doc in results
            if doc.get("_id") is not None
        ]
    except Exception as e:
        logger.error(f"get_all_projects error: {e}")
        return []


# ---------------------------------------------------------------------------
# Project details — modules + test-case counts
# ---------------------------------------------------------------------------

def get_project_summary(project_id: Union[str, int]) -> List[Dict[str, Any]]:
    """
    Return all modules inside a project, each with its test-case count.

    Shape:
      [{ id: str(moduleId), name: moduleName, type: "module",
         test_case_count: int }, ...]
    """
    try:
        col = get_testcases_collection()
        pid = _coerce_project_id(project_id)
        pipeline = [
            {"$match": {"projectId": pid, "type": "qtest-testcase"}},
            {
                "$group": {
                    "_id": "$moduleId",
                    "name": {"$first": "$moduleName"},
                    "test_case_count": {"$sum": 1},
                }
            },
            {"$sort": {"name": 1}},
        ]
        results = list(col.aggregate(pipeline))
        return [
            {
                "id": str(doc["_id"]),
                "name": doc.get("name", ""),
                "type": "module",
                "test_case_count": doc.get("test_case_count", 0),
            }
            for doc in results
        ]
    except Exception as e:
        logger.error(f"get_project_summary error for project {project_id}: {e}")
        return []


# ---------------------------------------------------------------------------
# Module details — test cases under a module
# ---------------------------------------------------------------------------

def get_module_test_cases(
    module_id: Union[str, int],
    project_id: Union[str, int],
    limit: int = 300,
) -> List[Dict[str, Any]]:
    """
    Return up to `limit` test cases belonging to a module.

    Shape:
      [{ id: str(qtestId), name, pid, order, type: "test_case" }, ...]
    """
    try:
        col = get_testcases_collection()
        mid = _coerce_int(module_id)
        pid = _coerce_project_id(project_id)

        query: Dict[str, Any] = {"moduleId": mid, "type": "qtest-testcase"}
        if pid is not None:
            query["projectId"] = pid

        cursor = col.find(query, _FULL_PROJECTION).limit(limit)
        return [_format_test_case(doc) for doc in cursor]
    except Exception as e:
        logger.error(f"get_module_test_cases error (module={module_id}): {e}")
        return []


# ---------------------------------------------------------------------------
# Test case details by ID(s)
# ---------------------------------------------------------------------------

def get_test_case_details(
    test_case_ids: Union[str, List[str]],
    project_id: Union[str, int],
) -> List[Dict[str, Any]]:
    """
    Fetch full details (including testSteps) for one or more test cases.

    Accepts the qTest numeric ID (as string or int) or the pid (e.g. "TC-378").

    Shape per result:
      { id, name, description, precondition, moduleName, projectName,
        pid, created_date, last_modified_date,
        test_steps: [{id, description, expected, order}] }
    """
    try:
        col = get_testcases_collection()
        if isinstance(test_case_ids, str):
            test_case_ids = [test_case_ids]

        pid = _coerce_project_id(project_id)
        numeric_ids, string_pids = _split_ids(test_case_ids)

        query_parts = []
        if numeric_ids:
            q: Dict[str, Any] = {"qtestId": {"$in": numeric_ids}}
            if pid is not None:
                q["projectId"] = pid
            query_parts.append(q)
        if string_pids:
            q = {"pid": {"$in": string_pids}}
            if pid is not None:
                q["projectId"] = pid
            query_parts.append(q)

        if not query_parts:
            return []

        final_query = {"$or": query_parts} if len(query_parts) > 1 else query_parts[0]
        docs = list(col.find(final_query))
        return [_format_test_case(doc) for doc in docs]
    except Exception as e:
        logger.error(f"get_test_case_details error: {e}")
        return []


# ---------------------------------------------------------------------------
# List test cases (paginated, no text filter)
# ---------------------------------------------------------------------------

def list_test_cases(
    project_id: Union[str, int],
    module_id: Optional[Union[str, int]] = None,
    skip: int = 0,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """
    Return up to `limit` test cases for a project, optionally filtered by module.
    No sort/skip — CosmosDB only allows sorting on indexed fields.
    """
    try:
        col = get_testcases_collection()
        pid = _coerce_project_id(project_id)
        query: Dict[str, Any] = {"projectId": pid}
        if module_id is not None:
            query["moduleId"] = _coerce_int(module_id)

        cursor = col.find(query, _FULL_PROJECTION).limit(limit)
        return [_format_test_case(doc) for doc in cursor]
    except Exception as e:
        logger.error(f"list_test_cases error (project={project_id}): {e}")
        return []


# ---------------------------------------------------------------------------
# Find by exact pid or qtestId
# ---------------------------------------------------------------------------

def find_by_identifier(
    identifier: str,
    project_id: Optional[Union[str, int]] = None,
) -> List[Dict[str, Any]]:
    """
    Look up a test case by pid (e.g. 'TC-378') or numeric qtestId.
    Returns full detail including test steps.
    """
    try:
        col = get_testcases_collection()
        pid_filter: Dict[str, Any] = {}
        if project_id is not None:
            pid_filter["projectId"] = _coerce_project_id(project_id)

        # Try numeric qtestId first, then string pid
        try:
            numeric_id = int(identifier)
            query = {"qtestId": numeric_id, **pid_filter}
        except (ValueError, TypeError):
            query = {"pid": identifier, **pid_filter}

        docs = list(col.find(query))
        return [_format_test_case(doc) for doc in docs]
    except Exception as e:
        logger.error(f"find_by_identifier error (id={identifier}): {e}")
        return []


# ---------------------------------------------------------------------------
# Name search (single-field regex — CosmosDB-safe, no $or)
# ---------------------------------------------------------------------------

def search_by_name(
    query: str,
    project_id: Optional[Union[str, int]] = None,
    module_id: Optional[Union[str, int]] = None,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """
    Case-insensitive search on the `name` field only.
    Single-field regex is reliably supported by CosmosDB's Mongo API.
    Falls back to Python-side filtering on description + moduleName.
    """
    try:
        col = get_testcases_collection()
        term = query.strip()

        base: Dict[str, Any] = {}
        if project_id is not None:
            base["projectId"] = _coerce_project_id(project_id)
        if module_id is not None:
            base["moduleId"] = _coerce_int(module_id)

        if not term:
            return [_format_test_case(doc) for doc in col.find(base, _FULL_PROJECTION).limit(limit)]

        # 1. Name regex
        name_hits = list(col.find({**base, "name": {"$regex": term, "$options": "i"}}, _FULL_PROJECTION).limit(limit))
        if len(name_hits) >= limit:
            return [_format_test_case(doc) for doc in name_hits]

        seen = {doc.get("qtestId") for doc in name_hits}
        results = list(name_hits)

        # 2. pid exact/regex (e.g. "TC-378")
        if len(results) < limit:
            remaining = limit - len(results)
            pid_hits = [
                doc for doc in col.find({**base, "pid": {"$regex": term, "$options": "i"}}, _FULL_PROJECTION).limit(remaining * 2)
                if doc.get("qtestId") not in seen
            ][:remaining]
            seen.update(doc.get("qtestId") for doc in pid_hits)
            results.extend(pid_hits)

        # 3. Description regex
        if len(results) < limit:
            remaining = limit - len(results)
            desc_hits = [
                doc for doc in col.find({**base, "description": {"$regex": term, "$options": "i"}}, _FULL_PROJECTION).limit(remaining * 3)
                if doc.get("qtestId") not in seen
            ][:remaining]
            seen.update(doc.get("qtestId") for doc in desc_hits)
            results.extend(desc_hits)

        # 4. Precondition regex
        if len(results) < limit:
            remaining = limit - len(results)
            pre_hits = [
                doc for doc in col.find({**base, "precondition": {"$regex": term, "$options": "i"}}, _FULL_PROJECTION).limit(remaining * 2)
                if doc.get("qtestId") not in seen
            ][:remaining]
            results.extend(pre_hits)

        return [_format_test_case(doc) for doc in results]

    except Exception as e:
        logger.error(f"search_by_name error (query='{query}'): {e}")
        return []


# ---------------------------------------------------------------------------
# Legacy alias kept so existing router import doesn't break
# ---------------------------------------------------------------------------

def search_test_cases(
    query: str,
    project_id: Optional[Union[str, int]] = None,
    module_id: Optional[Union[str, int]] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    return search_by_name(query, project_id, module_id, limit)


# ---------------------------------------------------------------------------
# Cross-project search (CosmosDB-safe: separate queries, no $or, no sort)
# ---------------------------------------------------------------------------

def search_in_project(
    query: str,
    project_id: Union[str, int],
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """
    Name-first search within a single project.
    Runs name regex, supplements with description regex if quota not met.
    """
    return search_by_name(query, project_id=project_id, limit=limit)


def search_across_projects(
    query: str,
    project_ids: Optional[List[Union[str, int]]] = None,
    limit: int = 30,
) -> List[Dict[str, Any]]:
    """
    Search across multiple projects (or all projects when project_ids is empty/None).
    Runs name regex first, supplements with description regex.
    CosmosDB-safe: no $or, no sort, separate queries merged in Python.
    """
    try:
        col = get_testcases_collection()
        term = query.strip()
        # Build base filter for project scope
        base: Dict[str, Any] = {}
        if project_ids:
            int_ids = [_coerce_project_id(p) for p in project_ids if _coerce_project_id(p) is not None]
            if int_ids:
                base["projectId"] = {"$in": int_ids}

        if not term:
            return [_format_test_case(doc) for doc in col.find(base, _FULL_PROJECTION).limit(limit)]

        raw_results: List[Dict[str, Any]] = []
        seen: set = set()

        def _extend(query: Dict[str, Any], budget: int) -> None:
            hits = [
                doc for doc in col.find({**base, **query}, _FULL_PROJECTION).limit(budget * 2)
                if doc.get("qtestId") not in seen
            ][:budget]
            seen.update(doc.get("qtestId") for doc in hits)
            raw_results.extend(hits)

        _extend({"name": {"$regex": term, "$options": "i"}}, limit)
        if len(raw_results) < limit:
            _extend({"pid": {"$regex": term, "$options": "i"}}, limit - len(raw_results))
        if len(raw_results) < limit:
            _extend({"description": {"$regex": term, "$options": "i"}}, limit - len(raw_results))
        if len(raw_results) < limit:
            _extend({"precondition": {"$regex": term, "$options": "i"}}, limit - len(raw_results))
        if len(raw_results) < limit:
            _extend({"moduleName": {"$regex": term, "$options": "i"}}, limit - len(raw_results))

        return [_format_test_case(doc) for doc in raw_results]
    except Exception as e:
        logger.error(f"search_across_projects error: {e}")
        return []


def search_by_module_name(
    module_name: str,
    project_id: Optional[Union[str, int]] = None,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """
    Find test cases whose moduleName matches the given string (case-insensitive regex).
    Optionally scoped to a project.
    """
    try:
        col = get_testcases_collection()
        query: Dict[str, Any] = {"moduleName": {"$regex": module_name.strip(), "$options": "i"}}
        if project_id is not None:
            pid = _coerce_project_id(project_id)
            if pid:
                query["projectId"] = pid
        return [_format_test_case(doc) for doc in col.find(query, _FULL_PROJECTION).limit(limit)]
    except Exception as e:
        logger.error(f"search_by_module_name error: {e}")
        return []


def get_all_module_names(project_id: Union[str, int]) -> List[str]:
    """Return distinct module names for a project (for navigation/autocomplete)."""
    try:
        col = get_testcases_collection()
        pid = _coerce_project_id(project_id)
        return col.distinct("moduleName", {"projectId": pid})
    except Exception as e:
        logger.error(f"get_all_module_names error: {e}")
        return []


# ---------------------------------------------------------------------------
# Project statistics (aggregation)
# ---------------------------------------------------------------------------

def get_project_stats(project_id: Union[str, int]) -> Dict[str, Any]:
    """
    Return aggregate statistics for a project:
      total_test_cases, total_modules, modules: [{id, name, count}]
    """
    try:
        col = get_testcases_collection()
        pid = _coerce_project_id(project_id)
        pipeline = [
            {"$match": {"projectId": pid, "type": "qtest-testcase"}},
            {
                "$group": {
                    "_id": "$moduleId",
                    "moduleName": {"$first": "$moduleName"},
                    "count": {"$sum": 1},
                }
            },
            {"$sort": {"moduleName": 1}},
        ]
        module_groups = list(col.aggregate(pipeline))
        total_tcs = sum(g["count"] for g in module_groups)
        return {
            "projectId": str(project_id),
            "total_test_cases": total_tcs,
            "total_modules": len(module_groups),
            "modules": [
                {
                    "id": str(g["_id"]),
                    "name": g.get("moduleName", ""),
                    "test_case_count": g["count"],
                }
                for g in module_groups
            ],
        }
    except Exception as e:
        logger.error(f"get_project_stats error for project {project_id}: {e}")
        return {}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _coerce_project_id(project_id: Union[str, int, None]) -> Optional[int]:
    """Project IDs are stored as ints in MongoDB."""
    if project_id is None:
        return None
    try:
        return int(project_id)
    except (ValueError, TypeError):
        return None


def _coerce_int(value: Union[str, int, None]) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _split_ids(ids: List[str]):
    """Separate numeric qTest IDs from string pids like 'TC-378'."""
    numeric, string = [], []
    for item in ids:
        try:
            numeric.append(int(item))
        except (ValueError, TypeError):
            string.append(item)
    return numeric, string


def _format_test_case(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Normalise a raw MongoDB document into a clean test-case dict."""
    steps = []
    for step in doc.get("testSteps", []):
        steps.append(
            {
                "id": step.get("id"),
                "description": step.get("description", ""),
                "expected": step.get("expected", ""),
                "order": step.get("order"),
            }
        )
    return {
        "id": str(doc.get("qtestId", doc.get("_id"))),
        "name": doc.get("name", ""),
        "pid": doc.get("pid", ""),
        "description": doc.get("description", ""),
        "precondition": doc.get("precondition", ""),
        "moduleName": doc.get("moduleName", ""),
        "moduleId": doc.get("moduleId"),
        "projectName": doc.get("projectName", ""),
        "projectId": doc.get("projectId"),
        "created_date": doc.get("created_date", ""),
        "last_modified_date": doc.get("last_modified_date", ""),
        "test_steps": steps,
    }

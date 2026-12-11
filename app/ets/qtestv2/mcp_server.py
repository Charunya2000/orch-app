#!/usr/bin/env python3
"""
MCP Server for qTest v2 — MongoDB-backed test case search.

Exposes a rich set of tools so an LLM can intelligently navigate
the qTest database across projects, modules, and test cases.

Tools
-----
list_projects               — all available projects
get_project_hierarchy       — modules + test-case counts for a project
get_module_names            — distinct module names for a project
browse_module               — test cases inside a specific module
search_in_project           — name/description search scoped to one project
search_across_projects      — broad search across multiple or all projects
search_by_module_name       — find test cases whose module matches a term
find_by_id                  — look up by pid (TC-378) or numeric qtestId
get_testcase_detail         — full test case detail including all steps
get_project_stats           — aggregated module-level statistics

Transport: stdio (spawned as a subprocess by mcp_client.py)
"""

import json
import logging
import os
import sys

from mcp.server.fastmcp import FastMCP

# ── path setup so the server can import app.* when run as subprocess ──────
_workspace = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
if _workspace not in sys.path:
    sys.path.insert(0, _workspace)

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)

# Trigger env + config load before importing utils
from app._getConfig import setProcessEnvironment
setProcessEnvironment()

from app.ets.qtestv2._utils import (
    get_all_projects,
    get_project_summary,
    get_all_module_names,
    get_module_test_cases,
    search_in_project,
    search_across_projects,
    search_by_module_name,
    find_by_identifier,
    get_test_case_details,
    get_project_stats,
    list_test_cases,
)

mcp = FastMCP("QTestTools")


# ── helpers ───────────────────────────────────────────────────────────────

def _ok(data) -> str:
    return json.dumps(data, indent=2, default=str)

def _err(msg: str) -> str:
    return json.dumps({"error": msg})


# ── tools ─────────────────────────────────────────────────────────────────

@mcp.tool()
def list_projects() -> str:
    """
    Return all available qTest projects with their IDs and names.
    Use this first to discover what projects a tester has access to.
    Returns: JSON list of {id, name} objects.
    """
    try:
        return _ok(get_all_projects())
    except Exception as e:
        return _err(str(e))


@mcp.tool()
def get_project_hierarchy(project_id: str) -> str:
    """
    Return the module hierarchy for a project: each module with its name
    and how many test cases it contains.
    Use to explore the structure before drilling into a specific module.
    Args:
        project_id: numeric qTest project ID (e.g. '484')
    Returns: JSON list of {id, name, test_case_count} objects.
    """
    try:
        modules = get_project_summary(project_id)
        total = sum(m["test_case_count"] for m in modules)
        return _ok({
            "project_id": project_id,
            "total_modules": len(modules),
            "total_test_cases": total,
            "modules": modules,
        })
    except Exception as e:
        return _err(str(e))


@mcp.tool()
def get_module_names(project_id: str) -> str:
    """
    Return the list of distinct module names for a project.
    Useful for autocomplete or to confirm the exact module name before searching.
    Args:
        project_id: numeric qTest project ID
    Returns: JSON list of module name strings.
    """
    try:
        names = get_all_module_names(project_id)
        return _ok({"project_id": project_id, "module_names": sorted(names)})
    except Exception as e:
        return _err(str(e))


@mcp.tool()
def browse_module(module_id: str, project_id: str, limit: int = 20) -> str:
    """
    List test cases inside a specific module.
    Use after get_project_hierarchy to drill into a module.
    Args:
        module_id: numeric module ID (from get_project_hierarchy)
        project_id: numeric qTest project ID
        limit: max results (default 20, max 200)
    Returns: JSON list of full test case objects (id, name, pid, description,
             precondition, moduleName, projectName, test_steps, dates).
    """
    try:
        limit = min(max(1, limit), 200)
        results = get_module_test_cases(module_id, project_id, limit)
        return _ok({
            "module_id": module_id,
            "project_id": project_id,
            "count": len(results),
            "test_cases": results,
        })
    except Exception as e:
        return _err(str(e))


@mcp.tool()
def search_in_project_tool(query: str, project_id: str, limit: int = 20) -> str:
    """
    Search for test cases within a single project.
    Matches against name, pid (e.g. 'TC-378'), description, and precondition — in that order.
    Best when the tester knows which project they're working in.
    Args:
        query: search term (case-insensitive, partial match)
        project_id: numeric qTest project ID to scope the search
        limit: max results (default 20)
    Returns: JSON list of full test case objects each containing id, name, pid,
             description, precondition, moduleName, projectName, test_steps, dates.
    """
    try:
        limit = min(max(1, limit), 100)
        results = search_in_project(query, project_id, limit)
        return _ok({
            "query": query,
            "project_id": project_id,
            "total_found": len(results),
            "results": results,
        })
    except Exception as e:
        return _err(str(e))


@mcp.tool()
def search_across_projects_tool(
    query: str,
    project_ids: str = "",
    limit: int = 30,
) -> str:
    """
    Search for test cases across multiple projects or ALL projects.
    Use when the tester isn't sure which project contains the test,
    or when they have access to multiple projects and want a broad search.
    Matches against name, pid, description, precondition, and moduleName — in that order.
    Args:
        query: search term (case-insensitive, partial match)
        project_ids: comma-separated project IDs to search (e.g. '484,485').
                     Leave empty "" to search ALL projects.
        limit: max total results (default 30)
    Returns: JSON list of full test case objects each containing id, name, pid,
             description, precondition, moduleName, projectName, test_steps, dates.
    """
    try:
        limit = min(max(1, limit), 100)
        pid_list = [p.strip() for p in project_ids.split(",") if p.strip()] if project_ids.strip() else None
        results = search_across_projects(query, pid_list, limit)
        return _ok({
            "query": query,
            "scoped_to_projects": pid_list or "all",
            "total_found": len(results),
            "results": results,
        })
    except Exception as e:
        return _err(str(e))


@mcp.tool()
def search_by_module_name_tool(
    module_name: str,
    project_id: str = "",
    limit: int = 20,
) -> str:
    """
    Find test cases whose module name contains the given term.
    Useful when a tester knows the module (e.g. 'Clinician', 'Webservices')
    but not the specific test case names.
    Args:
        module_name: partial or full module name to match (case-insensitive)
        project_id: optional project ID to narrow results; leave "" for all projects
        limit: max results (default 20)
    Returns: JSON list of full test case objects each containing id, name, pid,
             description, precondition, moduleName, projectName, test_steps, dates.
    """
    try:
        limit = min(max(1, limit), 100)
        pid = project_id.strip() if project_id.strip() else None
        results = search_by_module_name(module_name, pid, limit)
        return _ok({
            "module_name_query": module_name,
            "project_id": pid or "all",
            "total_found": len(results),
            "results": results,
        })
    except Exception as e:
        return _err(str(e))


@mcp.tool()
def find_by_id(identifier: str, project_id: str = "") -> str:
    """
    Look up a specific test case by its qTest ID.
    Accepts:
      - pid format: 'TC-378'
      - numeric qtestId: '793197'
    Args:
        identifier: the test case ID (pid like 'TC-378' or numeric ID like '793197')
        project_id: optional — narrow to a specific project
    Returns: JSON with full test case detail including test steps.
    """
    try:
        pid = project_id.strip() if project_id.strip() else None
        results = find_by_identifier(identifier, pid)
        return _ok({
            "identifier": identifier,
            "total_found": len(results),
            "test_cases": results,
        })
    except Exception as e:
        return _err(str(e))


@mcp.tool()
def get_testcase_detail(identifier: str, project_id: str) -> str:
    """
    Get the complete details of a test case including all test steps,
    preconditions, description, module, and project information.
    Args:
        identifier: pid ('TC-378') or numeric qtestId ('793197')
        project_id: qTest project ID
    Returns: JSON with full test case details and step-by-step test instructions.
    """
    try:
        ids = [identifier]
        results = get_test_case_details(ids, project_id)
        if not results:
            return _err(f"No test case found for identifier '{identifier}' in project '{project_id}'")
        return _ok(results[0])
    except Exception as e:
        return _err(str(e))


@mcp.tool()
def get_project_stats_tool(project_id: str) -> str:
    """
    Get aggregated statistics for a project: total test cases and
    a breakdown of how many test cases are in each module.
    Use to understand the scope and distribution of test coverage.
    Args:
        project_id: numeric qTest project ID
    Returns: JSON with total_test_cases, total_modules, and per-module counts.
    """
    try:
        stats = get_project_stats(project_id)
        if not stats:
            return _err(f"No data found for project '{project_id}'")
        return _ok(stats)
    except Exception as e:
        return _err(str(e))


@mcp.tool()
def list_testcases_tool(project_id: str, module_id: str = "", limit: int = 20) -> str:
    """
    List test cases for a project without any text filter.
    Use when a tester wants to browse or sample what's available.
    Args:
        project_id: numeric qTest project ID
        module_id: optional module ID to narrow listing
        limit: max results (default 20, max 100)
    Returns: JSON list of full test case objects each containing id, name, pid,
             description, precondition, moduleName, projectName, test_steps, dates.
    """
    try:
        limit = min(max(1, limit), 100)
        mid = module_id.strip() if module_id.strip() else None
        results = list_test_cases(project_id, mid, limit=limit)
        return _ok({
            "project_id": project_id,
            "module_id": mid or "all",
            "count": len(results),
            "test_cases": results,
        })
    except Exception as e:
        return _err(str(e))


# ── entry point ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    mcp.run(transport="stdio")

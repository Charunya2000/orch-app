#!/usr/bin/env python3
"""
MCP Server for CI/CD Assistant.
Provides tools to fetch GitHub Actions build data for LLM-powered analysis.
Runs as a stdio MCP server, called by mcp_client.py.
"""

import json
import logging
import os
import sys

from mcp.server.fastmcp import FastMCP

# Setup logging
logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

# Add workspace root to Python path
workspace_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if workspace_root not in sys.path:
    sys.path.insert(0, workspace_root)

from app.cicd._utils import GitHubActionsClient, extract_error_section, build_failure_context

# Initialize MCP
mcp = FastMCP("CICDTools")

# Lazy-init GitHub client
_gh_client = None


def get_gh_client() -> GitHubActionsClient:
    global _gh_client
    if _gh_client is None:
        _gh_client = GitHubActionsClient()
    return _gh_client


# ============================================================================
# MCP Tools
# ============================================================================


@mcp.tool()
def get_build_summary(url: str) -> str:
    """
    Get a summary of a GitHub Actions workflow run.
    Input: Full GitHub Actions URL (e.g. https://github.kp.org/HPTS/orchestration-app-api/actions/runs/2382729)
    Returns: JSON with run status, conclusion, branch, commit, job overview.
    """
    try:
        gh = get_gh_client()
        parsed = gh.parse_github_actions_url(url)
        run = gh.get_workflow_run(parsed["owner"], parsed["repo"], parsed["run_id"])
        jobs = gh.get_jobs_for_run(parsed["owner"], parsed["repo"], parsed["run_id"])

        summary = {
            "run_id": run["run_id"],
            "name": run["name"],
            "status": run["status"],
            "conclusion": run["conclusion"],
            "branch": run["branch"],
            "commit": run["commit_sha"][:7] if run.get("commit_sha") else None,
            "commit_message": run["commit_message"],
            "started_at": run["run_started_at"],
            "html_url": run["html_url"],
            "total_jobs": len(jobs),
            "jobs": [
                {
                    "name": j["name"],
                    "conclusion": j.get("conclusion"),
                    "steps_total": len(j.get("steps", [])),
                    "steps_failed": sum(
                        1 for s in j.get("steps", []) if s.get("conclusion") == "failure"
                    ),
                }
                for j in jobs
            ],
        }
        return json.dumps(summary, indent=2, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


@mcp.tool()
def get_failed_steps(url: str) -> str:
    """
    Get details of all failed steps in a GitHub Actions workflow run.
    Input: Full GitHub Actions URL
    Returns: JSON list of failed jobs and steps with names and step numbers.
    """
    try:
        gh = get_gh_client()
        parsed = gh.parse_github_actions_url(url)
        jobs = gh.get_jobs_for_run(parsed["owner"], parsed["repo"], parsed["run_id"])

        failed = []
        for job in jobs:
            if job.get("conclusion") == "failure":
                failed_steps = [
                    {
                        "step_number": s["number"],
                        "step_name": s["name"],
                        "conclusion": s.get("conclusion"),
                    }
                    for s in job.get("steps", [])
                    if s.get("conclusion") == "failure"
                ]
                failed.append(
                    {
                        "job_name": job["name"],
                        "job_id": job["job_id"],
                        "failed_steps": failed_steps,
                    }
                )

        return json.dumps({"failed_jobs": failed, "total_failures": len(failed)}, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


@mcp.tool()
def get_job_error_logs(url: str) -> str:
    """
    Get the error-relevant portion of logs for the failed job in a GitHub Actions run.
    Input: Full GitHub Actions URL (with or without /job/<id>)
    Returns: Extracted error log section (filtered to show error context, not full log).
    """
    try:
        gh = get_gh_client()
        parsed = gh.parse_github_actions_url(url)
        job_id = parsed.get("job_id")

        # If no job_id in URL, find the failed job
        if not job_id:
            jobs = gh.get_jobs_for_run(parsed["owner"], parsed["repo"], parsed["run_id"])
            for job in jobs:
                if job.get("conclusion") == "failure":
                    job_id = str(job["job_id"])
                    break

        if not job_id:
            return json.dumps({"error": "No failed job found in this run"})

        logs = gh.get_job_logs(parsed["owner"], parsed["repo"], job_id)
        error_section = extract_error_section(logs, max_lines=100)

        return json.dumps(
            {"job_id": job_id, "error_logs": error_section, "log_lines": len(error_section.split("\n"))},
            indent=2,
        )
    except Exception as e:
        return json.dumps({"error": str(e)})


@mcp.tool()
def get_full_build_context(url: str) -> str:
    """
    Get complete build failure context: run summary + failed steps + error logs.
    This is the comprehensive tool — use it when you need the full picture.
    Input: Full GitHub Actions URL
    Returns: Structured build failure report ready for analysis.
    """
    try:
        gh = get_gh_client()
        result = gh.investigate_build(url=url)
        context = build_failure_context(result)
        return context
    except Exception as e:
        return json.dumps({"error": str(e)})


@mcp.tool()
def list_workflow_runs(
    owner: str = "HPTS",
    repo: str = "orchestration-app-api",
    branch: str = "main",
    status: str = "failure",
    per_page: int = 5,
) -> str:
    """
    List recent workflow runs for a repository.
    Defaults to showing recent failures on main branch.
    Use to find run IDs for further investigation.
    """
    try:
        gh = get_gh_client()
        endpoint = f"/repos/{owner}/{repo}/actions/runs?branch={branch}&status={status}&per_page={per_page}"
        resp = gh._get(endpoint)
        data = resp.json()

        runs = []
        for run in data.get("workflow_runs", []):
            runs.append(
                {
                    "run_id": run["id"],
                    "name": run.get("name"),
                    "conclusion": run.get("conclusion"),
                    "branch": run.get("head_branch"),
                    "commit": run.get("head_sha", "")[:7],
                    "created_at": run.get("created_at"),
                    "html_url": run.get("html_url"),
                }
            )

        return json.dumps({"runs": runs, "total": len(runs)}, indent=2, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


# ============================================================================
# Source Code Inspection Tools
# ============================================================================


@mcp.tool()
def get_recent_commits(
    owner: str = "HPTS",
    repo: str = "orchestration-app-api",
    branch: str = "main",
    count: int = 5,
) -> str:
    """
    Get the most recent commits on a branch.
    Use to understand what changed recently before a build failure.
    Returns: list of commits with sha, author, message, date.
    """
    try:
        gh = get_gh_client()
        commits = gh.get_recent_commits(owner, repo, branch, count)
        return json.dumps({"commits": commits, "branch": branch, "total": len(commits)}, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


@mcp.tool()
def get_commit_changes(
    owner: str = "HPTS",
    repo: str = "orchestration-app-api",
    sha: str = "",
) -> str:
    """
    Get details of a specific commit including files changed and diffs.
    Use to inspect what a particular commit modified.
    Input: owner, repo, sha (full or short — full preferred).
    Returns: commit message, stats, file list with patches.
    """
    try:
        gh = get_gh_client()
        details = gh.get_commit_details(owner, repo, sha)
        return json.dumps(details, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


@mcp.tool()
def get_repo_file(
    owner: str = "HPTS",
    repo: str = "orchestration-app-api",
    path: str = "setup.py",
    ref: str = "main",
) -> str:
    """
    Read a file from the repository (e.g. setup.py, pyproject.toml, Dockerfile).
    Use to inspect version numbers, configs, or any source file.
    Returns: file content as text, or error if not found.
    """
    try:
        gh = get_gh_client()
        content = gh.get_file_content(owner, repo, path, ref)
        if content is None:
            return json.dumps({"error": f"File '{path}' not found at ref '{ref}'"})
        return json.dumps({"path": path, "ref": ref, "content": content}, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


@mcp.tool()
def get_version_files(
    owner: str = "HPTS",
    repo: str = "orchestration-app-api",
    ref: str = "main",
) -> str:
    """
    Fetch common version-defining files: setup.py, pyproject.toml, setup.cfg, pom.xml, package.json.
    Use for version conflict investigations — shows what version is currently set in source.
    Returns: dict of filename -> content for files that exist.
    """
    try:
        gh = get_gh_client()
        files = gh.get_version_files(owner, repo, ref)
        return json.dumps(
            {"files_found": list(files.keys()), "contents": files},
            indent=2,
        )
    except Exception as e:
        return json.dumps({"error": str(e)})


# ============================================================================
# Run MCP Server
# ============================================================================

if __name__ == "__main__":
    mcp.run(transport="stdio")

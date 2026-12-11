"""
CI/CD Assistant API - Investigate GitHub Actions build failures.
Provides both raw data endpoints and LLM-powered analysis.
"""

import json
import logging
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Header, HTTPException, Form
from pydantic import BaseModel

from app.config import Config
from app.cicd._utils import GitHubActionsClient, CICDAnalyzer, build_failure_context, extract_error_section
from app.cicd._db import (
    validate_session_id,
    validate_nuid,
    save_conversation,
    get_conversation_history,
    get_build_context,
    get_session_url,
)

logger = logging.getLogger(__name__)
global_config = Config()
cicd_router = APIRouter()
gh_client = GitHubActionsClient()
analyzer = CICDAnalyzer()


# ============================================================================
# Request / Response Models
# ============================================================================

class BuildInvestigationRequest(BaseModel):
    url: Optional[str] = None           # Full GitHub Actions URL
    owner: Optional[str] = None         # e.g. "HPTS"
    repo: Optional[str] = None      
    run_id: Optional[str] = None    
    job_id: Optional[str] = None      


class BuildInvestigationResponse(BaseModel):
    success: bool
    run_summary: Optional[dict] = None
    failed_steps: Optional[list] = None
    log_excerpt: Optional[str] = None
    analysis: Optional[str] = None
    error: Optional[str] = None


class AIInvestigationRequest(BaseModel):
    """Request for AI-powered build failure analysis."""
    url: Optional[str] = None           # Full GitHub Actions URL
    owner: Optional[str] = None
    repo: Optional[str] = None
    run_id: Optional[str] = None
    job_id: Optional[str] = None
    query: Optional[str] = None         # User's question (specific or general, can be null)
    detail_level: Optional[str] = "concise"  # "concise" (default) or "detailed"
    nuid: str                            # User identifier (required)
    session_id: str                      # Session UUID (required, validated)


class AIInvestigationResponse(BaseModel):
    """Response with LLM analysis of the build failure."""
    success: bool
    session_id: Optional[str] = None
    mode: Optional[str] = None           # "new_investigation" or "followup"
    run_summary: Optional[dict] = None
    failed_steps: Optional[list] = None
    analysis: Optional[str] = None
    model: Optional[str] = None
    tokens_used: Optional[dict] = None
    history_count: Optional[int] = None
    error: Optional[str] = None


# ============================================================================
# Raw Data Endpoints (no LLM)
# ============================================================================

@cicd_router.post("/investigate", response_model=BuildInvestigationResponse)
async def investigate_build(request: BuildInvestigationRequest):
    """
    Investigate a GitHub Actions build failure (raw data, no LLM).
    Provide either a full URL or owner/repo/run_id/job_id.
    """
    try:
        result = gh_client.investigate_build(
            url=request.url,
            owner=request.owner,
            repo=request.repo,
            run_id=request.run_id,
            job_id=request.job_id,
        )

        log_excerpt = None
        if result.get("job_logs"):
            log_excerpt = extract_error_section(result["job_logs"], max_lines=200)

        return BuildInvestigationResponse(
            success=True,
            run_summary={
                "status": result["workflow_run"]["status"],
                "conclusion": result["workflow_run"]["conclusion"],
                "branch": result["workflow_run"]["branch"],
                "commit": result["workflow_run"]["commit_sha"][:7],
                "commit_message": result["workflow_run"]["commit_message"],
                "started_at": result["workflow_run"]["run_started_at"],
                "total_jobs": len(result["jobs"]),
                "failed_jobs": sum(1 for j in result["jobs"] if j["conclusion"] == "failure"),
            },
            failed_steps=result["failed_steps"],
            log_excerpt=log_excerpt,
        )

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        return BuildInvestigationResponse(success=False, error=str(e))


@cicd_router.get("/run/{run_id}/jobs")
async def get_run_jobs(run_id: str, owner: str = "HPTS", repo: str = "orchestration-app-api"):
    """Get all jobs for a workflow run."""
    try:
        jobs = gh_client.get_jobs_for_run(owner, repo, run_id)
        return {"success": True, "jobs": jobs, "count": len(jobs)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@cicd_router.get("/job/{job_id}/logs")
async def get_job_logs(job_id: str, owner: str = "HPTS", repo: str = "orchestration-app-api"):
    """Get raw logs for a specific job."""
    try:
        logs = gh_client.get_job_logs(owner, repo, job_id)
        return {"success": True, "logs": logs}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# AI-Powered Analysis Endpoint (O3 LLM)
# ============================================================================

@cicd_router.post("/investigate-ai", response_model=AIInvestigationResponse)
async def investigate_build_with_ai(request: AIInvestigationRequest):
    """
    AI-powered build failure investigation with interactive follow-up.

    TWO MODES (auto-detected):

    1. **New Investigation** (url provided):
       - Fetches build data from GHA, analyzes with O3
       - Stores build context + conversation in MongoDB

    2. **Follow-up** (no url, just query + session_id):
       - Loads stored build context + conversation history
       - Sends follow-up to O3 with full conversation context
       - No re-fetch from GHA needed

    Required: nuid, session_id (UUID)
    """
    # --- Validate session_id and nuid ---
    if not validate_session_id(request.session_id):
        raise HTTPException(
            status_code=400,
            detail="session_id must be a valid UUID v4 string",
        )
    if not validate_nuid(request.nuid):
        raise HTTPException(
            status_code=400,
            detail="nuid must be a non-empty string",
        )

    has_url = bool(request.url or (request.owner and request.repo and request.run_id))
    is_followup = not has_url and bool(request.query)

    # --- MODE 2: Follow-up conversation (no URL) ---
    if is_followup:
        return await _handle_followup(request)

    # --- MODE 1: New investigation (URL provided) ---
    if not has_url:
        raise HTTPException(
            status_code=400,
            detail="Provide either 'url' or 'owner/repo/run_id' for a new investigation, "
                   "or just 'query' + 'session_id' for a follow-up.",
        )
    return await _handle_new_investigation(request)


async def _handle_new_investigation(request: AIInvestigationRequest) -> AIInvestigationResponse:
    """Mode 1: Full build investigation with GHA fetch + O3 analysis."""
    llm_result = None
    try:
        logger.info(f"New investigation - URL: {request.url}, Query: {request.query}")

        # Step 1: Fetch build data from GHA
        result = gh_client.investigate_build(
            url=request.url,
            owner=request.owner,
            repo=request.repo,
            run_id=request.run_id,
            job_id=request.job_id,
        )

        # Step 2: Build run summary for response
        run_summary = {
            "status": result["workflow_run"]["status"],
            "conclusion": result["workflow_run"]["conclusion"],
            "branch": result["workflow_run"]["branch"],
            "commit": result["workflow_run"]["commit_sha"][:7],
            "commit_message": result["workflow_run"]["commit_message"],
            "started_at": result["workflow_run"]["run_started_at"],
            "run_url": result["workflow_run"]["html_url"],
            "total_jobs": len(result["jobs"]),
            "failed_jobs": sum(1 for j in result["jobs"] if j["conclusion"] == "failure"),
        }

        # Step 3: Build the failure context string (used by LLM + stored for follow-ups)
        failure_context = build_failure_context(result)

        # Step 4: Detail level handling
        effective_query = request.query or ""
        if request.detail_level == "detailed" and "detail" not in effective_query.lower():
            effective_query = f"[DETAILED ANALYSIS REQUESTED] {effective_query}"

        # Step 5: Analyze with O3
        llm_result = analyzer.analyze_build_failure(
            investigate_result=result,
            user_query=effective_query if effective_query.strip() else None,
        )

        # Step 6: Persist conversation + build context to MongoDB
        history_count = 0
        try:
            user_msg = request.query or request.url or "investigate build"
            assistant_msg = llm_result.get("analysis", "")
            if assistant_msg:
                save_conversation(
                    session_id=request.session_id,
                    nuid=request.nuid,
                    user_message=user_msg,
                    assistant_message=assistant_msg,
                    metadata={
                        "url": request.url,
                        "last_query": request.query,
                        "detail_level": request.detail_level,
                    },
                    build_context=failure_context,  # stored once for follow-ups
                )
                history = get_conversation_history(request.session_id)
                history_count = len(history)
        except Exception as save_err:
            logger.warning(f"Failed to persist conversation: {save_err}")

        return AIInvestigationResponse(
            success=True,
            session_id=request.session_id,
            mode="new_investigation",
            run_summary=run_summary,
            failed_steps=result["failed_steps"],
            analysis=llm_result["analysis"],
            model=llm_result.get("model"),
            tokens_used=llm_result.get("tokens_used"),
            history_count=history_count,
        )

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"New investigation failed: {str(e)}")
        return AIInvestigationResponse(success=False, error=str(e))


async def _handle_followup(request: AIInvestigationRequest) -> AIInvestigationResponse:
    """Mode 2: Follow-up conversation using stored build context + history."""
    try:
        logger.info(f"Follow-up query - session: {request.session_id}, query: {request.query}")

        # Load stored build context from initial investigation
        build_ctx = get_build_context(request.session_id)
        if not build_ctx:
            # No prior context — check if session exists at all
            stored_url = get_session_url(request.session_id)
            if not stored_url:
                raise HTTPException(
                    status_code=404,
                    detail="No previous investigation found for this session_id. "
                           "Submit a URL first to start a new investigation.",
                )
            # Session exists but build_context was not saved (edge case)
            # Re-fetch from GHA using stored URL
            logger.info(f"Re-fetching build data from stored URL: {stored_url}")
            result = gh_client.investigate_build(url=stored_url)
            build_ctx = build_failure_context(result)

        # Load conversation history
        history = get_conversation_history(request.session_id)

        # Send follow-up to O3 with full conversation context
        llm_result = analyzer.analyze_followup(
            user_query=request.query,
            conversation_history=history,
            build_context=build_ctx,
        )

        # Persist this exchange
        history_count = 0
        try:
            save_conversation(
                session_id=request.session_id,
                nuid=request.nuid,
                user_message=request.query,
                assistant_message=llm_result.get("analysis", ""),
                metadata={"last_query": request.query},
            )
            history = get_conversation_history(request.session_id)
            history_count = len(history)
        except Exception as save_err:
            logger.warning(f"Failed to persist follow-up: {save_err}")

        return AIInvestigationResponse(
            success=True,
            session_id=request.session_id,
            mode="followup",
            run_summary=None,  # not re-fetched for follow-ups
            failed_steps=None,
            analysis=llm_result["analysis"],
            model=llm_result.get("model"),
            tokens_used=llm_result.get("tokens_used"),
            history_count=history_count,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Follow-up failed: {str(e)}")
        return AIInvestigationResponse(success=False, error=str(e))


# ============================================================================
# Source Code Inspection Endpoints
# ============================================================================


@cicd_router.get("/commits")
async def get_recent_commits(
    owner: str = "HPTS",
    repo: str = "orchestration-app-api",
    branch: str = "main",
    count: int = 5,
):
    """Get recent commits on a branch."""
    try:
        commits = gh_client.get_recent_commits(owner, repo, branch, count)
        return {"success": True, "commits": commits, "branch": branch}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@cicd_router.get("/commit/{sha}")
async def get_commit_details(
    sha: str,
    owner: str = "HPTS",
    repo: str = "orchestration-app-api",
):
    """Get details of a specific commit including files changed and diffs."""
    try:
        details = gh_client.get_commit_details(owner, repo, sha)
        return {"success": True, **details}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@cicd_router.get("/file")
async def get_file_content(
    path: str = "setup.py",
    owner: str = "HPTS",
    repo: str = "orchestration-app-api",
    ref: str = "main",
):
    """Read a file from the repo (e.g. setup.py, pyproject.toml)."""
    try:
        content = gh_client.get_file_content(owner, repo, path, ref)
        if content is None:
            raise HTTPException(status_code=404, detail=f"File '{path}' not found")
        return {"success": True, "path": path, "ref": ref, "content": content}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@cicd_router.get("/version-files")
async def get_version_files(
    owner: str = "HPTS",
    repo: str = "orchestration-app-api",
    ref: str = "main",
):
    """Fetch version-defining files (setup.py, pyproject.toml, etc.)."""
    try:
        files = gh_client.get_version_files(owner, repo, ref)
        return {"success": True, "files_found": list(files.keys()), "contents": files}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# Conversation History Endpoint
# ============================================================================


@cicd_router.get("/history/{session_id}")
async def get_session_history(session_id: str):
    """
    Retrieve conversation history for a CI/CD session.
    session_id must be a valid UUID.
    """
    if not validate_session_id(session_id):
        raise HTTPException(status_code=400, detail="session_id must be a valid UUID v4 string")
    try:
        messages = get_conversation_history(session_id)
        return {
            "success": True,
            "session_id": session_id,
            "messages": messages,
            "count": len(messages),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

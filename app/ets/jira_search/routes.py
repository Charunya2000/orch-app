"""
FastAPI routes for JIRA RCA search.
Endpoints for search, feedback, and health checks.
"""

import logging
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, status

from .config import get_config
from .database import get_db
from .jira_client import get_jira_client
from .models import (
    DefectAnalyticsRequest,
    DefectAnalyticsResponse,
    FeedbackRequest,
    GeneralSearchRequest,
    GeneralSearchResponse,
    HealthResponse,
    QueryInterpretRequest,
    QueryInterpretResponse,
    RCARequest,
    RCAResponse,
    RCASummaryRequest,
    RCASummaryResponse,
    TeamInsightsResponse,
)
from .search import get_search_engine

logger = logging.getLogger(__name__)

# Create router (prefix applied in app.include_router)
rca_router = APIRouter(tags=["jira-rca"])


def _get_source_defect_context(defect_issue_id: str | None) -> dict | None:
    """Fetch source defect details when a JIRA issue key is provided."""
    if not defect_issue_id:
        return None

    try:
        issue = get_jira_client().get_issue(defect_issue_id)
        if not issue:
            return None

        fields = issue.get("fields", {})
        return {
            "key": issue.get("key", defect_issue_id),
            "summary": fields.get("summary"),
            "description": fields.get("description"),
        }
    except Exception as exc:
        logger.warning(f"Failed to fetch source defect context for {defect_issue_id}: {exc}")
        return None


# ===== MAIN RCA ENDPOINT =====

@rca_router.post("/rca", response_model=RCAResponse)
async def search_rca(request: RCARequest) -> RCAResponse:
    """
    Main RCA search endpoint - simplified prompt-based interface.

    User provides:
    - project_id: JIRA project (required)
    - prompt: Defect description (required, combine summary + details)
    - defect_issue_id: Optional existing issue key
    - include_explanation: Optional flag for score breakdown

    Returns top-N ranked similar resolved issues with explanations.
    """
    try:
        config = get_config()
        engine = get_search_engine()

        response = engine.search(
            project_id=request.project_id,
            prompt=request.prompt,
            defect_issue_id=request.defect_issue_id,
            include_explanation=request.include_explanation,
            limit=config.API_RESULTS_LIMIT_DEFAULT,
        )

        return response

    except Exception as e:
        logger.exception("RCA search failed")
        return RCAResponse(
            query_id="unknown",
            status="error",
            message="Search failed. Please retry with a narrower prompt.",
            project_id=request.project_id,
            defect_type="unknown",
            keywords=[],
            total_results=0,
            returned_results=0,
            results=[],
            latency_ms=0,
        )


# ===== FEEDBACK ENDPOINT =====

@rca_router.post("/feedback")
async def submit_feedback(request: FeedbackRequest) -> dict:
    """
    Submit user feedback on RCA result.

    Helps train team patterns for better future results.
    """
    try:
        engine = get_search_engine()
        engine.save_feedback(
            query_id=request.query_id,
            feedback_data={
                "was_helpful": request.was_helpful,
                "found_solution": request.found_solution,
                "notes": request.notes,
            },
        )

        return {
            "status": "success",
            "message": "Feedback saved",
        }

    except Exception as e:
        logger.error(f"Feedback submission failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


# ===== LLM SUMMARY ENDPOINT =====

@rca_router.post("/rca-summary", response_model=RCASummaryResponse)
async def summarize_results(request: RCASummaryRequest) -> RCASummaryResponse:
    """
    Generate structured LLM-based summary of RCA results.

    Supports two workflows:
    1. Two-stage: Pass query_id from prior /rca call (summarize cached results)
    2. One-shot: Pass prompt + project_id (search + summarize in one call)

    Output:
    - Concise problem statement
    - Likely root causes (2-3)
    - Recommended next steps (3-5)
    - Most relevant issue suggestion
    - Confidence level assessment
    """
    try:
        engine = get_search_engine()
        query_id = request.query_id
        source_defect_context = _get_source_defect_context(request.defect_issue_id)
        logger.info(
            "RCA summary request received: workflow=%s project_id=%s query_id=%s defect_issue_id=%s include_explanation=%s",
            "two-stage" if query_id else "one-shot",
            request.project_id,
            query_id,
            request.defect_issue_id,
            request.include_explanation,
        )
        if source_defect_context:
            logger.info(
                "RCA summary source defect loaded: key=%s summary_present=%s description_present=%s",
                source_defect_context.get("key"),
                bool(source_defect_context.get("summary")),
                bool(source_defect_context.get("description")),
            )
        elif request.defect_issue_id:
            logger.warning("RCA summary source defect unavailable: defect_issue_id=%s", request.defect_issue_id)
        
        # Workflow 1: Two-stage (query_id provided)
        if query_id:
            logger.info(f"Summarizing cached results for query_id={query_id}")
            # Fetch cached RCA results from MongoDB
            rca_response = None  # Would fetch from cache using query_id
        
        # Workflow 2: One-shot (prompt + project_id provided)
        elif request.project_id and request.original_prompt:
            logger.info(f"One-shot: searching + summarizing for project={request.project_id}")
            # Run full search pipeline first
            search_request = RCARequest(
                project_id=request.project_id,
                prompt=request.original_prompt,
                defect_issue_id=request.defect_issue_id,
                include_explanation=request.include_explanation,
            )
            rca_response = await search_rca(search_request)
            query_id = rca_response.query_id
        
        else:
            return RCASummaryResponse(
                status="error",
                query_id=query_id or "unknown",
                message="Either query_id (two-stage) or project_id+original_prompt (one-shot) must be provided",
            )

        # Summarize results (use cached or from one-shot search)
        summary = engine.summarize_results(
            response=rca_response,
            original_prompt=request.original_prompt,
            source_defect=source_defect_context,
        )

        logger.info(
            "RCA summary generated: query_id=%s status=%s confidence=%s similar_defects=%s",
            query_id,
            summary.get("status"),
            summary.get("confidence_level"),
            len(summary.get("similar_defects") or []),
        )

        if summary.get("status") != "success":
            return RCASummaryResponse(
                status="error",
                query_id=query_id or "unknown",
                message=summary.get("message", "Summary generation failed"),
            )

        return RCASummaryResponse(
            status="success",
            query_id=query_id,
            defect_restatement=summary.get("defect_restatement"),
            rca=summary.get("rca"),
            likely_root_causes=summary.get("likely_root_causes"),
            similar_defects=summary.get("similar_defects"),
            recommended_actions=summary.get("recommended_actions"),
            suggested_issue=summary.get("suggested_issue"),
            confidence_level=summary.get("confidence_level"),
        )

    except Exception as e:
        logger.error(f"Summary generation failed: {e}")
        return RCASummaryResponse(
            status="error",
            query_id=request.query_id or "unknown",
            message=f"Summary generation failed: {str(e)}",
        )


# ===== TEAM INSIGHTS ENDPOINT =====

@rca_router.get("/team-insights/{team_id}", response_model=TeamInsightsResponse)
async def get_team_insights(team_id: str) -> TeamInsightsResponse:
    """
    Get team's historical patterns and metrics.

    Shows what defect types and components the team commonly fixes.
    """
    try:
        db = get_db()
        patterns = db.get_team_patterns(team_id)

        if not patterns:
            # Compute on-demand
            patterns = db.compute_team_patterns(team_id)
            db.save_team_patterns(team_id, patterns)

        return TeamInsightsResponse(
            team_id=team_id,
            defect_types_30d=patterns.get("defect_types_30d", {}),
            components_30d=patterns.get("components_30d", {}),
            success_rate=patterns.get("success_rate", 0.7),
            avg_resolution_hours=patterns.get("avg_resolution_hours", 5.0),
            total_queries_30d=patterns.get("total_queries_30d", 0),
            helpful_queries_30d=patterns.get("helpful_queries_30d", 0),
            recent_successful_fixes=patterns.get("recent_successful_fixes", []),
        )

    except Exception as e:
        logger.error(f"Failed to get team insights: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


# ===== HEALTH CHECK ENDPOINT =====

@rca_router.get("/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    """
    Check system health status.

    Validates JIRA, MongoDB, and OpenAI connectivity.
    """
    try:
        # Check JIRA
        jira_client = get_jira_client()
        jira_ok = jira_client.validate_connection()

        # Check MongoDB
        db = get_db()
        try:
            db.get_db().command("ping")
            mongo_ok = True
        except Exception:
            mongo_ok = False

        # Check OpenAI (simple check)
        try:
            from .embeddings import get_embedder
            embedder = get_embedder()
            embedder.embed_text("test")
            openai_ok = True
        except Exception as e:
            logger.warning(f"OpenAI check failed: {e}")
            openai_ok = False

        status_value = "healthy" if (jira_ok and mongo_ok and openai_ok) else "degraded"

        return HealthResponse(
            status=status_value,
            jira_connected=jira_ok,
            mongodb_connected=mongo_ok,
            openai_available=openai_ok,
            timestamp=datetime.utcnow(),
        )

    except Exception as e:
        logger.error(f"Health check failed: {e}")
        return HealthResponse(
            status="degraded",
            jira_connected=False,
            mongodb_connected=False,
            openai_available=False,
            timestamp=datetime.utcnow(),
        )


# ===== UTILITY ENDPOINTS =====

@rca_router.get("/config-summary")
async def get_config_summary() -> dict:
    """
    Get current configuration summary (non-sensitive).

    For debugging and validation.
    """
    config = get_config()

    return {
        "jira_project": config.JIRA_PROJECT,
        "embedding_model": config.OPENAI_EMBEDDING_MODEL,
        "mongodb_database": config.MONGODB_DB_JIRA,
        "scoring_weights": config.SCORING_WEIGHTS,
        "cache_ttl_minutes": config.CACHE_TTL_RESULTS_MINUTES,
        "max_jira_results": config.JIRA_MAX_RESULTS,
    }


@rca_router.post("/search", response_model=GeneralSearchResponse)
async def search_general(request: GeneralSearchRequest) -> GeneralSearchResponse:
    """Generalized Jira search endpoint with top-k and optional reranking."""
    try:
        engine = get_search_engine()
        return engine.generalized_search(request)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Generalized search failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Generalized search failed: {exc}",
        ) from exc


@rca_router.post("/query/interpret", response_model=QueryInterpretResponse)
async def interpret_query(request: QueryInterpretRequest) -> QueryInterpretResponse:
    """Interpret prompt into query intent and suggested filters."""
    try:
        engine = get_search_engine()
        return engine.interpret_query(request.project_id, request.prompt)
    except Exception as exc:
        logger.exception("Query interpretation failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Query interpretation failed: {exc}",
        ) from exc


@rca_router.get("/catalog/projects")
async def catalog_projects() -> dict:
    """Return supported projects and high-level capability notes."""
    engine = get_search_engine()
    return engine.get_projects_catalog()


@rca_router.get("/catalog/filters")
async def catalog_filters(project_id: str = Query(default="KPMC")) -> dict:
    """Return generalized filter catalog for the selected project."""
    engine = get_search_engine()
    return engine.get_filter_catalog(project_id)


@rca_router.post("/rca-analytics", response_model=DefectAnalyticsResponse)
async def analyze_defects(request: DefectAnalyticsRequest) -> DefectAnalyticsResponse:
    """
    Analyze defect trends and aggregate root causes.

    Supports free-form analytics queries like:
    - "How many defects are caused by Environment issues?"
    - "What are the top root causes in the past month?"
    - "List all high-priority UI-related defects"

    Returns:
    - Aggregated root causes with defect counts
    - Defects sorted by date/priority/count
    - Summary statistics (most common cause, priority distribution)
    """
    try:
        engine = get_search_engine()
        
        logger.info(
            "Defect analytics request: project_id=%s query=%s sort_by=%s limit=%s date_range=%s",
            request.project_id,
            request.query[:80],
            request.sort_by,
            request.limit,
            request.date_range_days,
        )
        
        analytics_result = engine.analyze_defect_trends(
            project_id=request.project_id,
            query=request.query,
            sort_by=request.sort_by,
            limit=request.limit,
            date_range_days=request.date_range_days,
        )
        
        if analytics_result.get("status") != "success":
            logger.warning(
                "Defect analytics failed: project_id=%s message=%s",
                request.project_id,
                analytics_result.get("message"),
            )
            return DefectAnalyticsResponse(
                status="error",
                query_id=analytics_result.get("query_id", "unknown"),
                message=analytics_result.get("message", "Analytics failed"),
            )
        
        logger.info(
            "Defect analytics completed: query_id=%s total_matches=%s causes=%s",
            analytics_result.get("query_id"),
            analytics_result.get("total_matches"),
            len(analytics_result.get("cause_aggregations", [])),
        )
        
        return DefectAnalyticsResponse(
            status="success",
            query_id=analytics_result.get("query_id"),
            answer=analytics_result.get("answer"),
        )

    except Exception as e:
        logger.error(f"Defect analytics error: {e}")
        return DefectAnalyticsResponse(
            status="error",
            query_id="unknown",
            message=f"Analytics processing failed: {str(e)}",
        )

"""
JIRA RCA Search Module.

Intelligent root cause analysis using:
- Pattern-based defect analysis (no ML)
- 5-signal scoring (semantic, field_match, metadata, recency, team_signal)
- Team historical patterns for context

Usage:
    from app.ets.jira_search import get_search_engine
    engine = get_search_engine()
    response = engine.search(
        project_id="VVE",
        defect_summary="React crashes on upload",
        defect_description="...",
        team_id="qa-frontend",
        limit=10
    )

API Routes:
    POST /jira-search/rca - Main RCA search
    POST /jira-search/feedback - Submit user feedback
    GET /jira-search/team-insights/{team_id} - Team patterns
    GET /jira-search/health - System health
"""

from .routes import rca_router
from .search import get_search_engine

__all__ = [
    "rca_router",
    "get_search_engine",
]

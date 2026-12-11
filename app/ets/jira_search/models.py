"""
Pydantic models for JIRA RCA search.
Request/response contracts for API.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# ===== REQUEST MODELS =====

class RCARequest(BaseModel):
    """Main RCA search request - simplified prompt-based interface."""

    project_id: str = Field(..., description="JIRA project ID (required, e.g., VVE)")
    prompt: str = Field(..., description="Defect description (combine summary + details)")
    defect_issue_id: Optional[str] = Field(
        default=None,
        description="Optional: existing JIRA issue key to find similar issues"
    )
    include_explanation: bool = Field(
        default=True,
        description="Include signal score breakdown in response"
    )


class FeedbackRequest(BaseModel):
    """User feedback on RCA results."""

    query_id: str = Field(..., description="Original query ID")
    result_key: str = Field(..., description="JIRA issue key (VVE-1234)")
    was_helpful: bool = Field(..., description="Did the result help?")
    found_solution: bool = Field(..., description="Did user implement the fix?")
    notes: Optional[str] = Field(default=None, description="Additional feedback")


# ===== RESPONSE MODELS =====

class SignalScore(BaseModel):
    """Individual signal score with explanation."""

    score: float = Field(..., ge=0, le=1, description="Signal score 0-1")
    contribution: float = Field(..., description="Weighted contribution to total")
    reason: str = Field(..., description="Why this score")
    details: Optional[Dict[str, Any]] = Field(default=None, description="Signal-specific details")


class RCAResult(BaseModel):
    """Single ranked RCA result."""

    rank: int = Field(..., ge=1, description="Result rank (1=best)")
    key: str = Field(..., description="JIRA issue key (VVE-1234)")
    summary: str = Field(..., description="Issue summary/title")
    description: Optional[str] = Field(default=None, description="Full issue description (first 500 chars)")
    status: str = Field(..., description="Issue status (Closed, Resolved, etc)")
    component: Optional[str] = Field(default=None, description="Component name")
    priority: Optional[str] = Field(default=None, description="Priority (High, Medium, Low)")
    updated: datetime = Field(..., description="Last update timestamp")

    total_score: float = Field(..., ge=0, le=1, description="Final weighted score")
    signals: Dict[str, SignalScore] = Field(..., description="Breakdown by signal")
    explanation: str = Field(..., description="Human-readable match explanation")

    url: Optional[str] = Field(default=None, description="Link to JIRA issue")


class RCAResponse(BaseModel):
    """RCA search response."""

    query_id: str = Field(..., description="Unique query ID for tracking")
    status: str = Field(..., description="'success' or 'error'")
    message: Optional[str] = Field(default=None, description="Status message")

    # Request echo
    project_id: str = Field(..., description="Project queried")
    defect_type: str = Field(..., description="Classified defect type")
    keywords: List[str] = Field(..., description="Extracted keywords")

    # Results
    total_results: int = Field(..., description="Total JIRA results found")
    returned_results: int = Field(..., description="Results in response")
    results: List[RCAResult] = Field(..., description="Ranked results")

    # Metadata
    latency_ms: int = Field(..., description="End-to-end response time")
    timestamp: datetime = Field(default_factory=datetime.utcnow, description="Response time")


class TeamInsightsResponse(BaseModel):
    """Team historical patterns and metrics."""

    team_id: str = Field(..., description="Team identifier")
    defect_types_30d: Dict[str, int] = Field(..., description="Defect type frequency (30 days)")
    components_30d: Dict[str, int] = Field(..., description="Component work frequency (30 days)")
    success_rate: float = Field(..., ge=0, le=1, description="% of helpful RCAs")
    avg_resolution_hours: float = Field(..., description="Average resolution time")
    total_queries_30d: int = Field(..., description="Total RCA queries (30 days)")
    helpful_queries_30d: int = Field(..., description="Helpful RCA queries (30 days)")
    recent_successful_fixes: List[Dict[str, Any]] = Field(..., description="Recent successful results")


class HealthResponse(BaseModel):
    """System health status."""

    status: str = Field(..., description="'healthy' or 'degraded'")
    jira_connected: bool = Field(..., description="JIRA API accessible")
    mongodb_connected: bool = Field(..., description="MongoDB accessible")
    openai_available: bool = Field(..., description="OpenAI API accessible")
    timestamp: datetime = Field(default_factory=datetime.utcnow)


class RCASummaryRequest(BaseModel):
    """Request for LLM-based summary of search results.
    
    Supports two workflows:
    1. Two-stage (with query_id): Pass query_id from prior /rca call to summarize cached results
    2. One-shot (with prompt): Pass prompt + project_id to search + summarize in one call
    """

    original_prompt: str = Field(..., description="Original defect prompt for context")
    query_id: Optional[str] = Field(None, description="Query ID from prior RCA call (optional for one-shot)")
    project_id: Optional[str] = Field(None, description="Project ID for one-shot search (required if query_id not provided)")
    defect_issue_id: Optional[str] = Field(
        None,
        description="Optional source JIRA issue key to enrich the RCA summary with issue title and description"
    )
    include_explanation: bool = Field(False, description="Include scoring breakdown in one-shot mode")


class SourceDefectContext(BaseModel):
    """Source defect context used to enrich RCA summaries."""

    key: str = Field(..., description="Source JIRA issue key")
    summary: Optional[str] = Field(default=None, description="Source JIRA issue summary/title")
    description: Optional[str] = Field(default=None, description="Source JIRA issue description")


class SimilarDefectReference(BaseModel):
    """Top similar defect referenced in the RCA summary."""

    key: str = Field(..., description="Similar JIRA issue key")
    summary: str = Field(..., description="Similar JIRA issue summary/title")
    correlation: str = Field(..., description="Why this issue correlates to the current defect")
    supporting_details: Optional[str] = Field(
        default=None,
        description="Relevant evidence such as component overlap, failure mode, or notable score signals"
    )


class RCASummaryResponse(BaseModel):
    """LLM-generated structured summary with explanations."""

    status: str = Field(..., description="'success' or 'error'")
    query_id: str = Field(..., description="Original query ID")
    defect_restatement: Optional[str] = Field(
        default=None,
        description="Restated defect based on the user's prompt and any source JIRA context"
    )
    rca: Optional[str] = Field(
        default=None,
        description="In-depth RCA narrative tying the defect to the strongest findings and likely causes"
    )
    likely_root_causes: Optional[List[str]] = Field(
        default=None,
        description="2-3 probable root causes"
    )
    similar_defects: Optional[List[SimilarDefectReference]] = Field(
        default=None,
        description="Top similar defects and the evidence connecting them to the current issue"
    )
    recommended_actions: Optional[List[str]] = Field(
        default=None,
        description="3-5 specific next steps"
    )
    suggested_issue: Optional[str] = Field(
        default=None,
        description="Most relevant result and why"
    )
    confidence_level: Optional[str] = Field(
        default=None,
        description="High/Medium/Low confidence"
    )
    message: Optional[str] = Field(default=None, description="Error message if status=error")


# ===== ANALYTICS REQUEST/RESPONSE MODELS =====

class DefectAnalyticsRequest(BaseModel):
    """Request for statistical/aggregate defect analysis.
    
    Examples:
    - "How many defects are caused by Environment issues?"
    - "What root causes appear in defects from the past 3 months?"
    - "List all UI-related defects by priority"
    """

    project_id: str = Field(..., description="JIRA project ID (required, e.g., VVE)")
    query: str = Field(..., description="Free-form question or analytics query")
    sort_by: str = Field(
        default="date",
        description="Sort results by: date (newest first), priority (High->Low), count (highest causes first)"
    )
    limit: int = Field(default=50, ge=1, le=200, description="Max defects to return in aggregation")
    date_range_days: Optional[int] = Field(
        default=None,
        description="Optional: limit results to defects updated in last N days"
    )


class DefectAnalyticsResponse(BaseModel):
    """Flat analytics response — all detail is rendered inside the answer field."""

    status: str = Field(..., description="'success' or 'error'")
    query_id: str = Field(..., description="Unique query ID for tracking")
    answer: Optional[str] = Field(
        default=None,
        description="Full LLM-generated markdown answer directly addressing the question, including counts, causes, defect list, and recommendations"
    )
    message: Optional[str] = Field(default=None, description="Error detail when status=error")


# ===== GENERALIZED SEARCH MODELS =====

class SearchRetrievalConfig(BaseModel):
    """Retrieval controls for candidate generation."""

    top_k: int = Field(default=50, ge=5, le=200, description="Final ranked candidates to keep before pagination")
    candidate_pool: int = Field(default=100, ge=10, le=500, description="Raw JIRA issues fetched before scoring")


class SearchRankingConfig(BaseModel):
    """Ranking and reranking configuration."""

    strategy: str = Field(default="hybrid", description="Ranking strategy, e.g. hybrid or recency")
    rerank: bool = Field(default=True, description="Apply scorer-based reranking")
    rerank_top_n: int = Field(default=30, ge=1, le=200, description="Top candidate count to rerank")
    weights: Dict[str, float] = Field(
        default_factory=lambda: {"semantic": 0.60, "field_match": 0.30, "metadata": 0.10},
        description="Optional signal weights for ranking explanation",
    )


class ProjectSpecificFilters(BaseModel):
    """Project-scoped business filters."""

    value_stream: List[str] = Field(default_factory=list)
    roadmap_category: List[str] = Field(default_factory=list)
    line_of_business: List[str] = Field(default_factory=list)
    sprint: List[str] = Field(default_factory=list)


class GeneralSearchFilters(BaseModel):
    """General and project-specific filters."""

    statuses: List[str] = Field(default_factory=list)
    priorities: List[str] = Field(default_factory=list)
    issue_types: List[str] = Field(default_factory=list)
    updated_range_days: Optional[int] = Field(default=None, ge=1, le=730)
    created_range_days: Optional[int] = Field(default=None, ge=1, le=730)
    labels_any: List[str] = Field(default_factory=list)
    text_fields: List[str] = Field(default_factory=lambda: ["summary", "description"])
    project_specific: ProjectSpecificFilters = Field(default_factory=ProjectSpecificFilters)


class SearchSort(BaseModel):
    """Sort controls."""

    by: str = Field(default="relevance", description="relevance, updated, or priority")
    direction: str = Field(default="desc", description="asc or desc")


class SearchPagination(BaseModel):
    """Pagination controls."""

    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class SearchFieldsOptions(BaseModel):
    """Controls result payload detail level."""

    include_core: bool = Field(default=True)
    include_description: bool = Field(default=True)
    include_acceptance_criteria: bool = Field(default=True)
    include_project_attributes: bool = Field(default=True)
    include_raw_custom_fields: bool = Field(default=False)


class GeneralSearchOptions(BaseModel):
    """Generalized search behavior options."""

    include_explanations: bool = Field(default=True)
    include_score_breakdown: bool = Field(default=True)
    include_total_count: bool = Field(default=True)
    mode: str = Field(default="targeted_search", description="targeted_search or aggregate_analytics")


class GeneralSearchRequest(BaseModel):
    """Generalized Jira search request."""

    project_id: str = Field(default="KPMC", description="Defaults to KPMC when omitted")
    prompt: Optional[str] = Field(default=None, description="Prompt-first search input")
    retrieval: SearchRetrievalConfig = Field(default_factory=SearchRetrievalConfig)
    ranking: SearchRankingConfig = Field(default_factory=SearchRankingConfig)
    filters: GeneralSearchFilters = Field(default_factory=GeneralSearchFilters)
    sort: SearchSort = Field(default_factory=SearchSort)
    pagination: SearchPagination = Field(default_factory=SearchPagination)
    fields: SearchFieldsOptions = Field(default_factory=SearchFieldsOptions)
    options: GeneralSearchOptions = Field(default_factory=GeneralSearchOptions)


class RetrievalInfo(BaseModel):
    """Retrieval and reranking execution metadata."""

    top_k_requested: int
    candidate_pool_scanned: int
    rerank_applied: bool
    reranked_count: int


class IssueScore(BaseModel):
    """Issue score payload."""

    total: float = Field(..., ge=0, le=1)
    signals: Optional[Dict[str, float]] = Field(default=None)
    rank_stage: Optional[str] = Field(default=None)
    candidate_rank: Optional[int] = Field(default=None)
    final_rank: Optional[int] = Field(default=None)


class GeneralIssueResult(BaseModel):
    """Generalized issue result object."""

    key: str
    title: str
    summary: str
    description: Optional[str] = None
    acceptance_criteria: Optional[str] = None
    status: str
    priority: Optional[str] = None
    issue_type: Optional[str] = None
    created: Optional[datetime] = None
    updated: Optional[datetime] = None
    resolution: Optional[str] = None
    labels: List[str] = Field(default_factory=list)
    components: List[str] = Field(default_factory=list)
    project_fields: Dict[str, Any] = Field(default_factory=dict)
    project_attributes: Optional[Dict[str, Any]] = None
    score: IssueScore
    explanation: Optional[str] = None
    url: Optional[str] = None


class GeneralSearchResponse(BaseModel):
    """Generalized Jira search response."""

    status: str
    query_id: str
    project_id: str
    resolved_mode: str
    interpreted_intent: str
    retrieval_info: RetrievalInfo
    applied_filters: Dict[str, Any]
    total_matches: int
    returned: int
    latency_ms: int
    results: List[GeneralIssueResult] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class QueryInterpretRequest(BaseModel):
    """Prompt interpretation request for client preview."""

    project_id: str = Field(default="KPMC")
    prompt: str


class QueryInterpretResponse(BaseModel):
    """Prompt interpretation response."""

    status: str
    project_id: str
    intent: str
    analysis_depth: str
    suggested_filters: Dict[str, Any]
    keywords: List[str] = Field(default_factory=list)
    confidence: str = Field(default="medium")

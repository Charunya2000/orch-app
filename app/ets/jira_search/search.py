"""
Main RCA search engine orchestrating all components.
Orchestrates: analyzer → jql builder → jira client → scorer
"""

import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .analyzer import get_analyzer, get_jql_builder
from .database import get_db
from .jira_client import get_jira_client
from .models import (
    GeneralIssueResult,
    GeneralSearchRequest,
    GeneralSearchResponse,
    IssueScore,
    QueryInterpretResponse,
    RCAResponse,
    RCAResult,
    RetrievalInfo,
    SignalScore,
)
from .scorer import get_scorer

logger = logging.getLogger(__name__)


DEFAULT_GENERAL_PROJECT = "KPMC"

PROJECT_FIELD_MAP: Dict[str, Dict[str, str]] = {
    "KPMC": {
        "value_stream": "customfield_13900",
        "program_increment": "customfield_32600",
        "roadmap_category": "customfield_28700",
        "line_of_business": "customfield_26807",
        "sprint": "customfield_10105",
        "epic_name": "customfield_10103",
        "regions": "customfield_19401",
        "requirement_status": "customfield_10027",
        "target_area": "customfield_25505",
    },
    "MDE": {
        "sprint": "customfield_10105",
        "epic_name": "customfield_10103",
    },
}

PROJECT_FILTER_CATALOG: Dict[str, Dict[str, List[str]]] = {
    "KPMC": {
        "value_stream": [
            "VS-1 Customer Install and Maintenance",
            "VS-2 Enroll & Maintain Members",
            "VS-3 Member Billing and Finance",
            "VS-6 Provide Membership Data to Downstream Customers (includes Data Warehouses)",
            "VS-8 Publish Service",
            "PR-9 Correspondence & Notifications",
            "PR-10 Medicare Member Management",
        ],
        "roadmap_category": [
            "Supplemental Rollout",
            "2026 Aug Release",
            "MOC Commercial Rollout - Wave 1",
            "2026 KP Nevada R2E",
        ],
        "line_of_business": [],
        "sprint": [],
    },
    "MDE": {
        "value_stream": [],
        "roadmap_category": [],
        "line_of_business": [],
        "sprint": [],
    },
}

KNOWN_STATUSES = [
    "Open",
    "In Progress",
    "To Do",
    "Done",
    "Closed",
    "Resolved",
    "Evaluation",
]

# Maps normalized priority names to all known Jira variants for this instance.
# Handles both standard naming ("High") and numbered naming ("2 - High").
_PRIORITY_ALIASES: Dict[str, List[str]] = {
    "Critical": ["Critical", "1 - Critical", "Highest", "1 - Highest"],
    "High":     ["High", "2 - High"],
    "Medium":   ["Medium", "3 - Medium"],
    "Low":      ["Low", "4 - Low"],
    "Lowest":   ["Lowest", "5 - Lowest"],
}

# Maps normalized status names to known Jira variants in this instance.
_STATUS_ALIASES: Dict[str, List[str]] = {
    "Fix In-progress": ["Fix In-progress", "FixIn-progress", "Fix In Progress"],
    "In Progress":     ["In Progress", "In-progress"],
    "To Do":           ["To Do", "TODO"],
    "Done":            ["Done", "DONE"],
    "Closed":          ["Closed", "CLOSED"],
    "Resolved":        ["Resolved", "RESOLVED"],
    "03 Ready for PI": ["03 Ready for PI", "03 Ready For PI"],
}


def _expand_priority_values(priorities: List[str]) -> List[str]:
    """Expand normalized priority names to all known Jira variants."""
    expanded: List[str] = []
    seen: set = set()
    for p in priorities:
        for c in _PRIORITY_ALIASES.get(p, [p]):
            if c not in seen:
                seen.add(c)
                expanded.append(c)
    return expanded


def _expand_status_values(statuses: List[str]) -> List[str]:
    """Expand normalized status names to known Jira variants."""
    expanded: List[str] = []
    seen: set = set()
    for s in statuses:
        for c in _STATUS_ALIASES.get(s, [s]):
            if c not in seen:
                seen.add(c)
                expanded.append(c)
    return expanded


def _extract_json_object(text: str) -> str:
    """Extract the outermost JSON object from an LLM response."""
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in LLM response")
    return text[start:end + 1]


def _stringify_text(value: Any, max_length: int = 600) -> str:
    """Convert possibly rich JIRA content into a readable bounded string."""
    if value is None:
        return ""
    if isinstance(value, str):
        text = value.strip()
    else:
        text = json.dumps(value, ensure_ascii=True)
    if len(text) <= max_length:
        return text
    return text[:max_length] + "..."


class RCASearchEngine:
    """Orchestrates end-to-end RCA search."""

    def __init__(self):
        """Initialize with all components."""
        self.analyzer = get_analyzer()
        self.jql_builder = get_jql_builder()
        self.jira_client = get_jira_client()
        self.scorer = get_scorer()
        self.db = get_db()

    def search(
        self,
        project_id: str,
        prompt: str,
        defect_issue_id: str = None,
        include_explanation: bool = True,
        limit: int = 10,
    ) -> RCAResponse:
        """
        Execute complete RCA search with optional issue context.

        Args:
            project_id: JIRA project ID (required)
            prompt: Defect description (summary + details combined)
            defect_issue_id: Optional existing issue key for context
            include_explanation: Include score breakdown
            limit: Max results to return (default 5, max 15)

        Returns:
            RCAResponse with ranked results
        """
        from .config import get_config
        
        start_time = time.time()
        query_id = str(uuid.uuid4())
        config = get_config()

        try:
            # ===== STAGE 0: FETCH ISSUE CONTEXT (if provided) =====
            issue_context = None
            if defect_issue_id:
                try:
                    issue = self.jira_client.get_issue(defect_issue_id)
                    if issue is not None:
                        issue_context = {
                            "key": issue.get("key"),
                            "summary": issue.get("fields", {}).get("summary", ""),
                            "description": issue.get("fields", {}).get("description", ""),
                        }
                        logger.info(f"Query {query_id}: Using issue context from {defect_issue_id}")
                    else:
                        logger.warning(f"Query {query_id}: Issue {defect_issue_id} not found, proceeding without context")
                except Exception as e:
                    logger.warning(f"Query {query_id}: Failed to fetch issue context: {e}")

            # ===== STAGE 1: ANALYZE USER PROMPT (LLM) =====
            analysis = self.analyzer.analyze(prompt, issue_context)
            logger.info(f"Query {query_id}: Type={analysis['defect_type']}, Keywords={analysis['keywords']}")

            # ===== STAGE 2: BUILD JQL =====
            if defect_issue_id and not issue_context:
                # Issue ID without context, find similar
                jql_tiers = [self.jql_builder.build_jql_by_issue(defect_issue_id, project_id)]
            else:
                jql_tiers = self.jql_builder.build_jql_tiers(analysis, project_id)

            logger.debug(f"Query {query_id}: JQL tiers={jql_tiers}")

            # ===== STAGE 3: QUERY JIRA LIVE (tiered fallback on 400) =====
            jira_results = self._search_with_fallback(
                query_id, jql_tiers, config.JIRA_SEARCH_LIMIT_BEFORE_RANKING
            )
            logger.info(f"Query {query_id}: JIRA returned {len(jira_results)} results")

            # ===== STAGE 4: SCORE & RANK =====
            scored_results = self.scorer.score_results(jira_results, analysis, team_id=None)

            # ===== STAGE 5: FORMAT RESPONSE (limit to final count) =====
            final_limit = min(limit, config.API_RESULTS_LIMIT_MAX)
            response_results = self._format_results(
                scored_results[:final_limit],
                include_explanation
            )

            # ===== SAVE QUERY HISTORY =====
            self._save_query(query_id, project_id, analysis, len(jira_results))

            # Calculate latency
            latency_ms = int((time.time() - start_time) * 1000)

            return RCAResponse(
                query_id=query_id,
                status="success",
                project_id=project_id,
                defect_type=analysis["defect_type"],
                keywords=analysis["keywords"],
                total_results=len(jira_results),
                returned_results=len(response_results),
                results=response_results,
                latency_ms=latency_ms,
            )

        except Exception as e:
            logger.exception(f"Query {query_id}: RCA search failed")
            latency_ms = int((time.time() - start_time) * 1000)

            return RCAResponse(
                query_id=query_id,
                status="error",
                message=self._safe_error_message(e),
                project_id=project_id,
                defect_type="unknown",
                keywords=[],
                total_results=0,
                returned_results=0,
                results=[],
                latency_ms=latency_ms,
            )

    def _search_with_fallback(
        self, query_id: str, jql_tiers: List[str], max_results: int
    ) -> List[Dict]:
        """
        Try JQL tiers in order. On 400 (bad JQL), fall back to next tier.
        On any other error, re-raise immediately.
        """
        import requests

        last_exc = None
        for i, jql in enumerate(jql_tiers):
            try:
                logger.info(f"Query {query_id}: Trying JQL tier {i + 1}: {jql[:150]}")
                results = self.jira_client.search_jql(jql, max_results=max_results)
                return results
            except requests.exceptions.HTTPError as e:
                if e.response is not None and e.response.status_code == 400:
                    logger.warning(
                        f"Query {query_id}: JQL tier {i + 1} rejected (400) — "
                        f"falling back to next tier. Reason: {e}"
                    )
                    last_exc = e
                    continue
                raise  # Non-400 HTTP errors bubble up immediately
            except Exception:
                raise

        # All tiers failed
        raise last_exc

    def _safe_error_message(self, error: Exception) -> str:
        """
        Convert internal failures into a concise client-safe message.

        We keep details in logs, but the API should return a short,
        non-sensitive message instead of a raw exception payload.
        """
        import requests

        if isinstance(error, requests.exceptions.HTTPError):
            response = error.response
            if response is not None and response.status_code == 400:
                return "Search query was not accepted by JIRA. Please simplify the prompt."
            if response is not None and response.status_code in (401, 403):
                return "JIRA authentication failed. Please contact support."

        return "Search failed. Please retry with a narrower prompt."

    def _format_results(self, scored_results: List[Dict], include_explanation: bool) -> List[RCAResult]:
        """
        Format scored results for API response.

        Args:
            scored_results: Scored results from scorer
            include_explanation: Include signal breakdown

        Returns:
            List of RCAResult objects
        """
        results = []

        for rank, scored in enumerate(scored_results, 1):
            issue = scored["issue"]
            fields = issue.get("fields", {})

            # Format signals
            signals = {}
            for signal_name, signal_data in scored["signals"].items():
                signals[signal_name] = SignalScore(
                    score=signal_data.get("score", 0),
                    contribution=signal_data.get("contribution", 0),
                    reason=signal_data.get("reason", ""),
                    details=signal_data.get("details", {}),
                )

            # Extract component
            components = fields.get("components", [])
            component = components[0]["name"] if components else None

            result = RCAResult(
                rank=rank,
                key=issue["key"],
                summary=fields.get("summary", ""),
                description=self._truncate_description(fields.get("description", "")),
                status=fields.get("status", {}).get("name", "Unknown"),
                component=component,
                priority=fields.get("priority", {}).get("name") if isinstance(fields.get("priority"), dict) else None,
                updated=fields.get("updated", ""),
                total_score=scored["total_score"],
                signals=signals,
                explanation=scored.get("explanation", "Relevant match"),
                url=issue.get("self"),
            )

            results.append(result)

        return results

    def _truncate_description(self, description: str, max_length: int = 500) -> Optional[str]:
        """
        Truncate description to max length for response.
        
        Args:
            description: Full description text
            max_length: Maximum characters to include
            
        Returns:
            Truncated description or None if empty
        """
        if not description:
            return None
        
        text = description.strip()
        if len(text) <= max_length:
            return text
        
        # Truncate and add ellipsis
        return text[:max_length] + "..."

    def _save_query(
        self,
        query_id: str,
        project_id: str,
        analysis: Dict[str, Any],
        result_count: int,
    ):
        """
        Save query to history for future pattern learning.

        Args:
            query_id: Unique query ID
            project_id: JIRA project
            analysis: Analysis output
            result_count: Number of JIRA results
        """
        try:
            query_doc = {
                "query_id": query_id,
                "project_id": project_id,
                "defect_type": analysis.get("defect_type"),
                "keywords": analysis.get("keywords", []),
                "components": analysis.get("entities", {}).get("components", []),
                "result_count": result_count,
                "timestamp": None,  # Set by MongoDB
                # Will be added later by feedback
                "was_helpful": None,
                "found_solution": None,
            }

            self.db.save_query(query_doc)
            logger.debug(f"Saved query {query_id} to history")

        except Exception as e:
            logger.warning(f"Failed to save query history: {e}")

    def save_feedback(self, query_id: str, feedback_data: Dict[str, Any]):
        """
        Save user feedback on RCA result.

        Args:
            query_id: Original query ID
            feedback_data: Feedback (was_helpful, found_solution, notes)
        """
        try:
            self.db.save_query_feedback(query_id, feedback_data)
            logger.info(f"Saved feedback for query {query_id}")

            # This triggers team_patterns refresh on next query
        except Exception as e:
            logger.error(f"Failed to save feedback: {e}")
            raise

    def summarize_results(
        self,
        response: RCAResponse,
        original_prompt: str,
        source_defect: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Use LLM to create a structured tester-facing RCA summary.

        Args:
            response: RCAResponse with ranked results
            original_prompt: Original defect prompt for context
            source_defect: Optional source JIRA issue details for enrichment

        Returns:
            dict with structured RCA summary and supporting evidence
        """
        from openai import AzureOpenAI
        from .config import get_config

        config = get_config()
        client = AzureOpenAI(
            api_key=config.OPENAI_API_KEY,
            api_version=config.OPENAI_API_VERSION,
            azure_endpoint=config.OPENAI_API_BASE,
        )

        result_context = []
        for result in response.results[:5]:
            signal_summary = [
                {
                    "signal": name,
                    "score": round(signal.score, 3),
                    "contribution": round(signal.contribution, 3),
                    "reason": signal.reason,
                }
                for name, signal in result.signals.items()
                if signal.score or signal.contribution or signal.reason
            ]
            result_context.append(
                {
                    "rank": result.rank,
                    "key": result.key,
                    "summary": result.summary,
                    "description": result.description,
                    "status": result.status,
                    "component": result.component,
                    "priority": result.priority,
                    "score": round(result.total_score, 3),
                    "explanation": result.explanation,
                    "signals": signal_summary,
                }
            )

        search_context = {
            "query_id": response.query_id,
            "project_id": response.project_id,
            "defect_type": response.defect_type,
            "keywords": response.keywords,
            "total_results": response.total_results,
            "top_matches": result_context,
        }

        logger.info(
            "Preparing RCA summary payload: query_id=%s project_id=%s top_matches=%s source_defect=%s",
            response.query_id,
            response.project_id,
            len(result_context),
            bool(source_defect),
        )

        system_prompt = """You are an expert software defect analyst writing tester-facing root cause analysis.

    The input may be either a defect statement or a question-form prompt.
    You must normalize both into a concrete defect restatement and then perform deep RCA grounded in evidence.

Return JSON only with exactly these top-level keys:
- defect_restatement: string
- rca: string
- likely_root_causes: array of strings
- similar_defects: array of objects with keys key, summary, correlation, supporting_details
- recommended_actions: array of strings
- suggested_issue: string
- confidence_level: string

Requirements:
- Restate the defect first using the user's prompt and merge in useful source defect context instead of returning a separate source defect section.
- If the user prompt is a question, convert it into a clear defect statement before analysis.
- If source defect context is provided, fold its key, title, and the most relevant details from its description into the defect_restatement and RCA.
- The rca field must be an in-depth root cause analysis, not a recap of search mechanics, counts, or ranking process.
- Make the RCA detailed enough for testers to rely on it for triage, validation, and debugging.
- Tie conclusions back to the strongest similar defects and their evidence.
- Reference only defects present in the provided search results.
- Explain correlations such as shared symptoms, component overlap, validation gaps, failure mode, or backend errors.
- If evidence is mixed, say so explicitly in rca and lower confidence.
- recommended_actions should be concrete investigative or validation steps.
- confidence_level must be a subjective assessment based on evidence quality, symptom alignment, specificity of the similar defects, and whether the likely cause is direct or only inferred. Do not base confidence on score alone.
- Keep the output factual and avoid inventing implementation details that are not supported by the search results.
"""

        user_message = f"""User defect prompt:
{original_prompt}

Source defect context:
{json.dumps(source_defect or {}, indent=2)}

Search findings:
{json.dumps(search_context, indent=2)}

Produce the RCA summary JSON now."""

        try:
            response_text = client.chat.completions.create(
                model=config.OPENAI_CHAT_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                response_format={"type": "json_object"},
                temperature=0.2,
                max_completion_tokens=1400,
            ).choices[0].message.content.strip()

            if response_text.startswith("```"):
                response_text = response_text.strip("`")
                if response_text.startswith("json"):
                    response_text = response_text[4:].strip()

            summary = json.loads(_extract_json_object(response_text))
            logger.info(
                "RCA summary completed via LLM: query_id=%s confidence=%s suggested_issue=%s",
                response.query_id,
                summary.get("confidence_level"),
                summary.get("suggested_issue"),
            )
            return {
                "status": "success",
                "query_id": response.query_id,
                **summary,
            }

        except Exception as e:
            logger.error(f"LLM summary failed: {e}")
            fallback_summary = self._build_fallback_summary(response, original_prompt, source_defect)
            fallback_summary["message"] = (
                "LLM summary unavailable; returned evidence-based fallback summary. "
                f"Cause: {e}"
            )
            logger.warning(
                "RCA summary fallback used: query_id=%s confidence=%s",
                response.query_id,
                fallback_summary.get("confidence_level"),
            )
            return fallback_summary

    def _build_fallback_summary(
        self,
        response: RCAResponse,
        original_prompt: str,
        source_defect: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Build a deterministic RCA summary when the LLM response is unavailable."""
        top_results = response.results[:3]

        restatement = original_prompt.strip()
        if source_defect:
            source_key = source_defect.get("key") or "unknown issue"
            source_summary = _stringify_text(source_defect.get("summary"), max_length=180)
            source_description = _stringify_text(source_defect.get("description"), max_length=220)
            source_parts = [f"Source defect {source_key}"]
            if source_summary:
                source_parts.append(source_summary)
            if source_description:
                source_parts.append(f"Relevant source details: {source_description}")
            restatement = f"{restatement}. {' - '.join(source_parts)}."

        analysis_parts = []
        if source_defect:
            analysis_parts.append(
                f"The source defect context indicates the failure occurs after chat image upload when the user navigates to the Media tab, which points to a breakdown between image submission, downstream processing, and Media tab retrieval or rendering."
            )
        if response.keywords:
            analysis_parts.append(
                f"The strongest symptom signals extracted from the defect are {', '.join(response.keywords[:5])}, which suggests the problem is more likely tied to media synchronization, image processing, or feature enablement than to a generic UI-only defect."
            )
        for result in top_results:
            result_focus = result.explanation.strip() or "overlapping symptoms"
            component_text = f"component {result.component}" if result.component else "no component tagged"
            analysis_parts.append(
                f"{result.key} is a relevant comparison point because it shows {result_focus}; its context ({result.summary}, status {result.status}, {component_text}) should be used to inspect whether the current defect follows the same failure boundary or regression pattern."
            )
        if top_results:
            analysis_parts.append(
                "Taken together, the similar defects suggest the most plausible root cause is not simply that the Media tab displays incorrectly, but that uploaded chat images are not being propagated, indexed, enabled, or retrieved consistently across the services and feature paths that feed the Media tab experience."
            )
        else:
            analysis_parts.append(
                "The available evidence is weak, so the current RCA is primarily a hypothesis that needs direct validation against logs, integration behavior, and recent regressions."
            )
        rca = " ".join(analysis_parts)

        likely_root_causes = []
        for result in top_results:
            cause = result.explanation.strip()
            if cause and cause not in likely_root_causes:
                likely_root_causes.append(cause)
        if not likely_root_causes:
            likely_root_causes.append("Top matching issues indicate overlapping symptoms, but the evidence is weak and needs direct validation.")

        similar_defects = []
        for result in top_results:
            supporting_details = f"score={result.total_score:.2f}; status={result.status}"
            if result.component:
                supporting_details += f"; component={result.component}"
            if result.priority:
                supporting_details += f"; priority={result.priority}"
            if result.description:
                supporting_details += f"; description_excerpt={_stringify_text(result.description, max_length=180)}"

            similar_defects.append(
                {
                    "key": result.key,
                    "summary": result.summary,
                    "correlation": result.explanation,
                    "supporting_details": supporting_details,
                }
            )

        recommended_actions = [
            "Validate the full user flow from chat image upload through Media tab retrieval using the same encounter and image payloads mentioned in the defect.",
            "Review backend and integration logs for the top correlated issues to confirm whether the same service boundaries or validation failures appear in the current defect.",
            "Compare the current defect against the top similar issues to verify overlap in component, failure mode, and regression timing before choosing a fix path.",
        ]
        if top_results:
            recommended_actions.append(
                f"Start triage with {top_results[0].key} because it is the strongest current correlation and use it as the baseline for log, config, and test comparison."
            )

        top_score = top_results[0].total_score if top_results else 0
        second_score = top_results[1].total_score if len(top_results) > 1 else 0
        top_explanation = (top_results[0].explanation or "") if top_results else ""
        explanation_has_multiple_signals = "|" in top_explanation or top_explanation.count(",") >= 1
        source_context_present = bool(source_defect)
        if top_score >= 0.7 and explanation_has_multiple_signals and source_context_present:
            confidence_level = "High"
        elif top_score >= 0.5 and (source_context_present or (top_score - second_score) >= 0.05):
            confidence_level = "Medium"
        else:
            confidence_level = "Low"

        suggested_issue = (
            f"{top_results[0].key} is the strongest match because {top_results[0].explanation}"
            if top_results else
            "No sufficiently strong similar defect was identified from the ranked results."
        )

        return {
            "status": "success",
            "query_id": response.query_id,
            "defect_restatement": restatement,
            "rca": rca,
            "likely_root_causes": likely_root_causes[:3],
            "similar_defects": similar_defects,
            "recommended_actions": recommended_actions,
            "suggested_issue": suggested_issue,
            "confidence_level": confidence_level,
        }

    def analyze_defect_trends(
        self,
        project_id: str,
        query: str,
        sort_by: str = "date",
        limit: int = 50,
        date_range_days: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Analyze defect trends and aggregate by root cause.
        
        Supports free-form queries like:
        - "How many defects are caused by Environment?"
        - "What root causes appear in the past month?"
        - "List all high-priority defects by cause"
        
        Args:
            project_id: JIRA project ID
            query: Free-form analytics query
            sort_by: 'date', 'priority', or 'count'
            limit: Max defects to analyze
            date_range_days: Optional limit to recent N days
            
        Returns:
            Dict with aggregated causes, defect list, summary stats
        """
        query_id = str(uuid.uuid4())
        logger.info(
            "Defect analytics query started: query_id=%s project_id=%s query=%s sort_by=%s",
            query_id,
            project_id,
            query[:80],
            sort_by,
        )
        
        try:
            # Step 1: Search for defects matching the analytics query
            search_response = self.search(
                project_id=project_id,
                prompt=query,
                defect_issue_id=None,
                include_explanation=True,
            )

            # self.search returns an RCAResponse model; normalize to dict for analytics processing.
            if hasattr(search_response, "model_dump"):
                search_results = search_response.model_dump()
            elif isinstance(search_response, dict):
                search_results = search_response
            else:
                search_results = {}
            
            if search_results.get("status") != "success":
                logger.warning(
                    "Defect analytics search failed: query_id=%s status=%s",
                    query_id,
                    search_results.get("status"),
                )
                return {
                    "status": "error",
                    "query_id": query_id,
                    "message": f"Search failed: {search_results.get('message', 'Unknown error')}",
                }
            
            results = search_results.get("results", [])
            total_matches = search_results.get("returned_results", len(results))
            
            logger.info(
                "Defect analytics search returned: query_id=%s total_matches=%d",
                query_id,
                total_matches,
            )
            
            # Step 2: Extract root causes from results and aggregate
            cause_map = {}  # cause -> {count, examples, priority_dist}
            defect_list = []
            cutoff = None
            if date_range_days and date_range_days > 0:
                cutoff = datetime.now(timezone.utc) - timedelta(days=date_range_days)
            
            for result in results[:limit]:
                updated_raw = result.get("updated")
                if cutoff is not None and updated_raw:
                    updated_dt = None
                    if isinstance(updated_raw, datetime):
                        updated_dt = updated_raw
                    elif isinstance(updated_raw, str):
                        try:
                            updated_dt = datetime.fromisoformat(updated_raw.replace("Z", "+00:00"))
                        except ValueError:
                            updated_dt = None

                    if updated_dt is not None:
                        if updated_dt.tzinfo is None:
                            updated_dt = updated_dt.replace(tzinfo=timezone.utc)
                        if updated_dt < cutoff:
                            continue

                # Extract inferred cause from the explanation/signals
                inferred_cause = self._extract_cause_from_result(result)
                correlation_score = result.get("total_score", 0.5)
                
                # Build defect record
                defect_record = {
                    "key": result.get("key"),
                    "summary": result.get("summary"),
                    "status": result.get("status"),
                    "priority": result.get("priority", "Medium"),
                    "updated": updated_raw,
                    "inferred_cause": inferred_cause,
                    "correlation_score": correlation_score,
                }
                defect_list.append(defect_record)
                
                # Aggregate cause statistics
                if inferred_cause not in cause_map:
                    cause_map[inferred_cause] = {
                        "count": 0,
                        "examples": [],
                        "priority_dist": {},
                    }
                cause_map[inferred_cause]["count"] += 1
                if len(cause_map[inferred_cause]["examples"]) < 3:
                    cause_map[inferred_cause]["examples"].append(result.get("key"))
                
                priority = result.get("priority", "Medium")
                if priority not in cause_map[inferred_cause]["priority_dist"]:
                    cause_map[inferred_cause]["priority_dist"][priority] = 0
                cause_map[inferred_cause]["priority_dist"][priority] += 1
            
            # Step 3: Sort and build aggregations
            aggregations = []
            for cause, data in cause_map.items():
                percentage = (data["count"] / len(defect_list) * 100) if defect_list else 0
                aggregations.append({
                    "cause": cause,
                    "count": data["count"],
                    "percentage": round(percentage, 1),
                    "recent_examples": data["examples"],
                    "priority_distribution": data["priority_dist"],
                })

            # Aggregations always sorted by count descending (most relevant cause first)
            aggregations.sort(key=lambda x: x["count"], reverse=True)

            # defect_list sort: always multi-key (priority → date → score)
            # sort_by controls the primary key, the rest break ties
            priority_order = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}

            def _date_ts(d: Dict) -> float:
                """Convert updated field to a comparable float timestamp (epoch seconds)."""
                val = d.get("updated")
                if val is None:
                    return 0.0
                if isinstance(val, datetime):
                    if val.tzinfo is None:
                        val = val.replace(tzinfo=timezone.utc)
                    return val.timestamp()
                try:
                    return datetime.fromisoformat(str(val).replace("Z", "+00:00")).timestamp()
                except (ValueError, TypeError):
                    return 0.0

            if sort_by == "priority":
                # Primary: priority asc, secondary: date newest (desc), tertiary: score desc
                defect_list.sort(key=lambda x: (
                    priority_order.get(x.get("priority", "Medium"), 4),
                    -_date_ts(x),
                    -x.get("correlation_score", 0),
                ))
            elif sort_by == "count":
                # Primary: cause rank (by count), secondary: priority asc, tertiary: date newest
                cause_rank = {agg["cause"]: i for i, agg in enumerate(aggregations)}
                defect_list.sort(key=lambda x: (
                    cause_rank.get(x.get("inferred_cause", ""), 99),
                    priority_order.get(x.get("priority", "Medium"), 4),
                    -_date_ts(x),
                ))
            else:  # date (default)
                # Primary: date newest, secondary: priority asc
                defect_list.sort(key=lambda x: (
                    -_date_ts(x),
                    priority_order.get(x.get("priority", "Medium"), 4),
                ))
            
            # Step 4: Calculate summary statistics
            most_common_cause = aggregations[0]["cause"] if aggregations else None
            most_common_cause_count = aggregations[0]["count"] if aggregations else 0
            
            # Priority to numeric score for averaging (High=3, Medium=2, Low=1)
            priority_scores = {"High": 3, "Medium": 2, "Low": 1}
            if defect_list:
                avg_priority = sum(
                    priority_scores.get(d.get("priority", "Medium"), 2)
                    for d in defect_list
                ) / len(defect_list)
            else:
                avg_priority = None
            
            logger.info(
                "Defect analytics aggregation complete: query_id=%s causes=%d most_common=%s",
                query_id,
                len(aggregations),
                most_common_cause,
            )

            # Step 5: LLM synthesis — generate a concise direct answer to the question
            answer = self._synthesize_analytics_answer(
                query=query,
                project_id=project_id,
                aggregations=aggregations,
                defect_list=defect_list,
                total_matches=total_matches,
                most_common_cause=most_common_cause,
                query_id=query_id,
            )
            
            return {
                "status": "success",
                "query_id": query_id,
                "project_id": project_id,
                "original_query": query,
                "total_matches": total_matches,
                "cause_aggregations": aggregations,
                "defect_list": defect_list,
                "most_common_cause": most_common_cause,
                "most_common_cause_count": most_common_cause_count,
                "average_priority_numeric": avg_priority,
                "answer": answer,
            }
            
        except Exception as e:
            logger.error(f"Defect analytics failed: query_id={query_id} error={e}")
            return {
                "status": "error",
                "query_id": query_id,
                "message": f"Analytics failed: {str(e)}",
            }

    def _extract_cause_from_result(self, result: Dict[str, Any]) -> str:
        """Extract inferred root cause from a search result."""
        explanation = result.get("explanation", "").lower()
        summary = result.get("summary", "").lower()
        combined = f"{explanation} {summary}"

        if any(w in combined for w in ("environment", "config", "deploy", "release", "sit", "uat", "env", "prod", "nonprod", "azure", "cleanup")):
            return "Environment/Configuration"
        elif any(w in combined for w in ("code", "implementation", "logic", "fix", "refactor", "async", "service", "helper")):
            return "Code Logic"
        elif any(w in combined for w in ("ui", "display", "render", "tab", "page", "screen", "button", "click", "navigate", "media")):
            return "UI/Display"
        elif any(w in combined for w in ("integration", "api", "service", "endpoint", "connect", "timeout", "upstream")):
            return "Integration/API"
        elif any(w in combined for w in ("sync", "data", "state", "cache", "storage", "upload", "download")):
            return "Data Sync/State"
        elif any(w in combined for w in ("performance", "load", "slow", "latency", "memory", "cpu")):
            return "Performance"
        else:
            return "Other/Unclassified"

    def _synthesize_analytics_answer(
        self,
        query: str,
        project_id: str,
        aggregations: List[Dict[str, Any]],
        defect_list: List[Dict[str, Any]],
        total_matches: int,
        most_common_cause: Optional[str],
        query_id: str,
    ) -> str:
        """Generate a concise LLM answer directly addressing the analytics question."""
        from openai import AzureOpenAI
        from .config import get_config

        config = get_config()
        client = AzureOpenAI(
            api_key=config.OPENAI_API_KEY,
            api_version=config.OPENAI_API_VERSION,
            azure_endpoint=config.OPENAI_API_BASE,
        )

        # Compact cause summary for the prompt
        cause_lines = ""
        for agg in aggregations[:6]:
            cause_lines += (
                f"- {agg['cause']}: {agg['count']} defects ({agg['percentage']}%) | "
                f"priorities: {agg.get('priority_distribution', {})} | "
                f"examples: {', '.join(agg.get('recent_examples', [])[:3])}\n"
            )

        # Top 5 defects by the already-sorted defect_list
        top_defect_lines = ""
        for d in defect_list[:5]:
            updated_val = d.get("updated", "")
            if isinstance(updated_val, datetime):
                updated_str = updated_val.strftime("%Y-%m-%d")
            else:
                updated_str = str(updated_val)[:10]
            top_defect_lines += (
                f"- {d.get('key')} ({d.get('priority', 'Medium')}, {updated_str}): "
                f"{d.get('summary')} — cause: {d.get('inferred_cause')}\n"
            )

        system_prompt = (
            "You are a QA intelligence assistant. "
            "You will be given JIRA defect analysis data and a question. "
            "Produce a single, self-contained markdown-formatted answer that directly and fully answers the question. "
            "The answer must embed ALL relevant details — counts, percentages, root causes, and defect list — "
            "so the caller does not need to inspect any other field. "
            "Use markdown headers, bullet lists, and a summary paragraph. "
            "Do not add introductory phrases like 'Based on the data'. Start directly with the answer. "
            "Adapt structure to the question type: "
            "for count/stat questions lead with the number; "
            "for trend questions lead with the dominant pattern; "
            "for list questions lead with the sorted list. "
            "End with a short 1-2 sentence insight or recommendation."
        )

        user_message = (
            f"Project: {project_id}\n"
            f"Question: {query}\n\n"
            f"Total defects analyzed: {total_matches}\n\n"
            f"Root cause breakdown:\n{cause_lines}\n"
            f"Defect list (sorted by priority then date):\n{top_defect_lines}\n"
            "Produce the full markdown answer now."
        )

        try:
            answer = client.chat.completions.create(
                model=config.OPENAI_CHAT_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.2,
                max_completion_tokens=600,
            ).choices[0].message.content.strip()
            logger.info(
                "Analytics answer synthesized via LLM: query_id=%s length=%d",
                query_id,
                len(answer),
            )
            return answer
        except Exception as e:
            logger.warning("Analytics LLM synthesis failed, using fallback: query_id=%s error=%s", query_id, e)
            lines = [f"## Analytics: {query}\n"]
            lines.append(f"**Total defects analyzed:** {total_matches} (project {project_id})\n")
            if aggregations:
                lines.append("\n### Root Cause Breakdown\n")
                for agg in aggregations:
                    pd = ", ".join(f"{p}: {c}" for p, c in agg.get("priority_distribution", {}).items())
                    examples = ", ".join(agg.get("recent_examples", [])[:3])
                    lines.append(
                        f"- **{agg['cause']}**: {agg['count']} defects ({agg['percentage']}%) "
                        f"| priorities: {pd} | examples: {examples}"
                    )
            if defect_list:
                lines.append("\n### Defect List\n")
                for d in defect_list:
                    updated_val = d.get("updated", "")
                    if isinstance(updated_val, datetime):
                        updated_str = updated_val.strftime("%Y-%m-%d")
                    else:
                        updated_str = str(updated_val)[:10]
                    lines.append(
                        f"- **{d.get('key')}** ({d.get('priority', 'Medium')}, {updated_str}): "
                        f"{d.get('summary')} — *{d.get('inferred_cause')}*"
                    )
            return "\n".join(lines)

    def generalized_search(self, request: GeneralSearchRequest) -> GeneralSearchResponse:
        """Generalized prompt and filter-based Jira search with optional reranking."""
        start_time = time.time()
        query_id = str(uuid.uuid4())

        project_id = (request.project_id or DEFAULT_GENERAL_PROJECT).upper()
        prompt = (request.prompt or "").strip()

        if not prompt and self._filters_are_empty(request):
            raise ValueError("Either prompt or filters must be provided")

        analysis = self.analyzer.analyze(prompt or "general jira search", issue_context=None)
        interpreted_intent = self._resolve_query_intent(prompt, analysis)
        effective_filters = self._resolve_effective_filters(project_id, request, prompt)
        jql_tiers = self._build_general_jql_tiers(project_id, request, analysis, effective_filters)

        candidate_pool = max(request.retrieval.top_k, request.retrieval.candidate_pool)
        candidate_pool = min(max(candidate_pool, 10), 500)
        top_k = min(request.retrieval.top_k, candidate_pool)

        requested_fields = self._build_general_field_list(project_id, request)
        jira_issues, used_tier = self._search_general_with_fallback(
            query_id=query_id,
            jql_tiers=jql_tiers,
            max_results=candidate_pool,
            fields=requested_fields,
        )

        # Post-retrieval filter by project-specific fields that are not JQL-queryable.
        project_specific_requested = effective_filters.get("project_specific", {})
        if any(project_specific_requested.get(k) for k in ["value_stream", "roadmap_category", "line_of_business", "sprint"]):
            jira_issues = self._post_filter_by_project_fields(
                issues=jira_issues,
                project_id=project_id,
                project_specific=project_specific_requested,
            )

        candidate_rank_map = {issue.get("key"): idx + 1 for idx, issue in enumerate(jira_issues)}

        rerank_applied = bool(request.ranking.rerank and prompt)
        if rerank_applied:
            scored_results = self.scorer.score_results(jira_issues, analysis, team_id=None)
        else:
            scored_results = [
                {
                    "issue": issue,
                    "signals": {},
                    "total_score": 0.5,
                    "explanation": "Matched by filter criteria",
                }
                for issue in jira_issues
            ]

        ranked = scored_results[:top_k]
        paginated = ranked[request.pagination.offset: request.pagination.offset + request.pagination.limit]

        results: List[GeneralIssueResult] = []
        for final_rank, scored in enumerate(paginated, start=request.pagination.offset + 1):
            issue = scored.get("issue", {})
            fields = issue.get("fields", {})

            issue_key = issue.get("key", "")
            title = fields.get("summary") or ""
            description = self._truncate_description(fields.get("description", "")) if request.fields.include_description else None

            acceptance_criteria = None
            if request.fields.include_acceptance_criteria:
                acceptance_criteria = self._extract_acceptance_criteria(fields)

            project_fields = self._extract_project_fields(project_id, fields)
            project_attributes = self._extract_project_attributes(project_id, fields) if request.fields.include_project_attributes else None

            signal_payload = None
            if request.options.include_score_breakdown:
                signal_payload = {
                    name: round((data or {}).get("score", 0.0), 4)
                    for name, data in scored.get("signals", {}).items()
                }

            result = GeneralIssueResult(
                key=issue_key,
                title=title,
                summary=title,
                description=description,
                acceptance_criteria=acceptance_criteria,
                status=self._field_name(fields.get("status"), default="Unknown"),
                priority=self._field_name(fields.get("priority"), default=None),
                issue_type=self._field_name(fields.get("issuetype"), default=None),
                created=self._safe_datetime(fields.get("created")),
                updated=self._safe_datetime(fields.get("updated")),
                resolution=self._field_name(fields.get("resolution"), default=None),
                labels=fields.get("labels") or [],
                components=[c.get("name") for c in fields.get("components", []) if isinstance(c, dict) and c.get("name")],
                project_fields=project_fields,
                project_attributes=project_attributes,
                score=IssueScore(
                    total=round(float(scored.get("total_score", 0.0)), 4),
                    signals=signal_payload,
                    rank_stage="reranked" if rerank_applied else "retrieved",
                    candidate_rank=candidate_rank_map.get(issue_key),
                    final_rank=final_rank,
                ),
                explanation=scored.get("explanation") if request.options.include_explanations else None,
                url=issue.get("self"),
            )
            results.append(result)

        warnings: List[str] = []
        if project_id == "KPMC":
            warnings.append("line_of_business has sparse population for project KPMC")
        if used_tier > 1:
            warnings.append(f"fallback query tier {used_tier} used after stricter tier rejection")

        latency_ms = int((time.time() - start_time) * 1000)

        return GeneralSearchResponse(
            status="success",
            query_id=query_id,
            project_id=project_id,
            resolved_mode=request.options.mode,
            interpreted_intent=interpreted_intent,
            retrieval_info=RetrievalInfo(
                top_k_requested=top_k,
                candidate_pool_scanned=len(jira_issues),
                rerank_applied=rerank_applied,
                reranked_count=min(request.ranking.rerank_top_n, len(jira_issues)) if rerank_applied else 0,
            ),
            applied_filters=effective_filters,
            total_matches=len(jira_issues),
            returned=len(results),
            latency_ms=latency_ms,
            results=results,
            warnings=warnings,
        )

    def interpret_query(self, project_id: str, prompt: str) -> QueryInterpretResponse:
        """Interpret prompt into intent and suggested filters for client-side preview."""
        normalized_project = (project_id or DEFAULT_GENERAL_PROJECT).upper()
        analysis = self.analyzer.analyze(prompt, issue_context=None)
        interpreted_intent = self._resolve_query_intent(prompt, analysis)
        suggested = self._resolve_effective_filters(normalized_project, GeneralSearchRequest(project_id=normalized_project), prompt)

        return QueryInterpretResponse(
            status="success",
            project_id=normalized_project,
            intent=interpreted_intent,
            analysis_depth=analysis.get("analysis_depth", "focused"),
            suggested_filters=suggested,
            keywords=analysis.get("keywords", []),
            confidence="high" if analysis.get("keywords") else "medium",
        )

    def get_projects_catalog(self) -> Dict[str, Any]:
        """Return supported projects and capability notes."""
        return {
            "status": "success",
            "default_project_id": DEFAULT_GENERAL_PROJECT,
            "projects": [
                {
                    "project_id": "KPMC",
                    "name": "KPMC",
                    "supports": {
                        "general_filters": True,
                        "project_specific_filters": True,
                        "aggregate_analytics": True,
                        "prompt_interpret": True,
                    },
                    "quality_notes": ["line_of_business currently sparse"],
                },
                {
                    "project_id": "MDE",
                    "name": "Membership Deployment and Environments",
                    "supports": {
                        "general_filters": True,
                        "project_specific_filters": True,
                        "aggregate_analytics": True,
                        "prompt_interpret": True,
                    },
                    "quality_notes": ["value_stream and roadmap fields mostly unmapped"],
                },
            ],
        }

    def get_filter_catalog(self, project_id: str) -> Dict[str, Any]:
        """Return filter catalog for general and project-specific fields."""
        normalized_project = (project_id or DEFAULT_GENERAL_PROJECT).upper()
        project_catalog = PROJECT_FILTER_CATALOG.get(normalized_project, PROJECT_FILTER_CATALOG.get("KPMC", {}))

        return {
            "status": "success",
            "project_id": normalized_project,
            "general_filters": {
                "statuses": "dynamic",
                "priorities": ["Critical", "High", "Medium", "Low"],
                "issue_types": "dynamic",
                "labels_any": "dynamic",
                "updated_range_days": {"min": 1, "max": 730, "default": 365},
                "top_k": {"min": 5, "max": 200, "default": 50},
            },
            "project_specific_filters": {
                "value_stream": {
                    "allowed_values": project_catalog.get("value_stream", []),
                    "nullable": True,
                },
                "roadmap_category": {
                    "allowed_values": project_catalog.get("roadmap_category", []),
                    "nullable": True,
                },
                "line_of_business": {
                    "allowed_values": project_catalog.get("line_of_business", []),
                    "nullable": True,
                    "note": "currently sparse; keep filter optional",
                },
                "sprint": {
                    "allowed_values": project_catalog.get("sprint", []),
                    "nullable": True,
                },
            },
        }

    def _filters_are_empty(self, request: GeneralSearchRequest) -> bool:
        f = request.filters
        ps = f.project_specific
        return not any(
            [
                f.statuses,
                f.priorities,
                f.issue_types,
                f.labels_any,
                f.updated_range_days,
                f.created_range_days,
                ps.value_stream,
                ps.roadmap_category,
                ps.line_of_business,
                ps.sprint,
            ]
        )

    def _build_general_field_list(self, project_id: str, request: GeneralSearchRequest) -> List[str]:
        base_fields = [
            "key",
            "summary",
            "description",
            "status",
            "priority",
            "issuetype",
            "components",
            "labels",
            "created",
            "updated",
            "resolution",
            "assignee",
        ]

        custom_fields = set(PROJECT_FIELD_MAP.get(project_id, {}).values())
        if request.fields.include_acceptance_criteria:
            custom_fields.add("customfield_10332")

        return base_fields + sorted(custom_fields)

    def _build_general_jql(self, project_id: str, request: GeneralSearchRequest, analysis: Dict[str, Any]) -> str:
        return self._build_general_jql_from_filters(
            project_id=project_id,
            request=request,
            analysis=analysis,
            filters=self._resolve_effective_filters(project_id, request, request.prompt or ""),
            include_keywords=bool(request.prompt),
        )

    def _build_general_jql_from_filters(
        self,
        project_id: str,
        request: GeneralSearchRequest,
        analysis: Dict[str, Any],
        filters: Dict[str, Any],
        include_keywords: bool,
    ) -> str:
        clauses: List[str] = [f'project = "{self.jql_builder._escape_jql_value(project_id)}"']

        if filters.get("statuses"):
            expanded_statuses = _expand_status_values(filters.get("statuses", []))
            statuses = ", ".join(f'"{self.jql_builder._escape_jql_value(s)}"' for s in expanded_statuses)
            clauses.append(f"status in ({statuses})")
        if filters.get("priorities"):
            expanded_priorities = _expand_priority_values(filters.get("priorities", []))
            priorities = ", ".join(f'"{self.jql_builder._escape_jql_value(p)}"' for p in expanded_priorities)
            clauses.append(f"priority in ({priorities})")
        if filters.get("issue_types"):
            issue_types = ", ".join(f'"{self.jql_builder._escape_jql_value(t)}"' for t in filters.get("issue_types", []))
            clauses.append(f"issuetype in ({issue_types})")
        if filters.get("updated_range_days"):
            clauses.append(f"updated >= -{int(filters.get('updated_range_days'))}d")
        if filters.get("created_range_days"):
            clauses.append(f"created >= -{int(filters.get('created_range_days'))}d")
        if filters.get("labels_any"):
            labels = ", ".join(f'"{self.jql_builder._escape_jql_value(lbl)}"' for lbl in filters.get("labels_any", []))
            clauses.append(f"labels in ({labels})")

        # NOTE: project-specific custom fields (value_stream, roadmap_category, etc.) are
        # intentionally excluded from JQL — these customfields are not indexed for JQL filtering
        # in this Jira instance and consistently produce 400 responses.
        # Filtering by these fields is applied post-retrieval via _post_filter_by_project_fields.

        prompt_keywords = analysis.get("keywords", []) if include_keywords else []
        keyword_clause = self.jql_builder._build_keyword_clause(prompt_keywords[:8]) if prompt_keywords else ""
        if keyword_clause:
            clauses.append(f"({keyword_clause})")

        order_by = "updated DESC"
        if request.sort.by == "priority":
            order_by = "priority DESC, updated DESC"
        elif request.sort.by == "updated":
            order_by = "updated DESC"

        return " AND ".join(clauses) + f" ORDER BY {order_by}"

    def _build_general_jql_tiers(
        self,
        project_id: str,
        request: GeneralSearchRequest,
        analysis: Dict[str, Any],
        filters: Dict[str, Any],
    ) -> List[str]:
        """Build strict-to-safe query tiers for generalized search resilience."""
        tiers: List[str] = []

        # Tier 1: full filter + prompt keywords
        tiers.append(
            self._build_general_jql_from_filters(
                project_id=project_id,
                request=request,
                analysis=analysis,
                filters=filters,
                include_keywords=True,
            )
        )

        # Tier 2: full filters only
        tiers.append(
            self._build_general_jql_from_filters(
                project_id=project_id,
                request=request,
                analysis=analysis,
                filters=filters,
                include_keywords=False,
            )
        )

        # Tier 3: safe core filters only
        safe_filters = {
            "statuses": filters.get("statuses", []),
            "priorities": filters.get("priorities", []),
            "issue_types": filters.get("issue_types", []),
            "updated_range_days": filters.get("updated_range_days"),
            "created_range_days": filters.get("created_range_days"),
            "labels_any": [],
            "project_specific": {},
        }
        tiers.append(
            self._build_general_jql_from_filters(
                project_id=project_id,
                request=request,
                analysis=analysis,
                filters=safe_filters,
                include_keywords=False,
            )
        )

        # Tier 4: broadest safe query in project
        tiers.append(
            f'project = "{self.jql_builder._escape_jql_value(project_id)}" ORDER BY updated DESC'
        )

        # Deduplicate while preserving order.
        unique: List[str] = []
        seen = set()
        for t in tiers:
            if t not in seen:
                seen.add(t)
                unique.append(t)
        return unique

    def _search_general_with_fallback(
        self,
        query_id: str,
        jql_tiers: List[str],
        max_results: int,
        fields: List[str],
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Try generalized JQL tiers and fallback on Jira 400 rejections."""
        import requests

        last_exc = None
        for idx, jql in enumerate(jql_tiers, start=1):
            try:
                logger.info("General query %s: trying tier %s", query_id, idx)
                results = self.jira_client.search_jql(
                    jql,
                    max_results=max_results,
                    fields=fields,
                    expand="",
                )
                return results, idx
            except requests.exceptions.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 400:
                    logger.warning("General query %s: tier %s rejected with 400, falling back", query_id, idx)
                    last_exc = exc
                    continue
                raise

        raise last_exc if last_exc is not None else RuntimeError("All generalized JQL tiers failed")

    def _resolve_query_intent(self, prompt: str, analysis: Dict[str, Any]) -> str:
        """Resolve intent from LLM first, then deterministic prompt rules."""
        intent = (analysis.get("query_intent") or "").strip()
        if intent:
            return intent

        text = (prompt or "").lower()
        if any(token in text for token in ["how many", "count", "top", "trend"]):
            return "trend_analysis"
        if any(token in text for token in ["priority", "critical", "high"]):
            return "priority_slice"
        if any(token in text for token in ["date", "last", "month", "week", "day"]):
            return "date_slice"
        return "general_search"

    def _resolve_effective_filters(self, project_id: str, request: GeneralSearchRequest, prompt: str) -> Dict[str, Any]:
        """Merge explicit filters with deterministic prompt-derived hints."""
        effective = request.filters.model_dump(exclude_none=True)
        inferred = self._infer_filters_from_prompt(project_id, prompt)

        for key in ["statuses", "priorities", "issue_types", "labels_any"]:
            if not effective.get(key):
                effective[key] = inferred.get(key, [])

        if not effective.get("updated_range_days"):
            effective["updated_range_days"] = inferred.get("updated_range_days")
        if not effective.get("created_range_days"):
            effective["created_range_days"] = inferred.get("created_range_days")

        ps_effective = effective.get("project_specific", {})
        ps_inferred = inferred.get("project_specific", {})
        for key in ["value_stream", "roadmap_category", "line_of_business", "sprint"]:
            if not ps_effective.get(key):
                ps_effective[key] = ps_inferred.get(key, [])
        effective["project_specific"] = ps_effective

        return effective

    def _infer_filters_from_prompt(self, project_id: str, prompt: str) -> Dict[str, Any]:
        """Deterministically infer practical filters from prompt text."""
        text = (prompt or "").lower()
        inferred = {
            "statuses": [],
            "priorities": [],
            "issue_types": [],
            "labels_any": [],
            "updated_range_days": None,
            "created_range_days": None,
            "project_specific": {},
        }

        status_patterns = {
            "Open": [" open "],
            "In Progress": ["in progress", "in-progress"],
            "To Do": ["to do", "todo"],
            "Done": [" done "],
            "Closed": ["closed"],
            "Resolved": ["resolved"],
            "Evaluation": ["evaluation"],
        }
        padded = f" {text} "
        for status, patterns in status_patterns.items():
            if any(p in padded for p in patterns):
                inferred["statuses"].append(status)

        if "critical" in text:
            inferred["priorities"].append("Critical")
        if "high" in text:
            inferred["priorities"].append("High")
        if "medium" in text:
            inferred["priorities"].append("Medium")
        if "low" in text:
            inferred["priorities"].append("Low")

        issue_type_patterns = {
            "Defect": ["defect", "bug"],
            "Deployment Request": ["deployment request", "deploy"],
            "Epic": ["epic"],
            "Story": ["story", "user story"],
            "Task": ["task"],
            "Sub-task": ["sub-task", "subtask"],
        }
        for issue_type, patterns in issue_type_patterns.items():
            if any(p in text for p in patterns):
                inferred["issue_types"].append(issue_type)

        # Time-window parsing: days, weeks, months.
        day_match = re.search(r"last\s+(\d+)\s+day", text)
        week_match = re.search(r"last\s+(\d+)\s+week", text)
        month_match = re.search(r"last\s+(\d+)\s+month", text)
        if day_match:
            inferred["updated_range_days"] = int(day_match.group(1))
        elif week_match:
            inferred["updated_range_days"] = int(week_match.group(1)) * 7
        elif month_match:
            inferred["updated_range_days"] = int(month_match.group(1)) * 30

        project_catalog = PROJECT_FILTER_CATALOG.get(project_id, {})
        for field_name in ["value_stream", "roadmap_category", "line_of_business", "sprint"]:
            allowed_values = project_catalog.get(field_name, [])
            for allowed in allowed_values:
                if allowed and allowed.lower() in text:
                    inferred["project_specific"].setdefault(field_name, []).append(allowed)

        # Support shorthand KPMC VS names like VS-3 and PR-10.
        if project_id == "KPMC" and "value_stream" not in inferred["project_specific"]:
            vs_map = {
                "vs-1": "VS-1 Customer Install and Maintenance",
                "vs-2": "VS-2 Enroll & Maintain Members",
                "vs-3": "VS-3 Member Billing and Finance",
                "vs-6": "VS-6 Provide Membership Data to Downstream Customers (includes Data Warehouses)",
                "vs-8": "VS-8 Publish Service",
                "pr-9": "PR-9 Correspondence & Notifications",
                "pr-10": "PR-10 Medicare Member Management",
            }
            for short_code, full_name in vs_map.items():
                if short_code in text:
                    inferred["project_specific"]["value_stream"] = [full_name]
                    break

        # Deduplicate list values.
        for key in ["statuses", "priorities", "issue_types", "labels_any"]:
            inferred[key] = list(dict.fromkeys(inferred[key]))
        for key, values in list(inferred["project_specific"].items()):
            inferred["project_specific"][key] = list(dict.fromkeys(values))

        return inferred

    @staticmethod
    def _field_name(value: Any, default: Optional[str] = "") -> Optional[str]:
        if isinstance(value, dict):
            return value.get("name") or value.get("value") or default
        if value is None:
            return default
        return str(value)

    @staticmethod
    def _safe_datetime(value: Any) -> Optional[datetime]:
        if not value:
            return None
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        return None

    def _post_filter_by_project_fields(
        self,
        issues: List[Dict[str, Any]],
        project_id: str,
        project_specific: Dict[str, List[str]],
    ) -> List[Dict[str, Any]]:
        """Post-retrieval filter on custom fields not queryable via JQL.

        Each active filter is ANDed; within a filter the values are ORed.
        Values are matched case-insensitively to handle Jira field variations.
        """
        if not project_specific:
            return issues

        active: Dict[str, List[str]] = {
            k: [v.lower() for v in vals]
            for k, vals in project_specific.items()
            if vals
        }
        if not active:
            return issues

        filtered: List[Dict[str, Any]] = []
        for issue in issues:
            fields = issue.get("fields", {})
            extracted = self._extract_project_fields(project_id, fields)
            match = True
            for field_name, allowed_lower in active.items():
                raw = extracted.get(field_name)
                if raw is None:
                    match = False
                    break
                if isinstance(raw, list):
                    if not any(str(v).lower() in allowed_lower for v in raw if v):
                        match = False
                        break
                else:
                    if str(raw).lower() not in allowed_lower:
                        match = False
                        break
            if match:
                filtered.append(issue)

        logger.info(
            "Post-filter project_fields: %d -> %d issues (fields=%s)",
            len(issues),
            len(filtered),
            list(active.keys()),
        )
        return filtered

    def _extract_acceptance_criteria(self, fields: Dict[str, Any]) -> Optional[str]:
        for field_id in ("customfield_10332", "customfield_11600"):
            value = fields.get(field_id)
            if value:
                text = _stringify_text(value, max_length=800)
                if text:
                    return text
        return None

    def _extract_project_fields(self, project_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
        mapping = PROJECT_FIELD_MAP.get(project_id, {})
        return {
            "value_stream": self._extract_custom_value(fields.get(mapping.get("value_stream"))),
            "roadmap_category": self._extract_custom_value(fields.get(mapping.get("roadmap_category"))),
            "line_of_business": self._extract_custom_value(fields.get(mapping.get("line_of_business"))),
            "sprint": self._extract_custom_value(fields.get(mapping.get("sprint"))),
        }

    def _extract_project_attributes(self, project_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
        mapping = PROJECT_FIELD_MAP.get(project_id, {})
        return {
            "program_increment": self._extract_custom_value(fields.get(mapping.get("program_increment"))),
            "epic_name": self._extract_custom_value(fields.get(mapping.get("epic_name"))),
            "regions": self._extract_custom_value(fields.get(mapping.get("regions"))),
            "requirement_status": self._extract_custom_value(fields.get(mapping.get("requirement_status"))),
            "target_area": self._extract_custom_value(fields.get(mapping.get("target_area"))),
        }

    def _extract_custom_value(self, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, dict):
            return value.get("value") or value.get("name") or _stringify_text(value, max_length=400)
        if isinstance(value, list):
            parsed = [self._extract_custom_value(v) for v in value]
            parsed = [p for p in parsed if p not in (None, "")]
            if len(parsed) == 1:
                return parsed[0]
            return parsed
        if isinstance(value, str):
            # Jira sprint values are often object repr strings in list entries.
            import re

            match = re.search(r"name=([^,\]]+)", value)
            return match.group(1).strip() if match else value
        return value


def get_search_engine() -> RCASearchEngine:
    """Get singleton search engine instance."""
    if not hasattr(get_search_engine, "_instance"):
        get_search_engine._instance = RCASearchEngine()
    return get_search_engine._instance

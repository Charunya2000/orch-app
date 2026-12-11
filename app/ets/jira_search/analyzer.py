"""
LLM-based prompt analysis and JQL building.
Uses OpenAI to understand intent, extract details, and design queries.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional

from openai import AzureOpenAI

from .config import get_config

logger = logging.getLogger(__name__)


def _extract_json_object(text: str) -> str:
    """Extract outer JSON object from model output that may include wrappers."""
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in analyzer response")
    return text[start:end + 1]


class PromptAnalyzer:
    """Use LLM to analyze defect prompt and extract structured details."""

    def __init__(self):
        """Initialize Azure OpenAI client."""
        config = get_config()
        self.client = AzureOpenAI(
            api_key=config.OPENAI_API_KEY,
            api_version=config.OPENAI_API_VERSION,
            azure_endpoint=config.OPENAI_API_BASE,
        )
        self.model = config.OPENAI_CHAT_MODEL

    def analyze(self, prompt: str, issue_context: Optional[Dict] = None) -> Dict[str, Any]:
        """
        Use LLM to analyze defect prompt and extract details.

        Args:
            prompt: User's defect description (summary + details combined)
            issue_context: Optional JIRA issue context from defect_issue_id
                {key, summary, description}

        Returns:
            dict with: defect_type, keywords, entities (components, priority)
        """
        # Augment prompt with issue context if provided
        augmented_prompt = prompt
        if issue_context:
            issue_key = issue_context.get("key", "")
            issue_summary = issue_context.get("summary", "")
            issue_description = issue_context.get("description", "")

            augmented_prompt = f"Issue: {issue_key}\nSummary: {issue_summary}\nDescription: {issue_description}\n\nUser Input: {prompt}"

        system_prompt = """You are an issue-intelligence analyzer for JIRA search.

    Input may be any of the following:
    - Defect statement (symptom + impact)
    - Root-cause question (e.g., "what is causing...")
    - Statistical/trend question (e.g., "how many...", "top causes...", "by priority/date")

    Your job is to extract retrieval and analysis signals that generalize across these question types.

    Return ONLY valid JSON with exactly these keys:
    1. defect_type: one of [crash, memory_leak, performance, database, authentication, networking, timeout, ui, api, config, workflow, unknown]
    2. keywords: list of 5-10 high-value search terms for JIRA retrieval
    3. components: list of likely system components/domains involved
    4. priority: inferred urgency [Low, Medium, High, Critical]
    5. query_intent: one of [defect_rca, cause_count, trend_analysis, priority_slice, date_slice, general_search]
    6. analysis_depth: one of [focused, broad]

    Rules:
    - Prefer technical, domain-specific keywords over generic words.
    - Preserve root-cause category words when present (environment, configuration, data sync, integration, performance).
    - Preserve slicing words when present (priority, severity, date/time window, top/bottom, count).
    - If the question is broad/statistical, set analysis_depth=broad and include broader retrieval terms.
    - If the question is specific to one defect/key, set analysis_depth=focused.
    - Do not include markdown or explanation; JSON only."""

        user_message = f"Analyze this defect and respond with JSON:\n{augmented_prompt}"

        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.2,
                max_completion_tokens=200,
            )

            response_text = response.choices[0].message.content.strip()
            extracted = json.loads(_extract_json_object(response_text))

            # Clean and validate extracted data
            keywords = extracted.get("keywords", [])
            if keywords and not isinstance(keywords, list):
                keywords = [keywords] if keywords else []
            keywords = [str(kw).strip() for kw in keywords if kw]  # Remove None/empty values

            # Fallback keyword extraction for non-compliant responses
            if not keywords:
                tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]{3,}", prompt)]
                stop = {"the", "and", "for", "with", "this", "that", "from", "what", "how", "many", "are", "due"}
                deduped = []
                seen = set()
                for token in tokens:
                    if token in stop:
                        continue
                    if token not in seen:
                        seen.add(token)
                        deduped.append(token)
                keywords = deduped[:8]

            components = extracted.get("components", [])
            if components and not isinstance(components, list):
                components = [components]

            return {
                "defect_type": extracted.get("defect_type", "unknown"),
                "keywords": keywords,
                "query_intent": extracted.get("query_intent", "general_search"),
                "analysis_depth": extracted.get("analysis_depth", "focused"),
                "entities": {
                    "components": [str(c).strip() for c in components if c],
                    "priority": extracted.get("priority", "Medium"),
                },
            }

        except Exception as e:
            logger.error(f"LLM analysis failed: {e}")
            return {
                "defect_type": "unknown",
                "keywords": [],
                "entities": {"components": [], "priority": "Medium"},
            }


# JQL special characters that must be escaped for the ~ (contains) operator.
# Hyphen is intentionally excluded: Jira's Lucene text search rejects \- in ~ clauses
# with HTTP 400. Hyphens in words like VS-3 are handled by stripping them in
# _sanitize_keyword_for_text_search instead.
_JQL_SPECIAL_CHARS = re.compile(r'[+&|!(){}\[\]^~*?:\\/]')

# Stopwords that add no search value in JQL
_JQL_STOPWORDS = {
    "the", "and", "for", "are", "not", "with", "this", "that", "have",
    "from", "was", "but", "all", "can", "has", "its", "via", "after",
    "when", "then", "show", "shows", "showing", "shown", "issue", "bug",
    "error", "similar", "same", "tab", "page", "click", "button",
}


class JQLBuilder:
    """Build intelligent JQL queries for JIRA search."""

    def build_jql(self, analysis: Dict[str, Any], project_id: str) -> str:
        """
        Build a robust, intelligent JQL query with tiered fallback strategies.

                Strategy:
                    Tier 1 (best): project + status + expanded keywords
                    Tier 2 (safe): project + status only (broad net)

        Keyword expansion:
          - Splits camelCase tokens (e.g. MediaTab → ["Media", "Tab"])
          - Strips JQL special characters safely
          - Removes stopwords and tokens shorter than MIN_KEYWORD_LENGTH
          - Summary matches weighted higher (searched first, listed first)
                    - Component conditions are intentionally disabled for now because
                        they are project-specific and commonly trigger 400 errors.

        Args:
            analysis: Output from PromptAnalyzer
            project_id: JIRA project ID

        Returns:
            JQL query string
        """
        from .config import get_config
        config = get_config()
        min_len = config.MIN_KEYWORD_LENGTH  # 3

        raw_keywords: List[str] = [kw for kw in analysis.get("keywords", []) if kw]
        entities: Dict = analysis.get("entities", {})

        # Expand keywords: split camelCase, deduplicate, filter
        expanded = self._expand_keywords(raw_keywords, min_len)
        logger.debug(f"JQL keywords expanded: {raw_keywords} → {expanded}")

        # Base query (Tier 3 fallback - always valid)
        base = f'project = "{self._escape_jql_value(project_id)}" AND status IN (Closed, Resolved)'

        # Build keyword conditions (Tier 2)
        keyword_clause = self._build_keyword_clause(expanded)

        # Assemble with tiers
        if keyword_clause:
            # Tier 1: keywords only
            jql = f"{base} AND ({keyword_clause}) ORDER BY updated DESC"
            logger.info(f"JQL Tier-1 (keywords): {jql[:200]}")
        else:
            # Tier 2: bare project/status — still useful for pure semantic search
            jql = f"{base} ORDER BY updated DESC"
            logger.warning(f"JQL Tier-2 (bare fallback) for project {project_id}: no usable keywords extracted")

        return jql

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _expand_keywords(self, raw_keywords: List[str], min_len: int) -> List[str]:
        """
        Expand raw keywords by splitting camelCase, filtering stopwords
        and short tokens, and deduplicating while preserving order.
        """
        seen = set()
        result = []

        for kw in raw_keywords:
            # Split camelCase: "MediaTab" → ["Media", "Tab"]
            parts = re.sub(r'([a-z])([A-Z])', r'\1 \2', kw).split()
            # Also keep the original compound form if it's ≥ min_len
            candidates = parts + ([kw] if len(kw) >= min_len else [])

            for token in candidates:
                clean = re.sub(r"[^A-Za-z0-9]", "", token)  # strip non-alphanumeric
                if len(clean) < min_len:
                    continue
                if clean.lower() in _JQL_STOPWORDS:
                    continue
                key = clean.lower()
                if key not in seen:
                    seen.add(key)
                    result.append(clean)

        return result

    def _build_keyword_clause(self, keywords: List[str]) -> str:
        """
        Build OR conditions for each keyword against summary and description.
        Summary is listed first (JIRA evaluates left-to-right; also gives
        the scorer more summary hits to rank higher).

        Capped at 5 keywords to prevent overly long JQL that Jira rejects.
        """
        if not keywords:
            return ""

        conditions = []
        for kw in keywords[:5]:
            safe = self._escape_jql_contains(kw)
            if not safe:
                continue
            conditions.append(f'summary ~ "{safe}"')
            conditions.append(f'description ~ "{safe}"')

        return " OR ".join(conditions)

    def build_jql_tiers(self, analysis: Dict[str, Any], project_id: str) -> List[str]:
        """
        Return JQL tiers from most specific to broadest safe fallback.
        The caller should try each in order, stopping at the first success.

        Tier 1: keywords only
        Tier 2: bare project + status
        """
        from .config import get_config
        config = get_config()
        min_len = config.MIN_KEYWORD_LENGTH

        raw_keywords: List[str] = [kw for kw in analysis.get("keywords", []) if kw]

        expanded = self._expand_keywords(raw_keywords, min_len)
        base = f'project = "{self._escape_jql_value(project_id)}" AND status IN (Closed, Resolved)'
        order = "ORDER BY updated DESC"

        keyword_clause = self._build_keyword_clause(expanded)

        tiers = []
        if keyword_clause:
            tiers.append(f"{base} AND ({keyword_clause}) {order}")
        tiers.append(f"{base} {order}")  # always add safe fallback

        # Deduplicate while preserving order
        seen = set()
        unique = []
        for t in tiers:
            if t not in seen:
                seen.add(t)
                unique.append(t)
        return unique

    @staticmethod
    def _escape_jql_contains(keyword: str) -> str:
        """
        Escape a keyword for use inside the JQL ~ (contains/text-search) operator.
        JQL text search is Lucene-based; we escape Lucene special chars.

        Hyphens are replaced with a space rather than escaped because Jira
        rejects \\- in text search clauses with HTTP 400. Lucene treats hyphens
        as word separators so a space is semantically equivalent.
        """
        # Replace hyphens with space so VS-3 becomes VS 3 in text search.
        sanitized = keyword.replace("-", " ").strip()
        if not sanitized:
            return ""
        # Escape backslash first, then remaining Lucene special chars.
        escaped = sanitized.replace("\\", "\\\\")
        escaped = _JQL_SPECIAL_CHARS.sub(lambda m: "\\" + m.group(0), escaped)
        # Double quotes inside a quoted string are escaped by doubling.
        escaped = escaped.replace('"', '""')
        return escaped

    @staticmethod
    def _escape_jql_value(value: str) -> str:
        """
        Escape a value used in equality / IN clauses (project, component names).
        Only need to escape double quotes here.
        """
        return value.replace('"', '\\"')

    def build_jql_by_issue(self, issue_key: str, project_id: str) -> str:
        """
        Build JQL to find similar issues (excluding the source issue key).

        Args:
            issue_key: JIRA issue key (e.g., VVE-1234)
            project_id: JIRA project ID

        Returns:
            JQL query string
        """
        safe_proj = self._escape_jql_value(project_id)
        safe_key = self._escape_jql_value(issue_key)
        return (
            f'project = "{safe_proj}" AND status IN (Closed, Resolved) '
            f'AND key != "{safe_key}" ORDER BY updated DESC'
        )


def get_analyzer() -> PromptAnalyzer:
    """Get analyzer singleton instance."""
    if not hasattr(get_analyzer, "_instance"):
        get_analyzer._instance = PromptAnalyzer()
    return get_analyzer._instance


def get_jql_builder() -> JQLBuilder:
    """Get JQL builder singleton instance."""
    if not hasattr(get_jql_builder, "_instance"):
        get_jql_builder._instance = JQLBuilder()
    return get_jql_builder._instance

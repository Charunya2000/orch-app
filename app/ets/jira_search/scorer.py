"""
Multi-signal RCA scoring engine.
5 signals: semantic, field_match, metadata, recency, team_signal
"""

import logging
import math
from typing import Any, Dict, List

from .config import get_config
from .database import get_db
from .embeddings import get_embedder
from .utils import calculate_days_ago, format_explanation

logger = logging.getLogger(__name__)


class RCAScorer:
    """Score and rank JIRA results using 5-signal model."""

    def __init__(self):
        """Initialize scorer with weights from config."""
        config = get_config()
        self.weights = config.SCORING_WEIGHTS
        self.embedder = get_embedder()

    def score_results(
        self,
        jira_results: List[Dict[str, Any]],
        analysis: Dict[str, Any],
        team_id: str = None,
    ) -> List[Dict[str, Any]]:
        """
        Score all JIRA results with deduplication and diversity.

        Args:
            jira_results: Results from JIRA API
            analysis: Output from PromptAnalyzer
            team_id: Optional team ID for team_signal

        Returns:
            Scored, deduplicated, and ranked results
        """
        # Get team patterns if provided
        team_patterns = None
        if team_id:
            db = get_db()
            team_patterns = db.get_team_patterns(team_id)
            if not team_patterns:
                # Compute on-demand
                patterns = db.compute_team_patterns(team_id)
                db.save_team_patterns(team_id, patterns)
                team_patterns = patterns

        # Generate user embedding for semantic scoring
        user_text = f"{analysis.get('defect_type')} {' '.join(analysis.get('keywords', []))}"
        user_embedding = self.embedder.embed_text(user_text)

        # Score each result
        scored = []
        for issue in jira_results:
            signals = self._score_signals(issue, analysis, user_embedding, team_patterns)
            total_score = self._calculate_total_score(signals)

            scored.append({
                "issue": issue,
                "signals": signals,
                "total_score": total_score,
                "explanation": format_explanation(signals),
            })

        # Sort by score (highest first)
        scored.sort(key=lambda x: x["total_score"], reverse=True)

        # Apply diversity filter: remove near-duplicates and penalize similar issues
        deduplicated = self._deduplicate_and_diversify(scored)

        return deduplicated

    def _score_signals(
        self,
        issue: Dict[str, Any],
        analysis: Dict[str, Any],
        user_embedding: List[float],
        team_patterns: Dict = None,
    ) -> Dict[str, Dict[str, Any]]:
        """
        Calculate all 5 signals for an issue.

        Args:
            issue: JIRA issue
            analysis: User analysis
            user_embedding: User query embedding
            team_patterns: Optional team historical data

        Returns:
            Dict of signals with scores and reasons
        """
        signals = {
            "semantic": self._signal_semantic(issue, user_embedding),
            "field_match": self._signal_field_match(issue, analysis),
            "metadata": self._signal_metadata(issue, analysis, team_patterns),
            "recency": self._signal_recency(issue),
            "team_signal": self._signal_team_signal(issue, analysis, team_patterns),
        }

        # Calculate contributions
        total = sum(signals[s]["score"] * self.weights[s] for s in signals)
        for signal_name in signals:
            signals[signal_name]["contribution"] = signals[signal_name]["score"] * self.weights[signal_name]

        return signals

    def _signal_semantic(self, issue: Dict, user_embedding: List[float]) -> Dict[str, Any]:
        """Signal 1: Semantic similarity (30%)."""
        try:
            # Embed issue
            issue_text = f"{issue['fields']['summary']} {issue['fields'].get('description', '')}"
            issue_embedding = self.embedder.embed_text(issue_text)

            # Cosine similarity
            score = self.embedder.cosine_similarity(user_embedding, issue_embedding)

            return {
                "score": score,
                "reason": f"text similarity: {score:.2f}",
            }
        except Exception as e:
            logger.warning(f"Semantic scoring failed: {e}")
            return {"score": 0.5, "reason": "embedding error"}

    def _signal_field_match(self, issue: Dict, analysis: Dict) -> Dict[str, Any]:
        """
        Signal 2: Keyword presence in fields (40% weight).
        
        Enhanced logic:
        - Summary matches score 0.8 (strong signal)
        - Description matches score 0.4 (weaker signal)
        - Multi-keyword matches boosted (2+ keywords = stronger coverage)
        - Single generic keyword matches penalized
        - Generic keywords like "Sync", "Tracker" alone are weak signals
        """
        keywords = analysis.get("keywords", [])
        keywords = [kw for kw in keywords if kw]
        if not keywords:
            return {"score": 0.5, "reason": "no keywords"}

        fields = issue["fields"]
        summary = (fields.get("summary", "") or "").lower()
        description = (fields.get("description", "") or "").lower()

        score = 0.0
        matches = []
        summary_matches = 0
        description_matches = 0

        for kw in keywords:
            kw_lower = kw.lower()
            if kw_lower in summary:
                score += 0.8  # Summary match stronger
                matches.append(f"{kw}(summary)")
                summary_matches += 1
            elif kw_lower in description:
                score += 0.4  # Description match lighter
                matches.append(f"{kw}(desc)")
                description_matches += 1

        # If no matches, return low score
        if not matches:
            return {
                "score": 0.0,
                "reason": "no keyword match",
                "details": {"matches": []},
            }

        # Penalty for single generic keyword match
        # Keywords like "Sync", "Tracker" alone are weak signals
        generic_keywords = {"sync", "tracker", "bug", "issue", "error"}
        if len(matches) == 1:
            matched_kw = matches[0].lower()
            # Extract keyword name (before the parenthesis)
            kw_name = matched_kw.split("(")[0].lower()
            if kw_name in generic_keywords:
                # Single generic keyword: penalize to 0.3 max
                score = min(score * 0.4, 0.3)

        # Boost for multi-keyword matches
        if len(matches) >= 2:
            # 2+ keyword matches = stronger coverage, boost by 20%
            score = min(score * 1.2, 1.0)

        # Normalize by max_possible (all keywords in summary)
        max_possible = len(keywords) * 0.8
        normalized = min(score / max_possible if max_possible > 0 else 0, 1.0)

        reason = f"keywords: {', '.join(matches[:3])}"
        if len(matches) >= 2:
            reason += f" ({len(matches)} match{'es' if len(matches) > 1 else ''})"

        return {
            "score": normalized,
            "reason": reason,
            "details": {
                "matches": matches,
                "summary_matches": summary_matches,
                "description_matches": description_matches,
            },
        }

    def _signal_metadata(
        self, issue: Dict, analysis: Dict, team_patterns: Dict = None
    ) -> Dict[str, Any]:
        """Signal 3: Metadata alignment (15%)."""
        entities = analysis.get("entities", {})
        defect_type = analysis.get("defect_type")
        fields = issue["fields"]

        score = 0.0
        matches = []

        # Direct component match
        user_components = entities.get("components", [])
        issue_components = [c.get("name") for c in fields.get("components", [])]

        for comp in user_components:
            if comp in issue_components:
                score += 0.5
                matches.append(f"component:{comp}")

        # Inferred component match from defect type
        from .utils import DEFECT_COMPONENT_MAP

        if defect_type and defect_type in DEFECT_COMPONENT_MAP:
            likely_comps = DEFECT_COMPONENT_MAP[defect_type]
            for comp in likely_comps:
                if comp in issue_components:
                    score += 0.3
                    matches.append(f"inferred:{comp}")
                    break

        # Historical team pattern
        if team_patterns:
            comp_freq = team_patterns.get("components_30d", {})
            for comp in issue_components:
                if comp in comp_freq:
                    freq = comp_freq[comp]
                    boost = min(freq * 0.05, 0.2)
                    score += boost
                    matches.append(f"team:{comp}({freq}x)")
                    break

        # Priority match
        user_priority = entities.get("priority")
        if user_priority:
            issue_priority = fields.get("priority", {})
            issue_priority_name = issue_priority.get("name") if isinstance(issue_priority, dict) else None

            if issue_priority_name and user_priority.lower() == issue_priority_name.lower():
                score += 0.2
                matches.append(f"priority:{issue_priority_name}")

        # Normalize (max ~1.2)
        normalized = min(score, 1.0)

        reason = " | ".join(matches) if matches else "no metadata match"

        return {
            "score": normalized,
            "reason": reason,
            "details": {"matches": matches},
        }

    def _signal_recency(self, issue: Dict) -> Dict[str, Any]:
        """Signal 4: Age of fix (20%)."""
        try:
            updated = issue["fields"].get("updated")
            if not updated:
                return {"score": 0.5, "reason": "no update date"}

            days_old = calculate_days_ago(updated)

            # Exponential decay: e^(-days/30)
            decay = math.exp(-days_old / 30.0)
            score = max(decay, 0.2)  # Floor at 0.2

            days_text = "today" if days_old == 0 else f"{days_old}d ago"
            return {
                "score": score,
                "reason": f"updated {days_text}",
            }
        except Exception as e:
            logger.warning(f"Recency scoring failed: {e}")
            return {"score": 0.5, "reason": "date parse error"}

    def _signal_team_signal(
        self, issue: Dict, analysis: Dict, team_patterns: Dict = None
    ) -> Dict[str, Any]:
        """Signal 5: Team experience (15%)."""
        if not team_patterns:
            return {"score": 0.2, "reason": "no team history"}

        score = 0.2  # Base engagement
        reasons = []

        # Defect type pattern
        defect_type = analysis.get("defect_type")
        defect_freq = team_patterns.get("defect_types_30d", {})

        if defect_type and defect_type in defect_freq:
            fix_count = defect_freq[defect_type]
            boost = min(fix_count * 0.08, 0.25)
            score += boost
            reasons.append(f"{fix_count}x {defect_type}")

        # Component pattern
        issue_components = [c.get("name") for c in issue["fields"].get("components", [])]
        comp_freq = team_patterns.get("components_30d", {})

        for comp in issue_components:
            if comp in comp_freq:
                comp_count = comp_freq[comp]
                boost = min(comp_count * 0.05, 0.15)
                score += boost
                reasons.append(f"{comp_count}x {comp}")
                break

        # Success rate bonus
        success_rate = team_patterns.get("success_rate", 0.7)
        if success_rate > 0.8:
            score += 0.1
            reasons.append(f"success:{success_rate*100:.0f}%")

        # Resolution speed bonus
        avg_res = team_patterns.get("avg_resolution_hours", 5.0)
        if avg_res < 2:
            score += 0.08
            reasons.append("fast-resolve")

        # Cap at 1.0
        final_score = min(score, 1.0)
        reason = " | ".join(reasons) if reasons else "team baseline"

        return {
            "score": final_score,
            "reason": reason,
            "details": {"team_factors": reasons},
        }
    def _deduplicate_and_diversify(self, scored: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Remove near-duplicate issues and penalize similar ones.
        
        Strategy:
        1. Calculate similarity between all pairs
        2. Mark issues as duplicates if similarity > threshold
        3. Keep highest-scoring issue, remove duplicates
        4. Apply diversity penalty to similar issues
        
        Args:
            scored: Scored results with all details
            
        Returns:
            Deduplicated and diversity-penalized results
        """
        config = get_config()
        duplicate_threshold = config.DUPLICATE_THRESHOLD  # 0.85
        diversity_penalty = config.DIVERSITY_PENALTY  # 0.15

        if len(scored) < 2:
            return scored

        # Build summary embeddings for all issues
        embeddings = []
        for item in scored:
            try:
                summary = item["issue"]["fields"].get("summary", "")
                emb = self.embedder.embed_text(summary)
                embeddings.append(emb)
            except Exception as e:
                logger.warning(f"Failed to embed summary: {e}")
                embeddings.append(None)

        # Get diversity threshold from config
        diversity_min_threshold = getattr(config, 'DIVERSITY_MIN_THRESHOLD', 0.75)

        # Track duplicates and penalties
        duplicate_groups = {}  # Maps issue idx to group leader idx
        penalties = {}  # Maps issue idx to cumulative penalty

        # Find duplicate groups (keep highest score in each group)
        for i in range(len(scored)):
            if i in duplicate_groups:
                continue  # Already marked as duplicate
            
            group = [i]
            
            for j in range(i + 1, len(scored)):
                if j in duplicate_groups:
                    continue
                
                # Compare summaries
                if embeddings[i] is None or embeddings[j] is None:
                    continue
                
                similarity = self.embedder.cosine_similarity(embeddings[i], embeddings[j])
                
                if similarity > duplicate_threshold:
                    # Mark as duplicate of group leader
                    duplicate_groups[j] = i
                    group.append(j)
                elif similarity >= diversity_min_threshold:
                    # Similar but not duplicate - apply gentle penalty
                    if j not in penalties:
                        penalties[j] = 0
                    penalties[j] += diversity_penalty * (similarity - diversity_min_threshold) / (1.0 - diversity_min_threshold)

        # Apply penalties and filter duplicates
        result = []
        for i, item in enumerate(scored):
            if i in duplicate_groups:
                # Skip duplicates
                logger.debug(f"Removing duplicate: {item['issue']['key']}")
                continue
            
            # Apply diversity penalty
            if i in penalties:
                item["total_score"] = max(0, item["total_score"] - penalties[i])
                item["diversity_penalty"] = penalties[i]
                logger.debug(f"Penalized {item['issue']['key']}: -{penalties[i]:.3f}")
            
            result.append(item)

        # Re-sort after penalties
        result.sort(key=lambda x: x["total_score"], reverse=True)
        
        return result

    def _calculate_total_score(self, signals: Dict[str, Dict]) -> float:
        """Calculate weighted total score."""
        total = 0.0
        for signal_name, signal_data in signals.items():
            if signal_name in self.weights:
                total += signal_data.get("score", 0) * self.weights[signal_name]

        return min(total, 1.0)  # Cap at 1.0


def get_scorer() -> RCAScorer:
    """Get singleton scorer instance."""
    if not hasattr(get_scorer, "_instance"):
        get_scorer._instance = RCAScorer()
    return get_scorer._instance

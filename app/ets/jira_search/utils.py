"""
Utility functions for JIRA RCA search.
Keyword extraction, defect classification, text processing.
"""

from collections import Counter
from typing import Dict, List, Set, Tuple

from .config import get_config


# ===== STOPWORDS & PATTERNS =====

STOPWORDS: Set[str] = {
    # Common words
    "a", "an", "and", "or", "the", "is", "are", "was", "were",
    # Pronouns
    "i", "me", "my", "we", "our", "you", "your", "it", "its",
    # Prepositions
    "in", "on", "at", "to", "from", "by", "for", "with", "of",
    # Generic verbs
    "do", "does", "did", "have", "has", "had", "be", "been",
    # Others
    "this", "that", "these", "those", "which", "what", "when", "where", "why", "how"
}

DEFECT_COMPONENT_MAP: Dict[str, List[str]] = {
    "memory_leak": ["Cache", "Backend", "Frontend"],
    "crash": ["Frontend", "API", "Backend"],
    "performance": ["Database", "Cache", "Network"],
    "database": ["Database", "Backend"],
    "authentication": ["Auth", "Backend", "Security"],
    "networking": ["Network", "Backend", "Infrastructure"],
    "timeout": ["Network", "Database", "API"],
    "ui": ["Frontend", "UI"],
    "api": ["API", "Backend"],
}

DEFECT_TYPE_PATTERNS: Dict[str, Tuple[List[str], float]] = {
    "memory_leak": (
        ["memory", "leak", "heap", "oom", "growing memory", "out of memory"],
        1.0
    ),
    "crash": (
        ["crash", "exception", "fatal", "segfault", "core dump", "null pointer", "fault"],
        0.95
    ),
    "performance": (
        ["slow", "latency", "timeout", "throughput", "response time", "hanging"],
        0.9
    ),
    "database": (
        ["database", "sql", "query", "transaction", "deadlock", "constraint"],
        0.85
    ),
    "authentication": (
        ["auth", "login", "password", "token", "401", "403", "unauthorized"],
        0.9
    ),
    "networking": (
        ["network", "connection", "socket", "dns", "timeout", "unreachable"],
        0.8
    ),
}


def extract_keywords(text: str, max_keywords: int = None) -> List[str]:
    """
    Extract meaningful keywords from text.

    Strategy:
    - Filter stopwords
    - Min length requirement
    - Frequency ordering
    - No stemming (exact matching)

    Args:
        text: Input text to process
        max_keywords: Max keywords to return (from config if None)

    Returns:
        List of keywords, ordered by frequency
    """
    if not text:
        return []

    if max_keywords is None:
        max_keywords = get_config().MAX_KEYWORDS
    min_length = get_config().MIN_KEYWORD_LENGTH

    # Tokenize and filter
    words = text.lower().split()
    filtered = [
        w for w in words
        if len(w) >= min_length
        and w not in STOPWORDS
        and w.isalpha()
    ]

    if not filtered:
        return []

    # Frequency counting
    freq = Counter(filtered)
    return [word for word, count in freq.most_common(max_keywords)]


def classify_defect_type(text: str) -> Tuple[str, float]:
    """
    Classify defect type based on keyword patterns.

    Args:
        text: Combined text (summary + description)

    Returns:
        Tuple of (defect_type, confidence_score)
    """
    if not text:
        return "unknown", 0.0

    text_lower = text.lower()
    scores: Dict[str, float] = {}

    for defect_type, (keywords, base_weight) in DEFECT_TYPE_PATTERNS.items():
        score = 0.0
        for keyword in keywords:
            if keyword in text_lower:
                score += base_weight

        scores[defect_type] = score

    if not scores or max(scores.values()) == 0:
        return "unknown", 0.0

    best_type = max(scores, key=scores.get)
    max_score = max(scores.values())

    # Normalize to 0-1 range
    confidence = min(max_score / max(1.0, len(DEFECT_TYPE_PATTERNS.get(best_type, ([], 1))[0])), 1.0)

    return best_type, confidence


def extract_components(text: str) -> List[str]:
    """
    Extract component names from text using known patterns.

    Args:
        text: Input text

    Returns:
        List of component names
    """
    if not text:
        return []

    text_lower = text.lower()
    known_components = {
        # Frontend
        "react": "Frontend",
        "angular": "Frontend",
        "ui": "Frontend",
        "form": "Frontend",
        "button": "Frontend",
        "component": "Frontend",
        # Backend
        "api": "Backend",
        "service": "Backend",
        "controller": "Backend",
        "endpoint": "Backend",
        # Database
        "database": "Database",
        "sql": "Database",
        "query": "Database",
        "transaction": "Database",
        # Cache
        "cache": "Cache",
        "redis": "Cache",
        "memory": "Cache",
        # Auth
        "auth": "Auth",
        "login": "Auth",
        "password": "Auth",
        "token": "Auth",
        # Network
        "network": "Network",
        "connection": "Network",
        "socket": "Network",
    }

    components: Set[str] = set()
    for keyword, component in known_components.items():
        if keyword in text_lower:
            components.add(component)

    return list(components)


def extract_priority(text: str) -> str:
    """
    Infer priority from defect type and text patterns.

    Args:
        text: Input text

    Returns:
        Priority level (High, Medium, Low)
    """
    text_lower = text.lower()

    # Check explicit priority mentions
    if any(w in text_lower for w in ["critical", "urgent", "crash", "down", "broken"]):
        return "High"
    if any(w in text_lower for w in ["severe", "major", "blocker"]):
        return "High"
    if any(w in text_lower for w in ["minor", "trivial", "small"]):
        return "Low"
    if any(w in text_lower for w in ["enhancement", "improvement"]):
        return "Low"

    return "Medium"


def extract_environment(text: str) -> List[str]:
    """
    Extract environment indicators from text.

    Args:
        text: Input text

    Returns:
        List of environment/context indicators
    """
    if not text:
        return []

    text_lower = text.lower()
    known_env = {
        "windows": "Windows",
        "linux": "Linux",
        "mac": "macOS",
        "chrome": "Chrome",
        "firefox": "Firefox",
        "safari": "Safari",
        "edge": "Edge",
        "production": "Production",
        "staging": "Staging",
        "dev": "Development",
    }

    env: Set[str] = set()
    for pattern, label in known_env.items():
        if pattern in text_lower:
            env.add(label)

    return list(env)


def combine_text(*texts: str) -> str:
    """
    Combine multiple text fields safely.

    Args:
        *texts: Variable text fields

    Returns:
        Combined text
    """
    parts = [str(t).strip() for t in texts if t]
    return " ".join(parts)


def normalize_component_name(component: str) -> str:
    """
    Normalize component name to JIRA format.

    Args:
        component: Component name

    Returns:
        Normalized name
    """
    component_map = {
        "frontend": "Frontend",
        "backend": "Backend",
        "database": "Database",
        "cache": "Cache",
        "auth": "Auth",
        "network": "Network",
        "api": "API",
        "ui": "Frontend",
    }
    return component_map.get(component.lower(), component)


def calculate_days_ago(timestamp: str) -> int:
    """
    Calculate days since timestamp.

    Args:
        timestamp: ISO format timestamp string

    Returns:
        Days ago (integer)
    """
    from datetime import datetime, timezone

    try:
        iso_date = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        return (now - iso_date).days
    except (ValueError, AttributeError):
        return 999


def format_explanation(signals: Dict[str, Dict]) -> str:
    """
    Generate human-readable explanation from signals.

    Args:
        signals: Score breakdown by signal

    Returns:
        Single-sentence explanation
    """
    # Get top 2 signals by contribution
    ranked = sorted(
        [(name, sig) for name, sig in signals.items()],
        key=lambda x: x[1].get("contribution", 0),
        reverse=True
    )

    reasons = []
    for name, sig in ranked[:2]:
        reason = sig.get("reason", name)
        if reason and len(reasons) < 2:
            reasons.append(reason)

    if reasons:
        return " | ".join(reasons)
    return "Match found based on relevance signals"

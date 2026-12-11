"""
Configuration for JIRA RCA search.
Uses global app.config.Config pattern (like qtest_search).
"""

from app.config import Config as GlobalConfig


class JiraRCAConfig:
    """JIRA RCA search configuration - uses global config."""

    # Get global config
    _global = GlobalConfig()

    # ===== JIRA (from global config) =====
    JIRA_BASE_URL = "https://jira-aes.kp.org/rest/api/latest"
    JIRA_TOKEN = _global.JIRA_TOKEN  # From global Config
    JIRA_PROJECT = "VVE"
    JIRA_MAX_RESULTS = 100

    # ===== MongoDB (use Azure Cosmos from global) =====
    MONGODB_URI = _global.AZURE_COSMOS_STRING  # Azure Cosmos connection
    MONGODB_DB_JIRA = "jira_search"

    # ===== Azure OpenAI (from global config) =====
    OPENAI_API_KEY = _global.AZURE_OPENAI_API_KEY
    OPENAI_API_BASE = _global.AZURE_OPENAI_ENDPOINT
    OPENAI_API_VERSION = _global.AZURE_OPENAI_API_VERSION
    OPENAI_EMBEDDING_MODEL = _global.DEPLOYMENT_NAME_EMBED
    OPENAI_CHAT_MODEL = _global.DEPLOYMENT_NAME_GEN
    OPENAI_EMBEDDING_DIMENSION = 1536

    # ===== Scoring Configuration (Configurable) =====
    # Active signals: semantic (60%) + field_match (40%)
    # Others commented out — re-enable when validated
    SCORING_WEIGHTS = {
        "semantic":     0.60,   # Embedding similarity (primary)
        "field_match":  0.40,   # Keyword presence (secondary)
        # "metadata":   0.15,   # Component/priority — disabled for now
        # "recency":    0.20,   # Age of fix — disabled for now
        # "team_signal": 0.15,  # Team patterns — disabled (no team_id)
        "metadata":     0.00,
        "recency":      0.00,
        "team_signal":  0.00,
    }

    # ===== Cache Configuration =====
    # Storage: MongoDB for structured data, Azure Storage for embeddings
    CACHE_TTL_RESULTS_MINUTES = 30  # Session results in MongoDB
    CACHE_EMBEDDINGS_ENABLED = False  # Disable embedding caching
    CACHE_TTL_TEAM_PATTERNS_HOURS = 1  # Team patterns in MongoDB

    # ===== Deduplication & Diversity =====
    # Balance: remove true duplicates but keep related results
    DUPLICATE_THRESHOLD = 0.90  # Only penalize near-identical results (was 0.85, too low)
    DIVERSITY_PENALTY = 0.08    # Gentle penalty instead of harsh (was 0.15, too aggressive)
    DIVERSITY_MIN_THRESHOLD = 0.75  # Only apply penalty if similarity >= 0.75

    # ===== Search Limits =====
    JIRA_SEARCH_LIMIT_BEFORE_RANKING = 50  # Fetch 50 for wider diversity before ranking
    API_RESULTS_LIMIT_DEFAULT = 10  # Return top 10 ranked results
    API_RESULTS_LIMIT_MAX = 20  # Allow user to request up to 20

    # ===== Analysis Configuration =====
    MAX_KEYWORDS = 5
    MIN_KEYWORD_LENGTH = 3
    RECENT_PATTERN_DAYS = 30

    # ===== API Configuration =====
    API_TIMEOUT_SECONDS = 120  # 2-minute timeout for async operations
    API_ASYNC_ENABLED = True  # Support background job processing
    API_MAX_CONCURRENT_JOBS = 10  # Max concurrent background searches

    @classmethod
    def validate(cls) -> bool:
        """Validate required configuration."""
        if not cls.JIRA_TOKEN:
            raise ValueError("Missing JIRA_TOKEN from global config")
        if not cls.OPENAI_API_KEY:
            raise ValueError("Missing AZURE_OPENAI_API_KEY from global config")
        return True

    @classmethod
    def redistribute_weights(cls, available_signals: list) -> dict:
        """
        Redistribute weights if some signals unavailable.
        
        If metadata, recency, or team_signal unavailable,
        redistribute their weight to semantic (70%) and field_match (30%).
        
        Args:
            available_signals: List of available signal names
            
        Returns:
            Redistributed and normalized weights dict
        """
        weights = cls.SCORING_WEIGHTS.copy()
        unavailable = set(weights.keys()) - set(available_signals)
        
        if not unavailable:
            return weights
        
        # Collect weight from unavailable signals
        unavailable_weight = sum(weights.get(s, 0) for s in unavailable)
        
        # Clear unavailable signals
        for signal in unavailable:
            weights[signal] = 0
        
        # Redistribute: 70% to semantic, 30% to field_match
        weights["semantic"] += unavailable_weight * 0.7
        weights["field_match"] += unavailable_weight * 0.3
        
        # Renormalize to sum to 1.0
        total = sum(weights.values())
        if total > 0:
            weights = {k: v / total for k, v in weights.items()}
        
        return weights


def get_config() -> JiraRCAConfig:
    """Get global config instance."""
    JiraRCAConfig.validate()
    return JiraRCAConfig

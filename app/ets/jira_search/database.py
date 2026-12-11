"""
MongoDB schemas and database management for JIRA RCA.
Collections: query_history, team_patterns, search_cache, embeddings_cache
"""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import certifi
from pymongo import MongoClient
from pymongo.database import Database

from .config import get_config


class JiraSearchDB:
    """MongoDB database manager for JIRA RCA search."""

    _instance: Optional["JiraSearchDB"] = None

    def __new__(cls) -> "JiraSearchDB":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        """Initialize MongoDB connection (singleton)."""
        if self._initialized:
            return

        config = get_config()
        self.client = MongoClient(
            config.MONGODB_URI,
            tlsCAFile=certifi.where()
        )
        self.db: Database = self.client[config.MONGODB_DB_JIRA]

        self._ensure_collections()
        self._ensure_indexes()
        self._initialized = True

    def _ensure_collections(self):
        """Create collections if they don't exist."""
        collections = self.db.list_collection_names()

        if "query_history" not in collections:
            self.db.create_collection("query_history")

        if "team_patterns" not in collections:
            self.db.create_collection("team_patterns")

        if "search_cache" not in collections:
            self.db.create_collection("search_cache")

        if "embeddings_cache" not in collections:
            self.db.create_collection("embeddings_cache")

    def _ensure_indexes(self):
        """Create required indexes for performance."""
        # query_history indexes
        self.db.query_history.create_index([("team_id", 1), ("timestamp", -1)])
        self.db.query_history.create_index([("team_id", 1), ("was_helpful", 1)])
        self.db.query_history.create_index([("defect_type", 1)])
        self.db.query_history.create_index([("timestamp", 1)], expireAfterSeconds=15768000)  # 6 months

        # team_patterns indexes
        self.db.team_patterns.create_index([("team_id", 1)])
        self.db.team_patterns.create_index([("expireAt", 1)], expireAfterSeconds=0)  # TTL index

        # search_cache indexes
        self.db.search_cache.create_index([("team_id", 1), ("query_id", 1)])
        self.db.search_cache.create_index([("expireAt", 1)], expireAfterSeconds=0)  # TTL

        # embeddings_cache indexes
        self.db.embeddings_cache.create_index([("text_hash", 1)])
        self.db.embeddings_cache.create_index([("expireAt", 1)], expireAfterSeconds=0)  # TTL

    def get_db(self) -> Database:
        """Get MongoDB database instance."""
        return self.db

    # ===== QUERY HISTORY =====

    def save_query(self, query_data: Dict[str, Any]) -> str:
        """
        Save RCA query to history.

        Args:
            query_data: Query metadata and results

        Returns:
            Inserted document ID
        """
        query_data["timestamp"] = datetime.utcnow()
        result = self.db.query_history.insert_one(query_data)
        return str(result.inserted_id)

    def save_query_feedback(self, query_id: str, feedback: Dict[str, Any]):
        """
        Add user feedback to query record.

        Args:
            query_id: Original query document ID
            feedback: User feedback (was_helpful, found_solution, notes)
        """
        from bson import ObjectId

        # Get original query to calculate resolution time
        query_doc = self.db.query_history.find_one({"_id": ObjectId(query_id)})
        feedback_timestamp = datetime.utcnow()
        
        # Compute resolution_time_hours: (feedback - query) / 3600
        resolution_time_hours = None
        if query_doc and "timestamp" in query_doc:
            delta_seconds = (feedback_timestamp - query_doc["timestamp"]).total_seconds()
            resolution_time_hours = delta_seconds / 3600.0

        self.db.query_history.update_one(
            {"_id": ObjectId(query_id)},
            {
                "$set": {
                    "was_helpful": feedback.get("was_helpful"),
                    "found_solution": feedback.get("found_solution"),
                    "notes": feedback.get("notes", ""),
                    "feedback_timestamp": feedback_timestamp,
                    "resolution_time_hours": resolution_time_hours,
                }
            },
        )

    # ===== TEAM PATTERNS =====

    def get_team_patterns(self, team_id: str) -> Optional[Dict[str, Any]]:
        """
        Get cached team patterns.

        Args:
            team_id: Team identifier

        Returns:
            Team patterns document or None
        """
        return self.db.team_patterns.find_one(
            {
                "team_id": team_id,
                "expireAt": {"$gte": datetime.utcnow()},
            }
        )

    def save_team_patterns(self, team_id: str, patterns: Dict[str, Any]):
        """
        Save or update team patterns (1-hour TTL).

        Args:
            team_id: Team identifier
            patterns: Pattern data (defect_types, components, success_rate, etc)
        """
        config = get_config()
        expire_at = datetime.utcnow() + timedelta(hours=config.CACHE_TTL_TEAM_PATTERNS_HOURS)

        self.db.team_patterns.update_one(
            {"team_id": team_id},
            {
                "$set": {
                    "team_id": team_id,
                    "last_updated": datetime.utcnow(),
                    "expireAt": expire_at,
                    **patterns,
                }
            },
            upsert=True,
        )

    # ===== SEARCH CACHE =====

    def cache_results(self, team_id: str, query_id: str, results: List[Dict], cache_minutes: int = None):
        """
        Cache search results (30-min TTL by default).

        Args:
            team_id: Team identifier
            query_id: Query identifier
            results: JIRA results to cache
            cache_minutes: Cache duration (from config if None)
        """
        config = get_config()
        if cache_minutes is None:
            cache_minutes = config.CACHE_TTL_RESULTS_MINUTES

        expire_at = datetime.utcnow() + timedelta(minutes=cache_minutes)

        self.db.search_cache.insert_one(
            {
                "team_id": team_id,
                "query_id": query_id,
                "results": results,
                "cached_at": datetime.utcnow(),
                "expireAt": expire_at,
            }
        )

    def get_cached_results(self, team_id: str, query_id: str) -> Optional[List[Dict]]:
        """
        Get cached results if available.

        Args:
            team_id: Team identifier
            query_id: Query identifier

        Returns:
            Cached results or None
        """
        doc = self.db.search_cache.find_one(
            {
                "team_id": team_id,
                "query_id": query_id,
                "expireAt": {"$gte": datetime.utcnow()},
            }
        )
        return doc.get("results") if doc else None

    # ===== EMBEDDINGS CACHE =====

    def cache_embedding(self, text_hash: str, embedding: List[float], cache_hours: int = None):
        """
        Cache embedding for reuse (if enabled in config).

        Args:
            text_hash: Hash of embedded text
            embedding: Embedding vector
            cache_hours: Cache duration (from config if None)
        """
        config = get_config()
        
        # Skip caching if disabled
        if not config.CACHE_EMBEDDINGS_ENABLED:
            return

        if cache_hours is None:
            cache_hours = 24  # Default if caching was enabled

        expire_at = datetime.utcnow() + timedelta(hours=cache_hours)

        self.db.embeddings_cache.update_one(
            {"text_hash": text_hash},
            {
                "$set": {
                    "embedding": embedding,
                    "cached_at": datetime.utcnow(),
                    "expireAt": expire_at,
                }
            },
            upsert=True,
        )

    def get_cached_embedding(self, text_hash: str) -> Optional[List[float]]:
        """
        Get cached embedding if available (and caching enabled).

        Args:
            text_hash: Hash of embedded text

        Returns:
            Embedding vector or None
        """
        config = get_config()
        
        # Skip lookup if caching disabled
        if not config.CACHE_EMBEDDINGS_ENABLED:
            return None

        doc = self.db.embeddings_cache.find_one(
            {
                "text_hash": text_hash,
                "expireAt": {"$gte": datetime.utcnow()},
            }
        )
        return doc.get("embedding") if doc else None

    # ===== AGGREGATIONS =====

    def compute_team_patterns(self, team_id: str, days: int = 30) -> Dict[str, Any]:
        """
        Compute team patterns from query_history.

        Args:
            team_id: Team identifier
            days: Look back period

        Returns:
            Pattern data (defect types, components, success rate, etc)
        """
        cutoff_date = datetime.utcnow() - timedelta(days=days)

        # Aggregate defect types and components
        pipeline = [
            {
                "$match": {
                    "team_id": team_id,
                    "timestamp": {"$gte": cutoff_date},
                }
            },
            {
                "$group": {
                    "_id": None,
                    "total_queries": {"$sum": 1},
                    "helpful_queries": {
                        "$sum": {"$cond": ["$was_helpful", 1, 0]}
                    },
                    "defect_types": {"$push": "$defect_type"},
                    "components": {"$push": "$component"},
                    "resolution_times": {
                        "$push": "$resolution_time_hours"
                    },
                }
            },
        ]

        result = list(self.db.query_history.aggregate(pipeline))

        if not result:
            return self._default_team_patterns()

        data = result[0]

        # Count frequencies
        from collections import Counter

        defect_types = Counter(data.get("defect_types", []))
        components = Counter(data.get("components", []))

        # Calculate metrics
        total = data.get("total_queries", 0)
        helpful = data.get("helpful_queries", 0)
        resolution_times = [t for t in data.get("resolution_times", []) if t > 0]

        return {
            "defect_types_30d": dict(defect_types),
            "components_30d": dict(components),
            "success_rate": helpful / total if total > 0 else 0.0,
            "avg_resolution_hours": sum(resolution_times) / len(resolution_times) if resolution_times else 0.0,
            "total_queries_30d": total,
            "helpful_queries_30d": helpful,
        }

    @staticmethod
    def _default_team_patterns() -> Dict[str, Any]:
        """Return default team patterns (no history)."""
        return {
            "defect_types_30d": {},
            "components_30d": {},
            "success_rate": 0.7,
            "avg_resolution_hours": 5.0,
            "total_queries_30d": 0,
            "helpful_queries_30d": 0,
        }


def get_db() -> JiraSearchDB:
    """Get singleton MongoDB manager instance."""
    return JiraSearchDB()

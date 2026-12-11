"""
qTest ingestion utilities.

Provides helper functions and constants for qTest integration,
following the same pattern as app.ets.qtest._utils.
"""

from app.config import Config

# Runtime values are loaded lazily via Config() to avoid import-time failures.
QTEST_URL = ""
QTEST_API_TOKEN = ""
QTEST_PROJECT_ID = ""
MONGO_CONN_STR = ""

# Default database and collections (can be overridden via config)
DB_NAME = "qtest_projects_v2"
PROJECTS_META_COLLECTION = "projects_meta"
MODULES_TREE_COLLECTION = "modules_tree"
TESTCASES_DETAIL_COLLECTION = "testcases_v2"


def _load_runtime_settings() -> dict:
    """Load qTest and Mongo settings from Config at runtime."""
    cfg = Config()
    return {
        "qtest_url": cfg.QTEST_URL,
        "qtest_api_token": cfg.QTEST_API_TOKEN,
        "qtest_project_id": cfg.QTEST_PROJECT_ID,
        "mongo_conn_str": cfg.AZURE_COSMOS_STRING,
    }


def get_qtest_headers() -> dict:
    """Get HTTP headers for qTest API requests."""
    runtime = _load_runtime_settings()
    return {
        "Authorization": f"Bearer {runtime['qtest_api_token']}",
        "Content-Type": "application/json",
    }


def validate_config() -> bool:
    """Validate that all required config values are present."""
    runtime = _load_runtime_settings()
    missing = []
    
    if not runtime["mongo_conn_str"]:
        missing.append("AZURE_COSMOS_STRING")
    if not runtime["qtest_url"]:
        missing.append("QTEST_URL")
    if not runtime["qtest_api_token"]:
        missing.append("QTEST_API_TOKEN")
    
    if missing:
        import logging
        logger = logging.getLogger(__name__)
        logger.error(f"Missing required configuration: {', '.join(missing)}")
        return False
    
    return True

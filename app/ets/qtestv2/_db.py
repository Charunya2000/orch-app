"""
MongoDB connection for qTest v2 service.
Queries pre-loaded test case documents instead of calling the qTest API directly.

Expected schema per document:
  { qtestId, name, pid, order, projectId, projectName, moduleId, moduleName,
    description, precondition, testSteps: [{id, description, expected, order}],
    type: "qtest-testcase", created_date, last_modified_date, ... }

DB / collection defaults — update these constants if your loader targets a
different database or collection name.
"""

import logging
from functools import lru_cache

from pymongo import MongoClient
from app.config import Config

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants — match whatever your data loader wrote to
# ---------------------------------------------------------------------------
DB_NAME = "qtest_projects"
COLLECTION_NAME = "testcases"


@lru_cache(maxsize=1)
def _get_client() -> MongoClient:
    config = Config()
    conn_str = config.AZURE_COSMOS_STRING
    client = MongoClient(conn_str)
    client.admin.command("ping")
    logger.info("MongoDB connected (qtestv2)")
    return client


def get_testcases_collection():
    """Return the qtest test-cases collection (lazy singleton)."""
    try:
        client = _get_client()
        collection = client[DB_NAME][COLLECTION_NAME]
        logger.debug(f"MongoDB {DB_NAME}.{COLLECTION_NAME} ready")
        return collection
    except Exception as e:
        logger.error(f"Failed to connect to {DB_NAME}.{COLLECTION_NAME}: {e}")
        raise


def ping() -> bool:
    """Return True if MongoDB is reachable."""
    try:
        _get_client().admin.command("ping")
        return True
    except Exception as e:
        logger.error(f"MongoDB ping failed: {e}")
        return False

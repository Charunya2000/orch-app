"""
qTest Ingestion Pipeline - Production Grade Implementation

This module provides a robust, configurable pipeline for syncing qTest project
data (projects, modules, test cases) into MongoDB with:
- Incremental sync support (delta updates based on last modified date)
- Full import with optional concurrency control
- Comprehensive error handling and logging
- Configurable MongoDB collections with distinctive naming
- Built-in index management for query performance
- Centralized configuration via app.config.Config
- FastAPI async endpoints for triggering and monitoring ingestion
"""

from .config import IngestionConfig, QTestCollections
from .ingestion import QTestIngestionEngine
from .models import SyncResult, ProjectMetadata
from .api import ingest_router
from .utils import (
    get_qtest_headers,
    validate_config,
    QTEST_URL,
    QTEST_API_TOKEN,
    MONGO_CONN_STR,
)

__all__ = [
    "IngestionConfig",
    "QTestCollections",
    "QTestIngestionEngine",
    "SyncResult",
    "ProjectMetadata",
    "ingest_router",
    "get_qtest_headers",
    "validate_config",
    "QTEST_URL",
    "QTEST_API_TOKEN",
    "MONGO_CONN_STR",
]

__version__ = "1.0.0"


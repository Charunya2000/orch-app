"""
Configuration for qTest Ingestion Pipeline

Uses app.config.Config for centralized configuration management (Azure keyvault / environment variables).
"""

from dataclasses import dataclass, field
from typing import Optional, Dict, Any

from app.config import Config


@dataclass
class QTestCollections:
    """
    MongoDB collection names for qTest data.
    
    These names are more distinctive than the prep version to avoid
    collisions and clearly indicate the data source and type.
    
    Attributes:
        projects_meta: Project metadata and sync history (summary per project)
        modules_tree: Module hierarchy and structure
        testcases_detail: Full test case details with steps and properties (v2)
    """
    projects_meta: str = "projects_meta"
    modules_tree: str = "modules_tree"
    testcases_detail: str = "testcases_v2"
    
    def to_dict(self) -> Dict[str, str]:
        """Return collection names as dictionary."""
        return {
            "projects_meta": self.projects_meta,
            "modules_tree": self.modules_tree,
            "testcases_detail": self.testcases_detail,
        }


@dataclass
class IngestionConfig:
    """
    Complete configuration for qTest ingestion.
    
    Attributes:
        mongo_conn_str: MongoDB connection string (Azure Cosmos)
        db_name: MongoDB database name
        qtest_url: qTest API base URL
        qtest_token: qTest API token/bearer token
        collections: Collection naming configuration
        request_timeout: HTTP request timeout in seconds
        batch_size: Batch size for API requests and DB inserts
        full_import_concurrency: Number of parallel workers for full imports
    """
    mongo_conn_str: str
    db_name: str
    qtest_url: str
    qtest_token: str
    collections: QTestCollections = field(default_factory=QTestCollections)
    request_timeout: int = 60
    batch_size: int = 200
    full_import_concurrency: int = 3
    
    def validate(self) -> None:
        """Validate all required configuration values."""
        missing = []
        
        if not self.mongo_conn_str:
            missing.append("mongo_conn_str")
        if not self.db_name:
            missing.append("db_name")
        if not self.qtest_url:
            missing.append("qtest_url")
        if not self.qtest_token:
            missing.append("qtest_token")
        
        if missing:
            raise ValueError(f"Missing required configuration: {', '.join(missing)}")
    
    @classmethod
    def from_global_config(cls, 
                          db_name: str = "qtest_projects_v2",
                          use_legacy_collections: bool = False) -> "IngestionConfig":
        """
        Create configuration from global app.config.Config.
        
        Args:
            db_name: MongoDB database name (default: qtest_projects_v2)
            use_legacy_collections: Use old collection names (projects, modules, testcases)
        
        Returns:
            IngestionConfig instance
        """
        collections = QTestCollections()
        if use_legacy_collections:
            collections = QTestCollections(
                projects_meta="projects",
                modules_tree="modules",
                testcases_detail="testcases",
            )

        # Load Config at runtime to avoid import-time side effects.
        global_config = Config()
        
        config = cls(
            mongo_conn_str=global_config.AZURE_COSMOS_STRING,
            db_name=db_name,
            qtest_url=global_config.QTEST_URL,
            qtest_token=global_config.QTEST_API_TOKEN,
            collections=collections,
            request_timeout=60,
            batch_size=200,
            full_import_concurrency=3,
        )
        
        return config


# Backward compatibility: Legacy collection names for migration
LEGACY_COLLECTIONS = QTestCollections(
    projects_meta="projects",
    modules_tree="modules",
    testcases_detail="testcases",
)

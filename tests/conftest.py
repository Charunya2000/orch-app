"""
Pytest configuration and shared fixtures for all tests.
"""
import os
import sys
from typing import Dict, Generator
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient

# Add project root to path
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)


# ============================================================================
# Configuration Fixtures
# ============================================================================


@pytest.fixture
def mock_config():
    """Mock configuration object"""
    config = Mock()
    config.AZURE_COSMOS_STRING = "mongodb://localhost:27017/"
    config.AZURE_OPENAI_ENDPOINT = "https://test.openai.azure.com"
    config.AZURE_OPENAI_API_KEY = "test-api-key"
    config.AZURE_OPENAI_API_VERSION = "2024-02-15"
    config.DEPLOYMENT_NAME_GEN = "gpt-4o"
    config.CONFLUENCE_TOKEN = "test-confluence-token"
    return config


@pytest.fixture
def test_db_name():
    """Test database name"""
    return "test_envtracker"


# ============================================================================
# MongoDB Fixtures
# ============================================================================


@pytest.fixture
def mock_mongo_client():
    """Mock MongoDB client"""
    mock_client = MagicMock(spec=MongoClient)
    mock_db = MagicMock()
    mock_client.__getitem__.return_value = mock_db
    mock_client.admin.command.return_value = {"ok": 1}
    return mock_client


@pytest.fixture
def mock_collection():
    """Mock MongoDB collection"""
    collection = MagicMock()
    collection.find_one.return_value = None
    collection.find.return_value = []
    collection.insert_one.return_value = Mock(inserted_id="test_id_123")
    collection.insert_many.return_value = Mock(inserted_ids=["id1", "id2"])
    collection.update_one.return_value = Mock(matched_count=1, modified_count=1)
    collection.update_many.return_value = Mock(matched_count=5, modified_count=5)
    collection.delete_one.return_value = Mock(deleted_count=1)
    collection.delete_many.return_value = Mock(deleted_count=5)
    collection.count_documents.return_value = 10
    collection.distinct.return_value = ["MA", "CO", "NW"]
    collection.list_indexes.return_value = []
    return collection


@pytest.fixture
def sample_release_data():
    """Sample release data for testing"""
    return [
        {
            "source": "vve_v1",
            "region": "MA",
            "environment": "PROD",
            "release_date": "2026-03-15",
            "version": "VVE GR 5.1",
            "status": "SCHEDULED",
            "scope": "Documentation/Images",
        },
        {
            "source": "epic_v1",
            "region": "CO",
            "environment": "TST",
            "release_date": "2026-04-20",
            "version": "EPIC 2024.1",
            "status": "Pending",
            "scope": "System upgrade",
        },
    ]


# ============================================================================
# FastAPI Fixtures
# ============================================================================


@pytest.fixture
def test_client():
    """FastAPI test client"""
    from app._appcourse import create_app

    app = create_app()
    with TestClient(app) as client:
        yield client


@pytest.fixture
def mock_llm_response():
    """Mock LLM response"""
    response = Mock()
    response.content = "This is a test response from the LLM."
    return response


# ============================================================================
# File and Path Fixtures
# ============================================================================


@pytest.fixture
def temp_excel_file(tmp_path):
    """Create a temporary Excel file for testing"""
    import pandas as pd

    excel_path = tmp_path / "test_data.xlsx"
    df = pd.DataFrame(
        {
            "Region": ["MA", "CO", "NW"],
            "Environment": ["PROD", "TST", "POC"],
            "Release Date": ["2026-01-15", "2026-02-20", "2026-03-25"],
        }
    )
    df.to_excel(excel_path, index=False)
    return str(excel_path)


@pytest.fixture
def temp_json_file(tmp_path):
    """Create a temporary JSON file for testing"""
    import json

    json_path = tmp_path / "test_data.json"
    data = {"releases": [{"region": "MA", "date": "2026-01-15"}]}
    with open(json_path, "w") as f:
        json.dump(data, f)
    return str(json_path)


# ============================================================================
# Cleanup Fixtures
# ============================================================================


@pytest.fixture(autouse=True)
def reset_singletons():
    """Reset singleton instances between tests"""
    # Clear lru_cache for MongoDB singleton
    from app.envstracker.api import get_mongo

    get_mongo.cache_clear()

    yield

    # Clear again after test
    get_mongo.cache_clear()

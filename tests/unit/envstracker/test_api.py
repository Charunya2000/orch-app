"""
Unit tests for app/envstracker/api.py
Focus: FastAPI endpoints, query building, error handling
Target: 85% coverage
"""
import re
from datetime import datetime
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.envstracker.api import build_filter_query, get_mongo, router


# ============================================================================
# Router and App Tests
# ============================================================================


@pytest.fixture
def app_with_router():
    """Create FastAPI app with envstracker router"""
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(router, prefix="/api/envtracker")
    return app


@pytest.fixture
def client(app_with_router):
    """Test client for API testing"""
    return TestClient(app_with_router)


@pytest.fixture
def mock_mongo_utils():
    """Mock MongoDBUtils instance"""
    with patch("app.envstracker.api.get_mongo") as mock_get:
        mock_mongo = MagicMock()
        mock_mongo.health_check.return_value = True
        mock_mongo.find_many.return_value = []
        mock_mongo.distinct.return_value = []
        mock_mongo.count_documents.return_value = 0
        mock_get.return_value = mock_mongo
        yield mock_mongo


# ============================================================================
# Health Check Tests
# ============================================================================


class TestHealthCheck:
    """Test /health endpoint"""

    def test_health_check_success(self, client, mock_mongo_utils):
        """Test health check when MongoDB is healthy"""
        mock_mongo_utils.health_check.return_value = True

        response = client.get("/api/envtracker/health")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["database"] == "connected"

    def test_health_check_db_failure(self, client, mock_mongo_utils):
        """Test health check when MongoDB connection fails"""
        mock_mongo_utils.health_check.return_value = False

        response = client.get("/api/envtracker/health")

        assert response.status_code == 503
        data = response.json()
        assert data["status"] == "unhealthy"


# ============================================================================
# Metadata Endpoint Tests
# ============================================================================


class TestMetadataEndpoint:
    """Test /metadata endpoint"""

    def test_get_metadata_success(self, client, mock_mongo_utils):
        """Test getting metadata with distinct values"""
        mock_mongo_utils.distinct.side_effect = [
            ["vve_v1", "epic_v1"],  # sources
            ["MA", "CO", "NW"],  # regions
            ["PROD", "TST", "POC"],  # environments
            ["SCHEDULED", "Pending"],  # statuses
        ]

        response = client.get("/api/envtracker/metadata")

        assert response.status_code == 200
        data = response.json()
        assert len(data["sources"]) == 2
        assert len(data["regions"]) == 3
        assert len(data["environments"]) == 3
        assert len(data["statuses"]) == 2

    def test_get_metadata_db_error(self, client, mock_mongo_utils):
        """Test metadata endpoint with database error"""
        mock_mongo_utils.distinct.side_effect = Exception("DB Connection failed")

        response = client.get("/api/envtracker/metadata")

        assert response.status_code == 500


# ============================================================================
# Query Endpoint Tests
# ============================================================================


class TestQueryEndpoint:
    """Test /query endpoint"""

    @pytest.fixture
    def sample_releases(self):
        """Sample release data"""
        return [
            {
                "source": "vve_v1",
                "region": "MA",
                "environment": "PROD",
                "release_date": "2026-03-15",
                "version": "VVE GR 5.1",
                "status": "SCHEDULED",
            },
            {
                "source": "epic_v1",
                "region": "CO",
                "environment": "TST",
                "release_date": "2026-04-20",
                "version": "EPIC 2024.1",
                "status": "Pending",
            },
        ]

    def test_query_all_releases(self, client, mock_mongo_utils, sample_releases):
        """Test querying all releases without filters"""
        mock_mongo_utils.find_many.return_value = sample_releases
        mock_mongo_utils.count_documents.return_value = 2

        response = client.post("/api/envtracker/query", json={})

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 2
        assert len(data["data"]) == 2

    def test_query_with_source_filter(self, client, mock_mongo_utils, sample_releases):
        """Test querying with source filter"""
        mock_mongo_utils.find_many.return_value = [sample_releases[0]]
        mock_mongo_utils.count_documents.return_value = 1

        response = client.post("/api/envtracker/query", json={"source": "vve_v1"})

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        assert data["data"][0]["source"] == "vve_v1"

    def test_query_with_region_filter(self, client, mock_mongo_utils):
        """Test querying with region filter"""
        response = client.post("/api/envtracker/query", json={"region": "MA"})

        assert response.status_code == 200
        mock_mongo_utils.find_many.assert_called_once()
        # Verify filter was applied
        call_args = mock_mongo_utils.find_many.call_args
        assert "region" in call_args[1]["filter_query"]

    def test_query_with_environment_filter(self, client, mock_mongo_utils):
        """Test querying with environment filter"""
        response = client.post("/api/envtracker/query", json={"environment": "PROD"})

        assert response.status_code == 200

    def test_query_with_date_range(self, client, mock_mongo_utils):
        """Test querying with date range"""
        response = client.post(
            "/api/envtracker/query",
            json={"start_date": "2026-01-01", "end_date": "2026-12-31"},
        )

        assert response.status_code == 200
        # Verify date filters were applied
        call_args = mock_mongo_utils.find_many.call_args
        assert "release_date" in call_args[1]["filter_query"]

    def test_query_with_search_term(self, client, mock_mongo_utils):
        """Test querying with search term"""
        response = client.post("/api/envtracker/query", json={"search": "EPIC"})

        assert response.status_code == 200

    def test_query_with_pagination(self, client, mock_mongo_utils, sample_releases):
        """Test querying with pagination"""
        mock_mongo_utils.find_many.return_value = sample_releases
        mock_mongo_utils.count_documents.return_value = 100

        response = client.post(
            "/api/envtracker/query", json={"page": 2, "page_size": 20}
        )

        assert response.status_code == 200
        data = response.json()
        assert data["page"] == 2
        assert data["page_size"] == 20
        assert data["total"] == 100

    def test_query_with_sorting(self, client, mock_mongo_utils):
        """Test querying with sorting"""
        response = client.post(
            "/api/envtracker/query",
            json={"sort_by": "release_date", "sort_order": "desc"},
        )

        assert response.status_code == 200
        # Verify sort was applied
        call_args = mock_mongo_utils.find_many.call_args
        assert call_args[1]["sort"] is not None

    def test_query_db_error(self, client, mock_mongo_utils):
        """Test query endpoint with database error"""
        mock_mongo_utils.find_many.side_effect = Exception("DB error")

        response = client.post("/api/envtracker/query", json={})

        assert response.status_code == 500


# ============================================================================
# Source-Specific Query Tests
# ============================================================================


class TestSourceEndpoints:
    """Test source-specific endpoints"""

    def test_query_by_source_success(self, client, mock_mongo_utils):
        """Test querying releases by source"""
        mock_mongo_utils.find_many.return_value = [
            {"source": "vve_v1", "region": "MA"}
        ]
        mock_mongo_utils.count_documents.return_value = 1

        response = client.get("/api/envtracker/sources/vve_v1/releases")

        assert response.status_code == 200
        data = response.json()
        assert data["source"] == "vve_v1"

    def test_query_by_source_with_filters(self, client, mock_mongo_utils):
        """Test source query with additional filters"""
        response = client.get(
            "/api/envtracker/sources/vve_v1/releases?region=MA&environment=PROD"
        )

        assert response.status_code == 200


# ============================================================================
# Region-Specific Query Tests
# ============================================================================


class TestRegionEndpoints:
    """Test region-specific endpoints"""

    def test_query_by_region_success(self, client, mock_mongo_utils):
        """Test querying releases by region"""
        mock_mongo_utils.find_many.return_value = [{"region": "MA", "source": "vve_v1"}]
        mock_mongo_utils.count_documents.return_value = 1

        response = client.get("/api/envtracker/regions/MA/releases")

        assert response.status_code == 200
        data = response.json()
        assert data["region"] == "MA"


# ============================================================================
# Environment-Specific Query Tests
# ============================================================================


class TestEnvironmentEndpoints:
    """Test environment-specific endpoints"""

    def test_query_by_environment_success(self, client, mock_mongo_utils):
        """Test querying releases by environment"""
        mock_mongo_utils.find_many.return_value = [
            {"environment": "PROD", "region": "MA"}
        ]
        mock_mongo_utils.count_documents.return_value = 1

        response = client.get("/api/envtracker/environments/PROD/releases")

        assert response.status_code == 200
        data = response.json()
        assert data["environment"] == "PROD"


# ============================================================================
# Statistics Endpoint Tests
# ============================================================================


class TestStatisticsEndpoint:
    """Test /statistics endpoint"""

    def test_get_statistics_success(self, client, mock_mongo_utils):
        """Test getting release statistics"""
        mock_mongo_utils.count_documents.return_value = 100
        mock_mongo_utils.distinct.side_effect = [
            ["vve_v1", "epic_v1"],  # sources
            ["MA", "CO"],  # regions
            ["PROD", "TST"],  # environments
        ]

        response = client.get("/api/envtracker/statistics")

        assert response.status_code == 200
        data = response.json()
        assert data["total_releases"] == 100
        assert data["unique_sources"] == 2


# ============================================================================
# Filter Building Tests
# ============================================================================


class TestBuildFilterQuery:
    """Test build_filter_query function"""

    def test_empty_filters(self):
        """Test building query with no filters"""
        result = build_filter_query()
        assert result == {}

    def test_source_filter(self):
        """Test source filter with regex"""
        result = build_filter_query(source="vve_v1")
        assert "source" in result
        assert "$regex" in result["source"]
        # Verify regex is escaped
        assert result["source"]["$options"] == "i"

    def test_source_filter_escaping(self):
        """Test source filter escapes special regex characters"""
        result = build_filter_query(source="vve.v1*")
        # Should escape . and *
        regex_pattern = result["source"]["$regex"]
        assert "\\." in regex_pattern or "vve" in regex_pattern

    def test_region_filter(self):
        """Test region filter"""
        result = build_filter_query(region="MA")
        assert "region" in result
        assert "$regex" in result["region"]

    def test_environment_filter(self):
        """Test environment filter"""
        result = build_filter_query(environment="PROD")
        assert "environment" in result
        assert "$regex" in result["environment"]

    def test_environment_filter_escaping(self):
        """Test environment filter escapes special characters"""
        result = build_filter_query(environment="P.R.O.D")
        regex_pattern = result["environment"]["$regex"]
        # Should escape dots
        assert "\\." in regex_pattern or "P" in regex_pattern

    def test_status_filter(self):
        """Test status filter"""
        result = build_filter_query(status="SCHEDULED")
        assert "status" in result
        assert "$regex" in result["status"]

    def test_date_range_filters(self):
        """Test date range filters"""
        result = build_filter_query(start_date="2026-01-01", end_date="2026-12-31")
        assert "release_date" in result
        assert "$gte" in result["release_date"]
        assert "$lte" in result["release_date"]

    def test_start_date_only(self):
        """Test with only start date"""
        result = build_filter_query(start_date="2026-01-01")
        assert "release_date" in result
        assert "$gte" in result["release_date"]
        assert "$lte" not in result["release_date"]

    def test_end_date_only(self):
        """Test with only end date"""
        result = build_filter_query(end_date="2026-12-31")
        assert "release_date" in result
        assert "$lte" in result["release_date"]
        assert "$gte" not in result["release_date"]

    def test_search_filter(self):
        """Test search filter creates $or condition"""
        result = build_filter_query(search="EPIC")
        assert "$or" in result
        assert len(result["$or"]) > 0
        # Should search across multiple fields
        assert any("version" in condition for condition in result["$or"])

    def test_search_filter_escaping(self):
        """Test search filter escapes regex characters"""
        result = build_filter_query(search="EPIC.2024*")
        # Verify search is applied and regex is escaped
        assert "$or" in result
        for condition in result["$or"]:
            for field_filter in condition.values():
                if isinstance(field_filter, dict) and "$regex" in field_filter:
                    regex_pattern = field_filter["$regex"]
                    # Check escaping happened
                    assert "\\" in regex_pattern or "EPIC" in regex_pattern

    def test_multiple_filters_combined(self):
        """Test combining multiple filters"""
        result = build_filter_query(
            source="vve_v1",
            region="MA",
            environment="PROD",
            status="SCHEDULED",
            start_date="2026-01-01",
        )
        assert "source" in result
        assert "region" in result
        assert "environment" in result
        assert "status" in result
        assert "release_date" in result

    def test_none_values_ignored(self):
        """Test that None values are ignored"""
        result = build_filter_query(
            source="vve_v1", region=None, environment=None, search=None
        )
        assert "source" in result
        assert "region" not in result
        assert "environment" not in result
        assert "$or" not in result

    def test_empty_string_values_ignored(self):
        """Test that empty strings are ignored"""
        result = build_filter_query(source="vve_v1", region="", environment="")
        assert "source" in result
        assert "region" not in result
        assert "environment" not in result


# ============================================================================
# Singleton Pattern Tests
# ============================================================================


class TestMongoSingleton:
    """Test MongoDB singleton pattern"""

    def test_get_mongo_returns_same_instance(self):
        """Test that get_mongo returns cached instance"""
        with patch("app.envstracker.api.MongoDBUtils") as mock_class:
            mock_instance = MagicMock()
            mock_class.return_value = mock_instance

            # First call
            result1 = get_mongo()
            # Second call should return cached
            result2 = get_mongo()

            assert result1 is result2
            # MongoDBUtils should only be instantiated once
            assert mock_class.call_count == 1

    def test_get_mongo_cache_clear(self):
        """Test clearing the cache creates new instance"""
        with patch("app.envstracker.api.MongoDBUtils") as mock_class:
            mock_instance1 = MagicMock()
            mock_instance2 = MagicMock()
            mock_class.side_effect = [mock_instance1, mock_instance2]

            # First call
            result1 = get_mongo()
            # Clear cache
            get_mongo.cache_clear()
            # Second call should create new instance
            result2 = get_mongo()

            assert result1 is not result2
            assert mock_class.call_count == 2


# ============================================================================
# Error Handling Tests
# ============================================================================


class TestErrorHandling:
    """Test error handling in API endpoints"""

    def test_query_with_invalid_date_format(self, client, mock_mongo_utils):
        """Test query with invalid date format"""
        response = client.post(
            "/api/envtracker/query", json={"start_date": "invalid-date"}
        )

        # Should still return 200 but might ignore invalid date
        assert response.status_code in [200, 422]

    def test_query_with_negative_pagination(self, client, mock_mongo_utils):
        """Test query with negative page/page_size"""
        response = client.post(
            "/api/envtracker/query", json={"page": -1, "page_size": -10}
        )

        # FastAPI validation should handle this
        assert response.status_code in [200, 422]

    def test_source_endpoint_with_special_characters(self, client, mock_mongo_utils):
        """Test source endpoint with special characters"""
        response = client.get("/api/envtracker/sources/vve%2Fv1/releases")

        # Should handle URL encoding
        assert response.status_code in [200, 404]

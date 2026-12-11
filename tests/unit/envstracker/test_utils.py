"""
Unit tests for app/envstracker/utils.py
Focus: MongoDBUtils, GeneralUtils, ConfluenceUtils
Target: 85% coverage
"""
import os
from datetime import datetime
from unittest.mock import MagicMock, Mock, patch

import pytest
from pymongo.errors import ConnectionFailure, DuplicateKeyError

from app.envstracker.utils import MongoDBUtils, GeneralUtils


# ============================================================================
# MongoDBUtils Tests (Priority: P0)
# ============================================================================


class TestMongoDBUtilsConnection:
    """Test MongoDB connection handling"""

    @patch("app.envstracker.utils.MongoClient")
    def test_init_with_connection_string(self, mock_client_class, mock_config):
        """Test initialization with explicit connection string"""
        with patch("app.envstracker.utils.global_config", mock_config):
            mongo = MongoDBUtils(
                db_name="test_db", connection_string="mongodb://localhost:27017"
            )

            assert mongo.db_name == "test_db"
            assert mongo.connection_string == "mongodb://localhost:27017"
            mock_client_class.assert_called_once()

    @patch("app.envstracker.utils.MongoClient")
    def test_init_from_config(self, mock_client_class, mock_config):
        """Test initialization using config"""
        with patch("app.envstracker.utils.global_config", mock_config):
            mongo = MongoDBUtils(db_name="test_db")

            assert mongo.db_name == "test_db"
            assert mongo.connection_string == mock_config.AZURE_COSMOS_STRING

    @patch("app.envstracker.utils.MongoClient")
    def test_connection_success(self, mock_client_class, mock_config):
        """Test successful MongoDB connection"""
        mock_client = MagicMock()
        mock_client.admin.command.return_value = {"ok": 1}
        mock_client_class.return_value = mock_client

        with patch("app.envstracker.utils.global_config", mock_config):
            mongo = MongoDBUtils()

            assert mongo.client is not None
            assert mongo.db is not None
            mock_client.admin.command.assert_called_with("ping")

    @patch("app.envstracker.utils.MongoClient")
    def test_connection_failure(self, mock_client_class, mock_config):
        """Test connection failure handling"""
        mock_client_class.side_effect = ConnectionFailure("Connection failed")

        with patch("app.envstracker.utils.global_config", mock_config):
            mongo = MongoDBUtils()

            assert mongo.client is None

    def test_no_connection_string_warning(self, mock_config):
        """Test warning when no connection string provided"""
        mock_config.AZURE_COSMOS_STRING = None

        with patch("app.envstracker.utils.global_config", mock_config):
            mongo = MongoDBUtils()

            assert mongo.connection_string is None
            assert mongo.client is None


class TestMongoDBUtilsBasicOperations:
    """Test basic MongoDB operations"""

    @pytest.fixture
    def mongo_instance(self, mock_mongo_client, mock_config):
        """Create MongoDB instance with mocked client"""
        with patch("app.envstracker.utils.MongoClient", return_value=mock_mongo_client):
            with patch("app.envstracker.utils.global_config", mock_config):
                mongo = MongoDBUtils()
                return mongo

    def test_get_database(self, mongo_instance):
        """Test get_database method"""
        db = mongo_instance.get_database()
        assert db is not None

    def test_get_database_not_connected(self):
        """Test get_database when not connected"""
        mongo = MongoDBUtils.__new__(MongoDBUtils)
        mongo.db = None

        with pytest.raises(Exception, match="Database not connected"):
            mongo.get_database()

    def test_get_collection(self, mongo_instance):
        """Test get_collection method"""
        collection = mongo_instance.get_collection("test_collection")
        assert collection is not None

    def test_get_collection_not_connected(self):
        """Test get_collection when not connected"""
        mongo = MongoDBUtils.__new__(MongoDBUtils)
        mongo.db = None

        with pytest.raises(Exception, match="Database not connected"):
            mongo.get_collection("test_collection")

    def test_close_connection(self, mongo_instance):
        """Test closing MongoDB connection"""
        mongo_instance.close()
        mongo_instance.client.close.assert_called_once()

    def test_health_check_success(self, mongo_instance):
        """Test health check when connection is healthy"""
        mongo_instance.client.admin.command.return_value = {"ok": 1}

        result = mongo_instance.health_check()
        assert result is True

    def test_health_check_failure(self, mongo_instance):
        """Test health check when connection fails"""
        mongo_instance.client.admin.command.side_effect = Exception("Connection lost")

        result = mongo_instance.health_check()
        assert result is False


class TestMongoDBUtilsInsertOperations:
    """Test MongoDB insert operations"""

    @pytest.fixture
    def mongo_with_collection(self, mongo_instance, mock_collection):
        """MongoDB instance with mocked collection"""
        mongo_instance.db.__getitem__.return_value = mock_collection
        return mongo_instance, mock_collection

    def test_insert_one_success(self, mongo_with_collection):
        """Test inserting single document"""
        mongo, mock_coll = mongo_with_collection
        doc = {"region": "MA", "status": "active"}

        result = mongo.insert_one("test_collection", doc)

        assert result == "test_id_123"
        mock_coll.insert_one.assert_called_once()
        # Verify timestamps were added
        assert "created_at" in mock_coll.insert_one.call_args[0][0]
        assert "updated_at" in mock_coll.insert_one.call_args[0][0]

    def test_insert_one_duplicate_key(self, mongo_with_collection):
        """Test insert with duplicate key error"""
        mongo, mock_coll = mongo_with_collection
        mock_coll.insert_one.side_effect = DuplicateKeyError("Duplicate key")

        result = mongo.insert_one("test_collection", {"_id": "duplicate"})

        assert result is None

    def test_insert_many_success(self, mongo_with_collection):
        """Test inserting multiple documents"""
        mongo, mock_coll = mongo_with_collection
        docs = [{"region": "MA"}, {"region": "CO"}]

        result = mongo.insert_many("test_collection", docs)

        assert len(result) == 2
        mock_coll.insert_many.assert_called_once()

    def test_insert_many_empty_list(self, mongo_with_collection):
        """Test inserting empty list"""
        mongo, mock_coll = mongo_with_collection

        result = mongo.insert_many("test_collection", [])

        assert result == []
        mock_coll.insert_many.assert_not_called()


class TestMongoDBUtilsReadOperations:
    """Test MongoDB read operations"""

    @pytest.fixture
    def mongo_with_collection(self, mongo_instance, mock_collection):
        """MongoDB instance with mocked collection"""
        mongo_instance.db.__getitem__.return_value = mock_collection
        return mongo_instance, mock_collection

    def test_find_one_found(self, mongo_with_collection):
        """Test finding a single document"""
        mongo, mock_coll = mongo_with_collection
        mock_coll.find_one.return_value = {"region": "MA", "status": "active"}

        result = mongo.find_one("test_collection", {"region": "MA"})

        assert result["region"] == "MA"
        mock_coll.find_one.assert_called_once()

    def test_find_one_not_found(self, mongo_with_collection):
        """Test finding document that doesn't exist"""
        mongo, mock_coll = mongo_with_collection
        mock_coll.find_one.return_value = None

        result = mongo.find_one("test_collection", {"region": "XX"})

        assert result is None

    def test_find_many_with_filters(self, mongo_with_collection):
        """Test finding multiple documents with filters"""
        mongo, mock_coll = mongo_with_collection
        mock_cursor = MagicMock()
        mock_cursor.sort.return_value = mock_cursor
        mock_cursor.skip.return_value = mock_cursor
        mock_cursor.limit.return_value = mock_cursor
        mock_cursor.__iter__.return_value = iter([{"region": "MA"}, {"region": "CO"}])
        mock_coll.find.return_value = mock_cursor

        result = mongo.find_many(
            "test_collection",
            filter_query={"status": "active"},
            sort=[("region", 1)],
            limit=10,
            skip=0,
        )

        assert len(result) == 2
        mock_coll.find.assert_called_once()

    def test_count_documents(self, mongo_with_collection):
        """Test counting documents"""
        mongo, mock_coll = mongo_with_collection
        mock_coll.count_documents.return_value = 42

        result = mongo.count_documents("test_collection", {"status": "active"})

        assert result == 42

    def test_distinct_values(self, mongo_with_collection):
        """Test getting distinct values"""
        mongo, mock_coll = mongo_with_collection
        mock_coll.distinct.return_value = ["MA", "CO", "NW"]

        result = mongo.distinct("test_collection", "region")

        assert len(result) == 3
        assert "MA" in result


class TestMongoDBUtilsUpdateOperations:
    """Test MongoDB update operations"""

    @pytest.fixture
    def mongo_with_collection(self, mongo_instance, mock_collection):
        mongo_instance.db.__getitem__.return_value = mock_collection
        return mongo_instance, mock_collection

    def test_update_one_success(self, mongo_with_collection):
        """Test updating single document"""
        mongo, mock_coll = mongo_with_collection

        result = mongo.update_one(
            "test_collection", {"region": "MA"}, {"status": "updated"}
        )

        assert result is True
        mock_coll.update_one.assert_called_once()

    def test_update_one_with_upsert(self, mongo_with_collection):
        """Test update with upsert option"""
        mongo, mock_coll = mongo_with_collection
        mock_coll.update_one.return_value = Mock(
            matched_count=0, modified_count=0, upserted_id="new_id_123"
        )

        result = mongo.update_one(
            "test_collection", {"region": "XX"}, {"status": "new"}, upsert=True
        )

        assert result is True

    def test_update_many_success(self, mongo_with_collection):
        """Test updating multiple documents"""
        mongo, mock_coll = mongo_with_collection
        mock_coll.update_many.return_value = Mock(matched_count=5, modified_count=5)

        result = mongo.update_many(
            "test_collection", {"status": "old"}, {"status": "updated"}
        )

        assert result == 5


class TestMongoDBUtilsDeleteOperations:
    """Test MongoDB delete operations"""

    @pytest.fixture
    def mongo_with_collection(self, mongo_instance, mock_collection):
        mongo_instance.db.__getitem__.return_value = mock_collection
        return mongo_instance, mock_collection

    def test_delete_one_success(self, mongo_with_collection):
        """Test deleting single document"""
        mongo, mock_coll = mongo_with_collection

        result = mongo.delete_one("test_collection", {"region": "MA"})

        assert result is True

    def test_delete_one_not_found(self, mongo_with_collection):
        """Test deleting non-existent document"""
        mongo, mock_coll = mongo_with_collection
        mock_coll.delete_one.return_value = Mock(deleted_count=0)

        result = mongo.delete_one("test_collection", {"region": "XX"})

        assert result is False

    def test_delete_many_success(self, mongo_with_collection):
        """Test deleting multiple documents"""
        mongo, mock_coll = mongo_with_collection
        mock_coll.delete_many.return_value = Mock(deleted_count=5)

        result = mongo.delete_many("test_collection", {"status": "old"})

        assert result == 5


class TestMongoDBUtilsCollectionOperations:
    """Test collection-level operations"""

    @pytest.fixture
    def mongo_with_db(self, mongo_instance):
        mock_db = MagicMock()
        mock_db.list_collection_names.return_value = ["coll1", "coll2", "coll3"]
        mongo_instance.db = mock_db
        return mongo_instance, mock_db

    def test_collection_exists_true(self, mongo_with_db):
        """Test checking if collection exists"""
        mongo, mock_db = mongo_with_db

        result = mongo.collection_exists("coll1")

        assert result is True

    def test_collection_exists_false(self, mongo_with_db):
        """Test checking non-existent collection"""
        mongo, mock_db = mongo_with_db

        result = mongo.collection_exists("non_existent")

        assert result is False


# ============================================================================
# GeneralUtils Tests
# ============================================================================


class TestGeneralUtils:
    """Test GeneralUtils class"""

    @pytest.fixture
    def general_utils(self, mock_config):
        with patch("app.envstracker.utils.global_config", mock_config):
            return GeneralUtils()

    @patch("app.envstracker.utils.AzureChatOpenAI")
    def test_get_llm_client_success(self, mock_llm_class, general_utils):
        """Test LLM client initialization"""
        llm = general_utils.get_llm_client(max_tokens=2000, temperature=0.5)

        assert llm is not None
        mock_llm_class.assert_called_once()

    def test_get_llm_client_no_credentials(self, mock_config):
        """Test LLM client with missing credentials"""
        mock_config.AZURE_OPENAI_API_KEY = None

        with patch("app.envstracker.utils.global_config", mock_config):
            utils = GeneralUtils()
            llm = utils.get_llm_client()

        assert llm is None

    def test_save_to_json(self, general_utils, tmp_path):
        """Test saving data to JSON file"""
        data = {"test": "data", "count": 42}

        with patch("app.envstracker.utils.os.path.dirname", return_value=str(tmp_path)):
            output_path = general_utils.save_to_json(
                data, "test.json", output_dir="test_output"
            )

        assert os.path.exists(output_path)

    @patch("pandas.read_excel")
    def test_read_excel(self, mock_read_excel, general_utils):
        """Test reading Excel file"""
        import pandas as pd

        mock_df = pd.DataFrame({"col1": [1, 2, 3]})
        mock_read_excel.return_value = mock_df

        df = general_utils.read_excel("test.xlsx")

        assert len(df) == 3
        mock_read_excel.assert_called_once()

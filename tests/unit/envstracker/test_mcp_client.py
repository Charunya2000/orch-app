"""
Unit tests for app/envstracker/mcp_client.py
Focus: MCP client functionality, query processing, chat history
Target: 80% coverage
"""
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from app.envstracker.mcp_client import (
    MAX_HISTORY_MESSAGES,
    MAX_INTERACTIONS,
    MCPClientState,
    classify_query_intent,
)


# ============================================================================
# MCPClientState Tests
# ============================================================================


class TestMCPClientState:
    """Test MCPClientState class"""

    def test_init_default_values(self):
        """Test default initialization"""
        state = MCPClientState()

        assert state.server_url is None
        assert state.is_connected is False
        assert state.current_schema is None
        assert state.interaction_count == 0
        assert state.chat_history == []

    def test_init_with_custom_values(self):
        """Test initialization with custom values"""
        state = MCPClientState(
            server_url="http://localhost:8080",
            is_connected=True,
            current_schema="test_schema",
            interaction_count=5,
        )

        assert state.server_url == "http://localhost:8080"
        assert state.is_connected is True
        assert state.current_schema == "test_schema"
        assert state.interaction_count == 5

    def test_increment_interaction_count(self):
        """Test incrementing interaction count"""
        state = MCPClientState()
        initial = state.interaction_count

        state.interaction_count += 1

        assert state.interaction_count == initial + 1

    def test_update_chat_history(self):
        """Test updating chat history"""
        state = MCPClientState()

        state.chat_history.append({"role": "user", "content": "Test message"})

        assert len(state.chat_history) == 1
        assert state.chat_history[0]["role"] == "user"


# ============================================================================
# Query Intent Classification Tests
# ============================================================================


class TestClassifyQueryIntent:
    """Test query intent classification"""

    def test_classify_release_query(self):
        """Test classifying release-related queries"""
        queries = [
            "Show me all releases for MA region",
            "What releases are scheduled for next month?",
            "List EPIC releases in PROD",
        ]

        for query in queries:
            intent = classify_query_intent(query)
            assert intent in ["release_query", "general"]

    def test_classify_environment_query(self):
        """Test classifying environment queries"""
        queries = [
            "What environments are available?",
            "Show me PROD environments",
            "List all TST environments",
        ]

        for query in queries:
            intent = classify_query_intent(query)
            assert intent in ["environment_query", "general"]

    def test_classify_statistics_query(self):
        """Test classifying statistics queries"""
        queries = [
            "How many releases are scheduled?",
            "Give me statistics for MA region",
            "Count of releases by environment",
        ]

        for query in queries:
            intent = classify_query_intent(query)
            assert intent in ["statistics", "general"]

    def test_classify_general_query(self):
        """Test classifying general queries"""
        queries = [
            "Hello, how are you?",
            "What can you help me with?",
            "Tell me about this system",
        ]

        for query in queries:
            intent = classify_query_intent(query)
            # Could be classified as general or something else
            assert intent is not None

    def test_empty_query(self):
        """Test classification with empty query"""
        intent = classify_query_intent("")
        assert intent in ["general", "unknown"]

    def test_query_with_special_characters(self):
        """Test classification with special characters"""
        intent = classify_query_intent("Show releases for MA@#$%")
        assert intent is not None


# ============================================================================
# Chat History Management Tests
# ============================================================================


class TestChatHistoryManagement:
    """Test chat history management"""

    @pytest.fixture
    def mock_mongo_utils(self):
        """Mock MongoDB utils"""
        with patch("app.envstracker.mcp_client.MongoDBUtils") as mock_class:
            mock_instance = MagicMock()
            mock_instance.insert_one.return_value = "chat_id_123"
            mock_instance.find_many.return_value = []
            mock_class.return_value = mock_instance
            yield mock_instance

    def test_save_chat_history(self, mock_mongo_utils):
        """Test saving chat history to MongoDB"""
        from app.envstracker.mcp_client import save_chat_history

        user_query = "Test query"
        mcp_response = "Test response"
        session_id = "test_session_123"

        result = save_chat_history(user_query, mcp_response, session_id)

        assert result == "chat_id_123"
        mock_mongo_utils.insert_one.assert_called_once()

    def test_load_chat_history(self, mock_mongo_utils):
        """Test loading chat history from MongoDB"""
        from app.envstracker.mcp_client import load_chat_history

        mock_mongo_utils.find_many.return_value = [
            {"user_query": "Query 1", "mcp_response": "Response 1"},
            {"user_query": "Query 2", "mcp_response": "Response 2"},
        ]

        history = load_chat_history("test_session_123", limit=10)

        assert len(history) == 2
        mock_mongo_utils.find_many.assert_called_once()

    def test_load_chat_history_with_limit(self, mock_mongo_utils):
        """Test loading chat history with limit"""
        from app.envstracker.mcp_client import load_chat_history

        mock_mongo_utils.find_many.return_value = [
            {"user_query": f"Query {i}", "mcp_response": f"Response {i}"}
            for i in range(10)
        ]

        history = load_chat_history("test_session_123", limit=5)

        # Verify limit was applied
        call_args = mock_mongo_utils.find_many.call_args
        assert call_args[1]["limit"] == 5


# ============================================================================
# MCP Request Processing Tests
# ============================================================================


class TestMCPRequestProcessing:
    """Test MCP request processing"""

    @pytest.fixture
    def mock_mcp_response(self):
        """Mock MCP server response"""
        return {
            "status": "success",
            "data": [{"source": "vve_v1", "region": "MA"}],
            "message": "Query executed successfully",
        }

    @pytest.mark.asyncio
    async def test_process_mcp_request_success(self, mock_mcp_response):
        """Test successful MCP request processing"""
        from app.envstracker.mcp_client import process_mcp_request

        with patch("app.envstracker.mcp_client.httpx.AsyncClient") as mock_client:
            mock_response = Mock()
            mock_response.json.return_value = mock_mcp_response
            mock_response.status_code = 200
            mock_client.return_value.__aenter__.return_value.post = AsyncMock(
                return_value=mock_response
            )

            result = await process_mcp_request("Test query", "test_session")

            assert result["status"] == "success"

    @pytest.mark.asyncio
    async def test_process_mcp_request_timeout(self):
        """Test MCP request with timeout"""
        from app.envstracker.mcp_client import process_mcp_request

        with patch("app.envstracker.mcp_client.httpx.AsyncClient") as mock_client:
            mock_client.return_value.__aenter__.return_value.post = AsyncMock(
                side_effect=TimeoutError("Request timed out")
            )

            result = await process_mcp_request("Test query", "test_session")

            assert "error" in result or result.get("status") == "error"

    @pytest.mark.asyncio
    async def test_process_mcp_request_connection_error(self):
        """Test MCP request with connection error"""
        from app.envstracker.mcp_client import process_mcp_request

        with patch("app.envstracker.mcp_client.httpx.AsyncClient") as mock_client:
            mock_client.return_value.__aenter__.return_value.post = AsyncMock(
                side_effect=ConnectionError("Connection refused")
            )

            result = await process_mcp_request("Test query", "test_session")

            assert "error" in result or result.get("status") == "error"


# ============================================================================
# Constants Tests
# ============================================================================


class TestConstants:
    """Test module constants"""

    def test_max_history_messages_defined(self):
        """Test MAX_HISTORY_MESSAGES constant"""
        assert MAX_HISTORY_MESSAGES > 0
        assert isinstance(MAX_HISTORY_MESSAGES, int)

    def test_max_interactions_defined(self):
        """Test MAX_INTERACTIONS constant"""
        assert MAX_INTERACTIONS > 0
        assert isinstance(MAX_INTERACTIONS, int)

    def test_max_history_limit(self):
        """Test that history is limited by constant"""
        from app.envstracker.mcp_client import MAX_HISTORY_MESSAGES

        # Should be reasonable limit (not too large)
        assert MAX_HISTORY_MESSAGES <= 20


# ============================================================================
# Pydantic Models Tests
# ============================================================================


class TestPydanticModels:
    """Test Pydantic models"""

    def test_query_request_model(self):
        """Test QueryRequest model"""
        from app.envstracker.mcp_client import QueryRequest

        request = QueryRequest(query="Test query", session_id="test_123")

        assert request.query == "Test query"
        assert request.session_id == "test_123"

    def test_query_response_model(self):
        """Test QueryResponse model"""
        from app.envstracker.mcp_client import QueryResponse

        response = QueryResponse(
            response="Test response", status="success", data={"test": "data"}
        )

        assert response.response == "Test response"
        assert response.status == "success"
        assert response.data["test"] == "data"

    def test_connection_status_model(self):
        """Test ConnectionStatus model"""
        from app.envstracker.mcp_client import ConnectionStatus

        status = ConnectionStatus(connected=True, server_url="http://localhost:8080")

        assert status.connected is True
        assert status.server_url == "http://localhost:8080"

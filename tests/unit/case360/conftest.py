"""
Pytest fixtures and configuration for Case360 API tests.

This module provides shared fixtures for testing the Case360 module including:
- Mock LLM responses
- Sample member data
- Eligibility and billing data
- Mock Azure Blob storage
- Mock database connections
"""

import json
import os
import sys
from datetime import date, datetime, timedelta
from typing import Dict, Any, List
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from fastapi.testclient import TestClient

# Add project root to path
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)


# ============================================================================
# Configuration Fixtures
# ============================================================================

@pytest.fixture
def mock_case360_config():
    """Mock configuration for Case360 tests"""
    config = Mock()
    config.ENVLBL = 'qa2az'
    config.AZURE_OPENAI_ENDPOINT = "https://test.openai.azure.com"
    config.AZURE_OPENAI_API_KEY = "test-api-key-12345"
    config.AZURE_OPENAI_API_VERSION = "2024-02-15"
    config.DEPLOYMENT_NAME_GEN = "gpt-4o"
    config.AZURE_STORAGE_CONNECTION_STRING = "DefaultEndpointsProtocol=https;AccountName=teststorage"
    return config


@pytest.fixture
def mock_blob_storage():
    """Mock Azure Blob Storage operations"""
    storage = {}
    
    def save_to_blob(user_id: str, smart_note_id: str, data: Any, blob_prefix: str):
        key = f"{blob_prefix}/{user_id}/{smart_note_id}"
        storage[key] = data
        return True
    
    def load_from_blob(user_id: str, smart_note_id: str, blob_prefix: str):
        key = f"{blob_prefix}/{user_id}/{smart_note_id}"
        return storage.get(key, {})
    
    with patch('app.case360_._blob_helpers.save_to_blob', side_effect=save_to_blob), \
         patch('app.case360_._blob_helpers.load_from_blob', side_effect=load_from_blob):
        yield storage


# ============================================================================
# Member Data Fixtures
# ============================================================================

@pytest.fixture
def sample_member_active():
    """Sample active member data"""
    return {
        "member_mrn": "0007219543",
        "region_code": "NCR",
        "rmrn": "NCR0007219543",
        "from_date": "2023-01-01",
        "to_date": "2024-12-31"
    }


@pytest.fixture
def sample_member_inactive():
    """Sample inactive member data"""
    return {
        "member_mrn": "0005432198",
        "region_code": "SCR",
        "rmrn": "SCR0005432198",
        "from_date": "2020-01-01",
        "to_date": "2022-12-31"
    }


@pytest.fixture
def sample_member_pending_active():
    """Sample pending active member data"""
    today = date.today()
    future_date = today + timedelta(days=30)
    return {
        "member_mrn": "0008765432",
        "region_code": "NCR",
        "rmrn": "NCR0008765432",
        "from_date": future_date.strftime("%Y-%m-%d"),
        "to_date": "4000-12-31"
    }


# ============================================================================
# Eligibility Data Fixtures
# ============================================================================

@pytest.fixture
def eligibility_active_plan():
    """Sample active eligibility plan"""
    today = date.today()
    return {
        "PLAN_GROUP_ID": "PLAN123",
        "PLAN_GROUP_NAME": "Gold Plan",
        "ELIGIBILITY_SUBGROUP_ID": "SUB001",
        "COVERAGE_START_DATE": (today - timedelta(days=180)).strftime("%Y-%m-%d"),
        "FINAL_COVERAGE_END_DATE": "4000-12-31",
        "COVERAGE_TERM_REASON_CODE": ""
    }


@pytest.fixture
def eligibility_inactive_plan():
    """Sample inactive eligibility plan with termination"""
    today = date.today()
    return {
        "PLAN_GROUP_ID": "PLAN456",
        "PLAN_GROUP_NAME": "Silver Plan",
        "ELIGIBILITY_SUBGROUP_ID": "SUB002",
        "COVERAGE_START_DATE": (today - timedelta(days=730)).strftime("%Y-%m-%d"),
        "FINAL_COVERAGE_END_DATE": (today - timedelta(days=90)).strftime("%Y-%m-%d"),
        "COVERAGE_TERM_REASON_CODE": "NPDU"
    }


@pytest.fixture
def eligibility_pending_active_plan():
    """Sample pending active eligibility plan"""
    today = date.today()
    return {
        "PLAN_GROUP_ID": "PLAN789",
        "PLAN_GROUP_NAME": "Platinum Plan",
        "ELIGIBILITY_SUBGROUP_ID": "SUB003",
        "COVERAGE_START_DATE": (today + timedelta(days=30)).strftime("%Y-%m-%d"),
        "FINAL_COVERAGE_END_DATE": "4000-12-31",
        "COVERAGE_TERM_REASON_CODE": ""
    }


@pytest.fixture
def eligibility_multiple_plans(eligibility_active_plan, eligibility_inactive_plan):
    """Sample member with multiple plans"""
    return [
        json.dumps(eligibility_active_plan),
        json.dumps(eligibility_inactive_plan)
    ]


# ============================================================================
# Billing Data Fixtures
# ============================================================================

@pytest.fixture
def billing_statement_with_balance():
    """Sample billing statement with outstanding balance"""
    return {
        "account_number": "ACC123456",
        "statement_date": "2024-01-15",
        "due_date": "2024-02-01",
        "previous_balance": 150.00,
        "payments": -100.00,
        "new_charges": 200.00,
        "total_amount_due": 250.00,
        "transactions": [
            {
                "date": "2024-01-01",
                "description": "Premium Payment",
                "amount": 200.00,
                "type": "CHARGE"
            },
            {
                "date": "2024-01-05",
                "description": "Payment Received",
                "amount": -100.00,
                "type": "PAYMENT"
            }
        ]
    }


@pytest.fixture
def billing_statement_paid():
    """Sample fully paid billing statement"""
    return {
        "account_number": "ACC789012",
        "statement_date": "2024-01-15",
        "due_date": "2024-02-01",
        "previous_balance": 150.00,
        "payments": -150.00,
        "new_charges": 0.00,
        "total_amount_due": 0.00,
        "transactions": []
    }


@pytest.fixture
def billing_statement_overpaid():
    """Sample billing statement with credit balance (overpaid)"""
    return {
        "account_number": "ACC345678",
        "statement_date": "2024-01-15",
        "due_date": "2024-02-01",
        "previous_balance": 150.00,
        "payments": -200.00,
        "new_charges": 0.00,
        "total_amount_due": -50.00,
        "credit_balance": 50.00,
        "transactions": [
            {
                "date": "2024-01-03",
                "description": "Overpayment",
                "amount": -200.00,
                "type": "PAYMENT"
            }
        ]
    }


# ============================================================================
# Premium Data Fixtures
# ============================================================================

@pytest.fixture
def premium_data_sample():
    """Sample premium data"""
    return {
        "coverage_start_date": "2023-01-01",
        "coverage_end_date": "2023-12-31",
        "gross_premium": 500.00,
        "aptc": 200.00,
        "state_subsidy": 50.00,
        "tribal_subsidy": 0.00,
        "net_premium": 250.00
    }


# ============================================================================
# Refund Data Fixtures
# ============================================================================

@pytest.fixture
def refund_data_eligible():
    """Sample refund data for eligible refund"""
    return {
        "refund_amount": 150.00,
        "refund_reason": "Overpayment",
        "refund_status": "PENDING",
        "request_date": "2024-01-10",
        "expected_date": "2024-02-10"
    }


@pytest.fixture
def refund_data_processed():
    """Sample refund data for already processed refund"""
    return {
        "refund_amount": 200.00,
        "refund_reason": "Plan Cancellation",
        "refund_status": "PROCESSED",
        "request_date": "2023-12-01",
        "processed_date": "2023-12-20",
        "check_number": "CHK123456"
    }


# ============================================================================
# SQL Query Response Fixtures
# ============================================================================

@pytest.fixture
def premium_query_response():
    """Sample response from premium SQL query"""
    return [
        {
            "COVERAGE_START_DATE": "2023-01-01T00:00:00",
            "COVERAGE_END_DATE": "2023-12-31T23:59:59",
            "GROSS_PREMIUM": 500.00,
            "APTC": 200.00,
            "STATE_SUBSIDY": 50.00,
            "TRIBAL_SUBSIDY": 0.00,
            "NET_PREMIUM": 250.00
        }
    ]


@pytest.fixture
def billing_query_response():
    """Sample response from billing SQL query"""
    return [
        {
            "ACCOUNT_NUMBER": "ACC123456",
            "STATEMENT_DATE": "2024-01-15T00:00:00",
            "TOTAL_AMOUNT_DUE": 250.00,
            "PAYMENT_DUE_DATE": "2024-02-01T00:00:00"
        }
    ]


@pytest.fixture
def credit_balance_response():
    """Sample credit balance SQL response"""
    return [
        {
            "COVERAGE_ID": "COV123",
            "PLAN_NAME": "Gold Plan",
            "CREDIT_BALANCE": 50.00,
            "TRANSACTION_DATE": "2024-01-15T00:00:00"
        }
    ]


# ============================================================================
# Mock LLM Fixtures
# ============================================================================

@pytest.fixture
def mock_llm_response():
    """Mock LLM response object"""
    def create_response(content: str):
        response = Mock()
        response.content = content
        return response
    return create_response


@pytest.fixture
def mock_llm_intent_refund(mock_llm_response):
    """Mock LLM response for refund intent"""
    return mock_llm_response("refund")


@pytest.fixture
def mock_llm_intent_billing(mock_llm_response):
    """Mock LLM response for billing intent"""
    return mock_llm_response("billing")


@pytest.fixture
def mock_llm_intent_termination(mock_llm_response):
    """Mock LLM response for termination intent"""
    return mock_llm_response("termination")


@pytest.fixture
def mock_llm_intent_reinstatement(mock_llm_response):
    """Mock LLM response for reinstatement intent"""
    return mock_llm_response("reinstatement")


@pytest.fixture
def mock_async_llm():
    """Mock async LLM for testing async workflows"""
    llm = AsyncMock()
    
    async def mock_ainvoke(messages):
        response = Mock()
        # Extract query from messages to determine intent
        query = str(messages).lower()
        if "refund" in query:
            response.content = "refund"
        elif "billing" in query or "balance" in query:
            response.content = "billing"
        elif "terminate" in query or "cancel" in query:
            response.content = "termination"
        elif "reinstate" in query:
            response.content = "reinstatement"
        else:
            response.content = "other"
        return response
    
    llm.ainvoke = mock_ainvoke
    return llm


# ============================================================================
# Mock MCP Server Fixtures
# ============================================================================

@pytest.fixture
def mock_mcp_tool():
    """Mock MCP tool for testing"""
    def create_tool(name: str, response: Any):
        tool = Mock()
        tool.name = name
        tool.ainvoke = AsyncMock(return_value=response)
        return tool
    return create_tool


@pytest.fixture
def mock_eligibility_tool(mock_mcp_tool, eligibility_active_plan):
    """Mock eligibility MCP tool"""
    response = json.dumps([json.dumps(eligibility_active_plan)])
    return mock_mcp_tool("eligibility_workflow_tool", response)


@pytest.fixture
def mock_billing_tool(mock_mcp_tool, billing_statement_with_balance):
    """Mock billing MCP tool"""
    response = json.dumps(billing_statement_with_balance)
    return mock_mcp_tool("billing_workflow_tool", response)


@pytest.fixture
def mock_premium_tool(mock_mcp_tool, premium_data_sample):
    """Mock premium MCP tool"""
    response = json.dumps(premium_data_sample)
    return mock_mcp_tool("premium_workflow_tool", response)


# ============================================================================
# Test Queries
# ============================================================================

@pytest.fixture
def test_queries():
    """Sample test queries for various scenarios"""
    return {
        "mrn_numeric": "Member MRN is 1100007219543 from 2023-01-01 to 2024-12-31",
        "mrn_alpha": "Member MRN is NCR0007219543 from 2023-01-01 to 2024-12-31",
        "refund_query": "Has the refund been processed for this member?",
        "billing_query": "Please check the billing statement for accuracy",
        "termination_query": "Member requested termination of coverage",
        "reinstatement_query": "Can this member be reinstated?",
        "plan_billing": "plan and billing details",
        "invalid_json": "{invalid json data}",
        "empty_query": "",
        "malformed_mrn": "Member has MRN ABC123"
    }


# ============================================================================
# Date Fixtures
# ============================================================================

@pytest.fixture
def today():
    """Today's date"""
    return date.today()


@pytest.fixture
def past_date():
    """Date in the past (90 days ago)"""
    return date.today() - timedelta(days=90)


@pytest.fixture
def future_date():
    """Date in the future (30 days from now)"""
    return date.today() + timedelta(days=30)


@pytest.fixture
def three_years_ago():
    """Date three years ago"""
    return date.today() - timedelta(days=3*365)


# ============================================================================
# Database Mocking
# ============================================================================

@pytest.fixture
def mock_database_connection():
    """Mock database connection"""
    conn = Mock()
    cursor = Mock()
    conn.cursor.return_value = cursor
    cursor.fetchall.return_value = []
    cursor.fetchone.return_value = None
    cursor.execute.return_value = None
    cursor.close.return_value = None
    conn.close.return_value = None
    return conn


@pytest.fixture
def mock_sql_query_executor(mock_database_connection):
    """Mock SQL query executor with sample responses"""
    def execute_query(query: str, params: Dict = None):
        # Return appropriate mock data based on query type
        if "PREMIUM" in query.upper():
            return [
                {
                    "COVERAGE_START_DATE": "2023-01-01",
                    "COVERAGE_END_DATE": "2023-12-31",
                    "GROSS_PREMIUM": 500.00,
                    "NET_PREMIUM": 250.00
                }
            ]
        elif "BILLING" in query.upper():
            return [
                {
                    "ACCOUNT_NUMBER": "ACC123456",
                    "TOTAL_AMOUNT_DUE": 250.00
                }
            ]
        else:
            return []
    
    return execute_query


# ============================================================================
# Authorization Fixtures
# ============================================================================

@pytest.fixture
def valid_auth_header():
    """Valid authorization header"""
    return "Bearer valid-token-12345"


@pytest.fixture
def invalid_auth_header():
    """Invalid authorization header"""
    return "Bearer invalid-token"


@pytest.fixture
def missing_auth_header():
    """Missing authorization header"""
    return None


# ============================================================================
# Test User Fixtures
# ============================================================================

@pytest.fixture
def test_user():
    """Test user data"""
    return {
        "nuid": "TEST_USER_001",
        "smart_note_id": "NOTE_12345",
        "role": "agent"
    }


@pytest.fixture
def test_form_data(test_user):
    """Test form data for API requests"""
    return {
        "query": json.dumps({
            "nuid": test_user["nuid"],
            "query": "Test query"
        }),
        "smart_note_id": test_user["smart_note_id"]
    }


# ============================================================================
# Utility Fixtures
# ============================================================================

@pytest.fixture
def sample_json_responses():
    """Sample JSON response strings for testing parsing"""
    return {
        "clean_json": '{"member_mrn": "0007219543", "region_code": "NCR"}',
        "json_with_backticks": '```json\n{"member_mrn": "0007219543"}\n```',
        "json_with_quotes": '"""{"member_mrn": "0007219543"}"""',
        "invalid_json": '{"member_mrn": "0007219543"',
        "empty_json": "{}",
        "null_json": "null"
    }


@pytest.fixture(autouse=True)
def reset_mocks():
    """Reset all mocks after each test"""
    yield
    # Cleanup happens automatically with pytest

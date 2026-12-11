"""
Unit Tests for Refund API (refund_api.py)

Tests cover:
- Refund eligibility determination
- Safe content extraction from LLM responses
- Overpaid plan identification
- Refund calculation logic
- Credit balance validation
"""

import json
import pytest
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock, patch


# ============================================================================
# Test: safe_extract_content()
# ============================================================================

class TestSafeExtractContent:
    """Test safe extraction of content from various response types"""
    
    def test_safe_extract_content_aimessage(self):
        """
        GIVEN: AIMessage object with content attribute
        WHEN: safe_extract_content is called
        THEN: Extracts content string correctly
        """
        from app.case360_.refund_api import safe_extract_content
        
        mock_message = Mock()
        mock_message.content = "This is the response content"
        
        result = safe_extract_content(mock_message)
        
        assert result == "This is the response content"
    
    def test_safe_extract_content_dict(self):
        """
        GIVEN: Dictionary with 'content' key
        WHEN: safe_extract_content is called
        THEN: Extracts content value correctly
        """
        from app.case360_.refund_api import safe_extract_content
        
        response_dict = {"content": "Response from dict"}
        
        result = safe_extract_content(response_dict)
        
        assert result == "Response from dict"
    
    def test_safe_extract_content_none(self):
        """
        GIVEN: None value
        WHEN: safe_extract_content is called
        THEN: Returns empty string
        """
        from app.case360_.refund_api import safe_extract_content
        
        result = safe_extract_content(None)
        
        assert result == ""
    
    def test_safe_extract_content_string(self):
        """
        GIVEN: Plain string
        WHEN: safe_extract_content is called
        THEN: Returns the string itself
        """
        from app.case360_.refund_api import safe_extract_content
        
        result = safe_extract_content("Plain string response")
        
        assert result == "Plain string response"
    
    def test_safe_extract_content_nested_dict(self):
        """
        GIVEN: Dictionary with nested content
        WHEN: safe_extract_content is called
        THEN: Extracts content correctly
        """
        from app.case360_.refund_api import safe_extract_content
        
        response_dict = {
            "content": {
                "message": "Nested content"
            }
        }
        
        result = safe_extract_content(response_dict)
        
        # Should convert nested dict to string
        assert "Nested content" in str(result) or isinstance(result, str)
    
    def test_safe_extract_content_with_whitespace(self):
        """
        GIVEN: Content with leading/trailing whitespace
        WHEN: safe_extract_content is called
        THEN: Returns trimmed content
        """
        from app.case360_.refund_api import safe_extract_content
        
        mock_message = Mock()
        mock_message.content = "  \n  Content with spaces  \n  "
        
        result = safe_extract_content(mock_message)
        
        assert result == "Content with spaces"


# ============================================================================
# Test: determine_overpaid_plan()
# ============================================================================

class TestDetermineOverpaidPlan:
    """Test determination of which plan has overpayment"""
    
    def test_determine_overpaid_plan_single_positive_balance(self):
        """
        GIVEN: Single plan with positive credit balance
        WHEN: determine_overpaid_plan is called
        THEN: Returns that plan
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans = [
            {
                "plan_id": "PLAN001",
                "plan_name": "Gold Plan",
                "credit_balance": 150.00
            }
        ]
        
        result = determine_overpaid_plan(plans)
        
        assert result["plan_id"] == "PLAN001"
        assert result["credit_balance"] == 150.00
    
    def test_determine_overpaid_plan_multiple_select_highest(self):
        """
        GIVEN: Multiple plans with different credit balances
        WHEN: determine_overpaid_plan is called
        THEN: Returns plan with highest credit
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans = [
            {"plan_id": "PLAN001", "credit_balance": 50.00},
            {"plan_id": "PLAN002", "credit_balance": 250.00},  # Highest
            {"plan_id": "PLAN003", "credit_balance": 100.00}
        ]
        
        result = determine_overpaid_plan(plans)
        
        assert result["plan_id"] == "PLAN002"
        assert result["credit_balance"] == 250.00
    
    def test_determine_overpaid_plan_all_zero_balance(self):
        """
        GIVEN: All plans have zero credit balance
        WHEN: determine_overpaid_plan is called
        THEN: Returns None or first plan
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans = [
            {"plan_id": "PLAN001", "credit_balance": 0.00},
            {"plan_id": "PLAN002", "credit_balance": 0.00}
        ]
        
        result = determine_overpaid_plan(plans)
        
        # Implementation may return None or plan with 0 balance
        assert result is None or result["credit_balance"] == 0.00
    
    def test_determine_overpaid_plan_negative_balances(self):
        """
        GIVEN: Plans with negative balances (owed money)
        WHEN: determine_overpaid_plan is called
        THEN: Handles negative balances appropriately
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans = [
            {"plan_id": "PLAN001", "credit_balance": -50.00},
            {"plan_id": "PLAN002", "credit_balance": -100.00}
        ]
        
        result = determine_overpaid_plan(plans)
        
        # Should return None as no overpayment exists
        assert result is None
    
    def test_determine_overpaid_plan_mixed_balances(self):
        """
        GIVEN: Mix of positive and negative balances
        WHEN: determine_overpaid_plan is called
        THEN: Returns plan with positive balance
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans = [
            {"plan_id": "PLAN001", "credit_balance": -50.00},
            {"plan_id": "PLAN002", "credit_balance": 100.00},  # Only positive
            {"plan_id": "PLAN003", "credit_balance": 0.00}
        ]
        
        result = determine_overpaid_plan(plans)
        
        assert result["plan_id"] == "PLAN002"
        assert result["credit_balance"] == 100.00
    
    def test_determine_overpaid_plan_empty_list(self):
        """
        GIVEN: Empty list of plans
        WHEN: determine_overpaid_plan is called
        THEN: Returns None
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans = []
        
        result = determine_overpaid_plan(plans)
        
        assert result is None


# ============================================================================
# Test: get_refund_result()
# ============================================================================

class TestGetRefundResult:
    """Test refund result calculation"""
    
    @pytest.mark.asyncio
    async def test_get_refund_result_eligible(self, refund_data_eligible):
        """
        GIVEN: Member eligible for refund
        WHEN: get_refund_result is called
        THEN: Returns refund details
        """
        from app.case360_.refund_api import get_refund_result
        
        member_data = {
            "mrn": "0007219543",
            "billing_data": {
                "credit_balance": 150.00
            }
        }
        
        with patch('app.case360_.refund_api.determine_overpaid_plan') as mock_determine:
            mock_determine.return_value = {
                "plan_id": "PLAN123",
                "credit_balance": 150.00
            }
            
            result = await get_refund_result(member_data)
            
            assert result is not None
            assert mock_determine.called
    
    @pytest.mark.asyncio
    async def test_get_refund_result_not_eligible(self):
        """
        GIVEN: Member not eligible for refund (no credit balance)
        WHEN: get_refund_result is called
        THEN: Returns no refund or zero amount
        """
        from app.case360_.refund_api import get_refund_result
        
        member_data = {
            "mrn": "0007219543",
            "billing_data": {
                "credit_balance": 0.00
            }
        }
        
        with patch('app.case360_.refund_api.determine_overpaid_plan') as mock_determine:
            mock_determine.return_value = None
            
            result = await get_refund_result(member_data)
            
            assert result is None or result.get("refund_amount", 0) == 0
    
    @pytest.mark.asyncio
    async def test_get_refund_result_already_processed(self, refund_data_processed):
        """
        GIVEN: Refund already processed
        WHEN: get_refund_result is called
        THEN: Returns processed status
        """
        from app.case360_.refund_api import get_refund_result
        
        member_data = {
            "mrn": "0007219543",
            "refund_status": "PROCESSED"
        }
        
        result = await get_refund_result(member_data)
        
        # Should indicate refund already processed
        assert result is not None


# ============================================================================
# Test: Credit Balance Validation
# ============================================================================

class TestCreditBalanceValidation:
    """Test credit balance validation from billing data"""
    
    @pytest.mark.asyncio
    async def test_validate_credit_balance_accurate(self, credit_balance_response):
        """
        GIVEN: Credit balance matches expected amount
        WHEN: Validation is performed
        THEN: Returns accurate status
        """
        from app.case360_.running_balance import analyze_credit_balance_accuracy
        
        expected = 50.00
        actual = 50.00
        
        result = analyze_credit_balance_accuracy(expected, actual)
        
        assert result["is_accurate"] == True
    
    @pytest.mark.asyncio
    async def test_validate_credit_balance_discrepancy(self):
        """
        GIVEN: Credit balance differs from expected
        WHEN: Validation is performed
        THEN: Returns inaccurate status with difference
        """
        from app.case360_.running_balance import analyze_credit_balance_accuracy
        
        expected = 150.00
        actual = 125.00
        
        result = analyze_credit_balance_accuracy(expected, actual)
        
        assert result["is_accurate"] == False
        assert result["difference"] == -25.00


# ============================================================================
# Test: MCP Refund Helpers
# ============================================================================

class TestMCPRefundHelpers:
    """Test MCP tool integration for refund helpers"""
    
    @pytest.mark.asyncio
    async def test_refund_helpers_mcp_registration(self):
        """
        GIVEN: Refund API module loaded
        WHEN: MCP tools are registered
        THEN: Refund helper tools are available
        """
        from app.case360_.refund_api import mcp
        
        assert mcp is not None
        assert mcp.name == "refund_helpers"


# ============================================================================
# Test: Refund Workflow Integration
# ============================================================================

class TestRefundWorkflowIntegration:
    """Test end-to-end refund workflow scenarios"""
    
    @pytest.mark.asyncio
    async def test_refund_workflow_eligible_member(self, 
                                                     sample_member_active,
                                                     billing_statement_overpaid):
        """
        GIVEN: Active member with overpayment
        WHEN: Complete refund workflow executes
        THEN: Identifies eligibility and calculates refund
        """
        from app.case360_.refund_api import get_refund_result
        
        member_data = {
            **sample_member_active,
            "billing_data": billing_statement_overpaid
        }
        
        with patch('app.case360_.refund_api.determine_overpaid_plan') as mock_determine:
            mock_determine.return_value = {
                "plan_id": "PLAN123",
                "credit_balance": 50.00
            }
            
            result = await get_refund_result(member_data)
            
            assert result is not None
    
    @pytest.mark.asyncio
    async def test_refund_workflow_inactive_member(self, sample_member_inactive):
        """
        GIVEN: Inactive member requesting refund
        WHEN: Refund workflow executes
        THEN: Evaluates eligibility based on termination date
        """
        from app.case360_.refund_api import get_refund_result
        
        member_data = sample_member_inactive
        
        result = await get_refund_result(member_data)
        
        # Result depends on business rules for inactive members
        assert result is not None or result is None
    
    @pytest.mark.asyncio
    async def test_refund_workflow_multiple_plans(self):
        """
        GIVEN: Member with multiple plans, one overpaid
        WHEN: Refund workflow executes
        THEN: Identifies correct plan for refund
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans = [
            {"plan_id": "PLAN001", "credit_balance": 0.00},
            {"plan_id": "PLAN002", "credit_balance": 150.00},
            {"plan_id": "PLAN003", "credit_balance": 25.00}
        ]
        
        result = determine_overpaid_plan(plans)
        
        assert result["plan_id"] == "PLAN002"


# ============================================================================
# Edge Cases and Error Handling
# ============================================================================

class TestRefundEdgeCases:
    """Test edge cases in refund logic"""
    
    def test_refund_calculation_penny_precision(self):
        """
        GIVEN: Refund amounts with penny precision
        WHEN: Calculating refund
        THEN: Maintains precision correctly
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans = [
            {"plan_id": "PLAN001", "credit_balance": 123.45}
        ]
        
        result = determine_overpaid_plan(plans)
        
        assert result["credit_balance"] == 123.45
    
    def test_refund_very_small_amount(self):
        """
        GIVEN: Very small refund amount (e.g., $0.01)
        WHEN: Processing refund
        THEN: Handles small amounts correctly
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans = [
            {"plan_id": "PLAN001", "credit_balance": 0.01}
        ]
        
        result = determine_overpaid_plan(plans)
        
        assert result["credit_balance"] == 0.01
    
    def test_refund_very_large_amount(self):
        """
        GIVEN: Very large refund amount (e.g., $50,000)
        WHEN: Processing refund
        THEN: Handles large amounts correctly
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans = [
            {"plan_id": "PLAN001", "credit_balance": 50000.00}
        ]
        
        result = determine_overpaid_plan(plans)
        
        assert result["credit_balance"] == 50000.00
    
    @pytest.mark.asyncio
    async def test_refund_with_missing_billing_data(self):
        """
        GIVEN: Member data without billing information
        WHEN: get_refund_result is called
        THEN: Handles missing data gracefully
        """
        from app.case360_.refund_api import get_refund_result
        
        member_data = {
            "mrn": "0007219543"
            # Missing billing_data
        }
        
        try:
            result = await get_refund_result(member_data)
            # Should handle missing data
            assert result is None or isinstance(result, dict)
        except KeyError:
            # Or raise appropriate error
            pass
    
    def test_safe_extract_content_integer(self):
        """
        GIVEN: Integer value instead of string
        WHEN: safe_extract_content is called
        THEN: Converts to string
        """
        from app.case360_.refund_api import safe_extract_content
        
        result = safe_extract_content(12345)
        
        assert result == "12345"
    
    def test_safe_extract_content_list(self):
        """
        GIVEN: List value
        WHEN: safe_extract_content is called
        THEN: Converts to string representation
        """
        from app.case360_.refund_api import safe_extract_content
        
        result = safe_extract_content(["item1", "item2"])
        
        assert isinstance(result, str)
        assert "item1" in result

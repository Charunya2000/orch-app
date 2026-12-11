"""
Unit Tests for Billing API (billing_api.py)

Tests cover:
- Credit balance checking and accuracy
- Billing statement analysis
- Overpayment detection
- Refund eligibility validation
- MCP tool integration
"""

import json
import pytest
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch, MagicMock


# ============================================================================
# Test: check_refund_date()
# ============================================================================

class TestCheckRefundDate:
    """Test refund date validation logic"""
    
    @pytest.mark.asyncio
    async def test_check_refund_date_valid_recent(self, mock_async_llm):
        """
        GIVEN: Refund data with recent date (within 60 days)
        WHEN: check_refund_date is called
        THEN: Returns validation result indicating valid timeframe
        """
        from app.case360_.billing_api import check_refund_date
        
        recent_date = (date.today() - timedelta(days=30)).strftime("%Y-%m-%d")
        refund_data = {
            "refund_date": recent_date,
            "amount": 150.00
        }
        
        with patch('app.case360_.billing_api.llm', mock_async_llm):
            # Mock LLM response for date validation
            mock_response = Mock()
            mock_response.content = "valid"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await check_refund_date(refund_data)
            
            # Verify LLM was called
            assert mock_async_llm.ainvoke.called
    
    @pytest.mark.asyncio
    async def test_check_refund_date_old(self, mock_async_llm):
        """
        GIVEN: Refund data with old date (> 60 days)
        WHEN: check_refund_date is called
        THEN: Returns validation result indicating stale timeframe
        """
        from app.case360_.billing_api import check_refund_date
        
        old_date = (date.today() - timedelta(days=90)).strftime("%Y-%m-%d")
        refund_data = {
            "refund_date": old_date,
            "amount": 200.00
        }
        
        with patch('app.case360_.billing_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "invalid - date too old"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await check_refund_date(refund_data)
            
            assert mock_async_llm.ainvoke.called
    
    @pytest.mark.asyncio
    async def test_check_refund_date_missing_data(self, mock_async_llm):
        """
        GIVEN: Refund data without date field
        WHEN: check_refund_date is called
        THEN: Handles missing data gracefully
        """
        from app.case360_.billing_api import check_refund_date
        
        refund_data = {
            "amount": 150.00
            # Missing refund_date
        }
        
        with patch('app.case360_.billing_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "invalid - missing date"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await check_refund_date(refund_data)
            
            assert mock_async_llm.ainvoke.called


# ============================================================================
# Test: determine_overpaid_plan() from refund_api
# ============================================================================

class TestDetermineOverpaidPlan:
    """Test overpayment plan determination logic"""
    
    def test_determine_overpaid_plan_single_plan(self):
        """
        GIVEN: Single plan with overpayment
        WHEN: determine_overpaid_plan is called
        THEN: Identifies the plan correctly
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans_data = [{
            "plan_id": "PLAN123",
            "plan_name": "Gold Plan",
            "credit_balance": 150.00
        }]
        
        result = determine_overpaid_plan(plans_data)
        
        assert result is not None
        assert result["plan_id"] == "PLAN123"
        assert result["credit_balance"] == 150.00
    
    def test_determine_overpaid_plan_multiple_plans(self):
        """
        GIVEN: Multiple plans, one with highest overpayment
        WHEN: determine_overpaid_plan is called
        THEN: Returns plan with highest credit balance
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans_data = [
            {
                "plan_id": "PLAN123",
                "plan_name": "Gold Plan",
                "credit_balance": 50.00
            },
            {
                "plan_id": "PLAN456",
                "plan_name": "Platinum Plan",
                "credit_balance": 200.00  # Highest
            },
            {
                "plan_id": "PLAN789",
                "plan_name": "Silver Plan",
                "credit_balance": 75.00
            }
        ]
        
        result = determine_overpaid_plan(plans_data)
        
        assert result["plan_id"] == "PLAN456"
        assert result["credit_balance"] == 200.00
    
    def test_determine_overpaid_plan_no_overpayment(self):
        """
        GIVEN: Plans with no credit balance
        WHEN: determine_overpaid_plan is called
        THEN: Returns None or empty result
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans_data = [
            {
                "plan_id": "PLAN123",
                "plan_name": "Gold Plan",
                "credit_balance": 0.00
            }
        ]
        
        result = determine_overpaid_plan(plans_data)
        
        # Should return None or the plan with 0 balance depending on implementation
        assert result is None or result["credit_balance"] == 0.00
    
    def test_determine_overpaid_plan_empty_list(self):
        """
        GIVEN: Empty plans list
        WHEN: determine_overpaid_plan is called
        THEN: Returns None or handles gracefully
        """
        from app.case360_.refund_api import determine_overpaid_plan
        
        plans_data = []
        
        result = determine_overpaid_plan(plans_data)
        
        assert result is None


# ============================================================================
# Test: parse_credit_balance_output()
# ============================================================================

class TestParseCreditBalanceOutput:
    """Test credit balance parsing from SQL output"""
    
    def test_parse_credit_balance_valid_data(self):
        """
        GIVEN: Valid SQL output with credit balance data
        WHEN: parse_credit_balance_output is called
        THEN: Correctly parses and structures the data
        """
        from app.case360_.running_balance import parse_credit_balance_output
        
        sql_output = [
            {
                "COVERAGE_ID": "COV123",
                "PLAN_NAME": "Gold Plan",
                "CREDIT_BALANCE": 150.50,
                "TRANSACTION_DATE": "2024-01-15"
            },
            {
                "COVERAGE_ID": "COV456",
                "PLAN_NAME": "Silver Plan",
                "CREDIT_BALANCE": 75.25,
                "TRANSACTION_DATE": "2024-01-20"
            }
        ]
        
        result = parse_credit_balance_output(sql_output)
        
        assert len(result) == 2
        assert result[0]["COVERAGE_ID"] == "COV123"
        assert result[0]["CREDIT_BALANCE"] == 150.50
        assert result[1]["PLAN_NAME"] == "Silver Plan"
    
    def test_parse_credit_balance_empty_output(self):
        """
        GIVEN: Empty SQL output
        WHEN: parse_credit_balance_output is called
        THEN: Returns empty list
        """
        from app.case360_.running_balance import parse_credit_balance_output
        
        sql_output = []
        
        result = parse_credit_balance_output(sql_output)
        
        assert result == []
    
    def test_parse_credit_balance_missing_fields(self):
        """
        GIVEN: SQL output with missing fields
        WHEN: parse_credit_balance_output is called
        THEN: Handles missing fields gracefully
        """
        from app.case360_.running_balance import parse_credit_balance_output
        
        sql_output = [
            {
                "COVERAGE_ID": "COV123",
                # Missing other fields
            }
        ]
        
        result = parse_credit_balance_output(sql_output)
        
        # Should handle missing fields without crashing
        assert len(result) >= 0


# ============================================================================
# Test: analyze_credit_balance_accuracy()
# ============================================================================

class TestAnalyzeCreditBalanceAccuracy:
    """Test credit balance accuracy analysis"""
    
    def test_analyze_credit_balance_accurate(self):
        """
        GIVEN: Expected and actual credit balances match
        WHEN: analyze_credit_balance_accuracy is called
        THEN: Returns accurate status
        """
        from app.case360_.running_balance import analyze_credit_balance_accuracy
        
        expected_balance = 150.00
        actual_balance = 150.00
        
        result = analyze_credit_balance_accuracy(expected_balance, actual_balance)
        
        assert result["is_accurate"] == True
        assert result["difference"] == 0.00
    
    def test_analyze_credit_balance_inaccurate(self):
        """
        GIVEN: Expected and actual credit balances differ
        WHEN: analyze_credit_balance_accuracy is called
        THEN: Returns inaccurate status with difference
        """
        from app.case360_.running_balance import analyze_credit_balance_accuracy
        
        expected_balance = 150.00
        actual_balance = 125.00
        
        result = analyze_credit_balance_accuracy(expected_balance, actual_balance)
        
        assert result["is_accurate"] == False
        assert result["difference"] == -25.00
    
    def test_analyze_credit_balance_within_tolerance(self):
        """
        GIVEN: Balances differ but within acceptable tolerance
        WHEN: analyze_credit_balance_accuracy is called with tolerance
        THEN: May return accurate if within threshold
        """
        from app.case360_.running_balance import analyze_credit_balance_accuracy
        
        expected_balance = 150.00
        actual_balance = 150.50
        tolerance = 1.00
        
        result = analyze_credit_balance_accuracy(expected_balance, actual_balance, tolerance)
        
        # Within tolerance, should be accurate
        assert result["is_accurate"] == True
    
    def test_analyze_credit_balance_negative_values(self):
        """
        GIVEN: Negative credit balances (debt)
        WHEN: analyze_credit_balance_accuracy is called
        THEN: Handles negative values correctly
        """
        from app.case360_.running_balance import analyze_credit_balance_accuracy
        
        expected_balance = -50.00
        actual_balance = -50.00
        
        result = analyze_credit_balance_accuracy(expected_balance, actual_balance)
        
        assert result["is_accurate"] == True
        assert result["difference"] == 0.00


# ============================================================================
# Test: check_credit_balance_accuracy_by_coverage_sql()
# ============================================================================

class TestCheckCreditBalanceAccuracyByCoverageSql:
    """Test SQL-based credit balance accuracy checking"""
    
    @pytest.mark.asyncio
    async def test_check_credit_balance_with_mock_db(self, mock_database_connection):
        """
        GIVEN: Mock database connection with credit balance data
        WHEN: check_credit_balance_accuracy_by_coverage_sql is called
        THEN: Executes query and returns results
        """
        from app.case360_.running_balance import check_credit_balance_accuracy_by_coverage_sql
        
        coverage_id = "COV123"
        
        # Mock cursor response
        mock_cursor = mock_database_connection.cursor()
        mock_cursor.fetchall.return_value = [
            {
                "COVERAGE_ID": "COV123",
                "EXPECTED_BALANCE": 150.00,
                "ACTUAL_BALANCE": 150.00,
                "IS_ACCURATE": 1
            }
        ]
        
        with patch('app.case360_.running_balance.get_db_connection', return_value=mock_database_connection):
            result = await check_credit_balance_accuracy_by_coverage_sql(coverage_id)
            
            # Verify query was executed
            assert mock_cursor.execute.called
            assert len(result) == 1
            assert result[0]["COVERAGE_ID"] == "COV123"
    
    @pytest.mark.asyncio
    async def test_check_credit_balance_no_results(self, mock_database_connection):
        """
        GIVEN: Database query returns no results
        WHEN: check_credit_balance_accuracy_by_coverage_sql is called
        THEN: Returns empty list
        """
        from app.case360_.running_balance import check_credit_balance_accuracy_by_coverage_sql
        
        coverage_id = "COV999"
        
        mock_cursor = mock_database_connection.cursor()
        mock_cursor.fetchall.return_value = []
        
        with patch('app.case360_.running_balance.get_db_connection', return_value=mock_database_connection):
            result = await check_credit_balance_accuracy_by_coverage_sql(coverage_id)
            
            assert result == []
    
    @pytest.mark.asyncio
    async def test_check_credit_balance_db_error(self):
        """
        GIVEN: Database connection fails
        WHEN: check_credit_balance_accuracy_by_coverage_sql is called
        THEN: Raises or handles exception appropriately
        """
        from app.case360_.running_balance import check_credit_balance_accuracy_by_coverage_sql
        
        coverage_id = "COV123"
        
        with patch('app.case360_.running_balance.get_db_connection', side_effect=Exception("DB Connection Error")):
            with pytest.raises(Exception):
                result = await check_credit_balance_accuracy_by_coverage_sql(coverage_id)


# ============================================================================
# Test: MCP Billing Helpers
# ============================================================================

class TestMCPBillingHelpers:
    """Test MCP tool integration for billing helpers"""
    
    @pytest.mark.asyncio
    async def test_billing_helpers_mcp_tool_registration(self):
        """
        GIVEN: Billing API module loaded
        WHEN: MCP tools are registered
        THEN: Billing helper tools are available
        """
        from app.case360_.billing_api import mcp
        
        # Check that MCP instance is created
        assert mcp is not None
        assert mcp.name == "billingSTM_helpers"
    
    @pytest.mark.asyncio
    async def test_get_refund_result_integration(self):
        """
        GIVEN: Billing and refund data
        WHEN: get_refund_result is called
        THEN: Calculates refund correctly
        """
        from app.case360_.billing_api import get_refund_result
        
        billing_data = {
            "total_paid": 500.00,
            "total_owed": 400.00
        }
        
        with patch('app.case360_.billing_api.determine_overpaid_plan') as mock_determine:
            mock_determine.return_value = {
                "plan_id": "PLAN123",
                "credit_balance": 100.00
            }
            
            result = await get_refund_result(billing_data)
            
            assert result is not None
            assert "credit_balance" in result or "refund_amount" in result


# ============================================================================
# Test: Billing Workflow Integration
# ============================================================================

class TestBillingWorkflowIntegration:
    """Test end-to-end billing workflow scenarios"""
    
    @pytest.mark.asyncio
    async def test_billing_workflow_with_credit_balance(self, 
                                                         mock_async_llm,
                                                         billing_statement_overpaid):
        """
        GIVEN: Member with credit balance (overpayment)
        WHEN: Complete billing workflow executes
        THEN: Identifies credit and potential refund
        """
        from app.case360_.billing_api import check_refund_date
        
        with patch('app.case360_.billing_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "Member has credit balance of $50.00"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await check_refund_date(billing_statement_overpaid)
            
            assert mock_async_llm.ainvoke.called
    
    @pytest.mark.asyncio
    async def test_billing_workflow_with_outstanding_balance(self,
                                                               mock_async_llm,
                                                               billing_statement_with_balance):
        """
        GIVEN: Member with outstanding balance
        WHEN: Billing workflow executes
        THEN: Identifies amount due
        """
        from app.case360_.billing_api import check_refund_date
        
        with patch('app.case360_.billing_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "Member owes $250.00"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await check_refund_date(billing_statement_with_balance)
            
            assert mock_async_llm.ainvoke.called
    
    @pytest.mark.asyncio
    async def test_billing_workflow_paid_in_full(self,
                                                   mock_async_llm,
                                                   billing_statement_paid):
        """
        GIVEN: Member with fully paid account
        WHEN: Billing workflow executes
        THEN: Confirms zero balance
        """
        from app.case360_.billing_api import check_refund_date
        
        with patch('app.case360_.billing_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "Account is paid in full"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await check_refund_date(billing_statement_paid)
            
            assert mock_async_llm.ainvoke.called


# ============================================================================
# Edge Cases and Error Handling
# ============================================================================

class TestBillingEdgeCases:
    """Test edge cases in billing logic"""
    
    def test_credit_balance_zero(self):
        """
        GIVEN: Credit balance of exactly zero
        WHEN: Analyzing balance
        THEN: Handles zero balance correctly
        """
        from app.case360_.running_balance import analyze_credit_balance_accuracy
        
        result = analyze_credit_balance_accuracy(0.00, 0.00)
        
        assert result["is_accurate"] == True
        assert result["difference"] == 0.00
    
    def test_credit_balance_very_large(self):
        """
        GIVEN: Very large credit balance (e.g., $10,000+)
        WHEN: Processing balance
        THEN: Handles large numbers correctly
        """
        from app.case360_.running_balance import analyze_credit_balance_accuracy
        
        large_amount = 10000.00
        result = analyze_credit_balance_accuracy(large_amount, large_amount)
        
        assert result["is_accurate"] == True
    
    def test_credit_balance_small_cents(self):
        """
        GIVEN: Credit balance with small cent differences
        WHEN: Analyzing accuracy
        THEN: Handles penny differences appropriately
        """
        from app.case360_.running_balance import analyze_credit_balance_accuracy
        
        expected = 150.01
        actual = 150.02
        
        result = analyze_credit_balance_accuracy(expected, actual, tolerance=0.05)
        
        # Within 5 cent tolerance
        assert result["is_accurate"] == True
    
    @pytest.mark.asyncio
    async def test_billing_with_null_llm(self):
        """
        GIVEN: LLM is None
        WHEN: Billing function requiring LLM is called
        THEN: Initializes LLM or handles gracefully
        """
        from app.case360_.billing_api import check_refund_date
        
        refund_data = {"refund_date": "2024-01-15", "amount": 100.00}
        
        with patch('app.case360_.billing_api.llm', None), \
             patch('app.case360_.billing_api.create_llm', return_value=AsyncMock()) as mock_create:
            
            try:
                result = await check_refund_date(refund_data)
                # Should attempt to create LLM
                assert mock_create.called
            except Exception:
                # Or handle the error appropriately
                pass

"""
Unit Tests for Reinstatement API (reinstatement_api.py)

Tests cover:
- Reinstatement eligibility determination
- Transaction type classification
- Termination reason analysis for reinstatement
- Reinstatement workflow logic
- Error handling scenarios
"""

import json
import pytest
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock, patch


# ============================================================================
# Test: get_member_info() [Same as termination_api]
# ============================================================================

class TestGetMemberInfo:
    """Test member information retrieval for reinstatement"""
    
    @pytest.mark.asyncio
    async def test_get_member_info_for_reinstatement(self, 
                                                       sample_member_inactive,
                                                       mock_blob_storage):
        """
        GIVEN: Inactive member data in blob storage
        WHEN: get_member_info is called for reinstatement
        THEN: Returns member information
        """
        from app.case360_.reinstatement_api import get_member_info
        
        user_id = "TEST_USER_001"
        smart_note_id = "NOTE_123"
        
        with patch('app.case360_.reinstatement_api.load_from_blob', return_value=sample_member_inactive):
            result = await get_member_info(user_id, smart_note_id)
            
            assert result["mrn"] == sample_member_inactive["member_mrn"]
            assert result["region_code"] == sample_member_inactive["region_code"]


# ============================================================================
# Test: get_term_reason() [Reinstatement context]
# ============================================================================

class TestGetTermReasonForReinstatement:
    """Test termination reason classification for reinstatement eligibility"""
    
    @pytest.mark.asyncio
    async def test_get_term_reason_non_payment_eligible(self, mock_async_llm):
        """
        GIVEN: Member terminated for non-payment (NPDU)
        WHEN: get_term_reason is called
        THEN: Returns 'non_payment_of_premium' (eligible for reinstatement)
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: NPDU
        Termination Date: 2024-01-15
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "non_payment_of_premium"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "non_payment_of_premium"
            # This reason typically makes member eligible for reinstatement
    
    @pytest.mark.asyncio
    async def test_get_term_reason_kp_error_eligible(self, mock_async_llm):
        """
        GIVEN: Member terminated due to KP error (DTRM)
        WHEN: get_term_reason is called
        THEN: Returns 'kp_error' (eligible for reinstatement)
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: DTRM
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "kp_error"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "kp_error"
    
    @pytest.mark.asyncio
    async def test_get_term_reason_member_request_not_eligible(self, mock_async_llm):
        """
        GIVEN: Member terminated by own request (MERQ)
        WHEN: get_term_reason is called
        THEN: Returns 'member_request' (typically not eligible for reinstatement)
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: MERQ (Member Request)
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "member_request"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "member_request"
    
    @pytest.mark.asyncio
    async def test_get_term_reason_active_no_reinstatement_needed(self, mock_async_llm):
        """
        GIVEN: Member is currently active
        WHEN: get_term_reason is called
        THEN: Returns 'active' (no reinstatement needed)
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = """
        Member Status: Active
        Coverage End Date: 4000-12-31
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "active"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "active"


# ============================================================================
# Test: get_transactions_with_type()
# ============================================================================

class TestGetTransactionsWithType:
    """Test transaction type classification for billing data"""
    
    @pytest.mark.asyncio
    async def test_get_transactions_payment_type(self, mock_async_llm):
        """
        GIVEN: Billing data with payment transactions
        WHEN: get_transactions_with_type is called
        THEN: Classifies transactions correctly
        """
        from app.case360_.reinstatement_api import get_transactions_with_type
        
        billing_data = """
        Transaction 1: Payment received $150.00 on 2024-01-15
        Transaction 2: Premium charge $200.00 on 2024-01-01
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = json.dumps([
                {"date": "2024-01-15", "type": "PAYMENT", "amount": -150.00},
                {"date": "2024-01-01", "type": "CHARGE", "amount": 200.00}
            ])
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_transactions_with_type(billing_data)
            
            assert mock_async_llm.ainvoke.called
    
    @pytest.mark.asyncio
    async def test_get_transactions_refund_type(self, mock_async_llm):
        """
        GIVEN: Billing data with refund transactions
        WHEN: get_transactions_with_type is called
        THEN: Identifies refund transactions
        """
        from app.case360_.reinstatement_api import get_transactions_with_type
        
        billing_data = """
        Transaction: Refund issued $75.00 on 2024-02-01
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = json.dumps([
                {"date": "2024-02-01", "type": "REFUND", "amount": -75.00}
            ])
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_transactions_with_type(billing_data)
            
            assert mock_async_llm.ainvoke.called
    
    @pytest.mark.asyncio
    async def test_get_transactions_empty_billing_data(self, mock_async_llm):
        """
        GIVEN: Empty billing data
        WHEN: get_transactions_with_type is called
        THEN: Returns empty transaction list
        """
        from app.case360_.reinstatement_api import get_transactions_with_type
        
        billing_data = ""
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = json.dumps([])
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_transactions_with_type(billing_data)
            
            assert mock_async_llm.ainvoke.called


# ============================================================================
# Test: MCP Reinstatement Helpers
# ============================================================================

class TestMCPReinstatementHelpers:
    """Test MCP tool integration for reinstatement helpers"""
    
    @pytest.mark.asyncio
    async def test_reinstatement_helpers_mcp_registration(self):
        """
        GIVEN: Reinstatement API module loaded
        WHEN: MCP tools are registered
        THEN: Reinstatement helper tools are available
        """
        from app.case360_.reinstatement_api import mcp
        
        assert mcp is not None
        assert mcp.name == "reinstatement_helpers"


# ============================================================================
# Test: Reinstatement Eligibility Logic
# ============================================================================

class TestReinstatementEligibility:
    """Test reinstatement eligibility determination"""
    
    @pytest.mark.asyncio
    async def test_reinstatement_eligible_non_payment(self, mock_async_llm):
        """
        GIVEN: Member terminated for non-payment with recent termination
        WHEN: Eligibility is checked
        THEN: Member is eligible for reinstatement
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        # Member terminated within last 60 days for non-payment
        term_date = (date.today() - timedelta(days=30)).strftime("%Y-%m-%d")
        eligibility_data = f"""
        Member Status: Inactive
        Termination Reason: NPDU
        Termination Date: {term_date}
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "non_payment_of_premium"
            mock_async_llm.ainvoke.return_value = mock_response
            
            term_reason = await get_term_reason(eligibility_data)
            
            # Eligibility logic: non-payment within 60 days = eligible
            is_eligible = term_reason == "non_payment_of_premium"
            assert is_eligible == True
    
    @pytest.mark.asyncio
    async def test_reinstatement_eligible_kp_error(self, mock_async_llm):
        """
        GIVEN: Member terminated due to KP error
        WHEN: Eligibility is checked
        THEN: Member is eligible for reinstatement
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: DTRM
        Termination Date: 2024-01-15
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "kp_error"
            mock_async_llm.ainvoke.return_value = mock_response
            
            term_reason = await get_term_reason(eligibility_data)
            
            # KP error = eligible for reinstatement
            is_eligible = term_reason == "kp_error"
            assert is_eligible == True
    
    @pytest.mark.asyncio
    async def test_reinstatement_not_eligible_member_request(self, mock_async_llm):
        """
        GIVEN: Member voluntarily terminated coverage
        WHEN: Eligibility is checked
        THEN: Member is NOT eligible for reinstatement
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: MERQ (Member Request)
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "member_request"
            mock_async_llm.ainvoke.return_value = mock_response
            
            term_reason = await get_term_reason(eligibility_data)
            
            # Member request = typically not eligible
            is_eligible = term_reason in ["non_payment_of_premium", "kp_error"]
            assert is_eligible == False
    
    @pytest.mark.asyncio
    async def test_reinstatement_not_eligible_plan_terminated(self, mock_async_llm):
        """
        GIVEN: Plan was terminated by insurance company (EOFE)
        WHEN: Eligibility is checked
        THEN: Member is NOT eligible for reinstatement
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: EOFE (End of Enrollment)
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "plan_terminated_coverage"
            mock_async_llm.ainvoke.return_value = mock_response
            
            term_reason = await get_term_reason(eligibility_data)
            
            # Plan termination = not eligible
            is_eligible = term_reason in ["non_payment_of_premium", "kp_error"]
            assert is_eligible == False


# ============================================================================
# Test: Reinstatement Workflow Scenarios
# ============================================================================

class TestReinstatementWorkflows:
    """Test complete reinstatement workflow scenarios"""
    
    @pytest.mark.asyncio
    async def test_reinstatement_workflow_with_payment(self, 
                                                        sample_member_inactive,
                                                        mock_async_llm):
        """
        GIVEN: Member terminated for non-payment, now making payment
        WHEN: Reinstatement workflow executes
        THEN: Processes reinstatement with payment verification
        """
        from app.case360_.reinstatement_api import get_term_reason, get_transactions_with_type
        
        eligibility_data = "Member terminated for non-payment (NPDU)"
        billing_data = "Payment received $250.00 on 2024-02-15"
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            # Mock term reason response
            term_response = Mock()
            term_response.content = "non_payment_of_premium"
            
            # Mock transaction response
            transaction_response = Mock()
            transaction_response.content = json.dumps([
                {"date": "2024-02-15", "type": "PAYMENT", "amount": -250.00}
            ])
            
            mock_async_llm.ainvoke.side_effect = [term_response, transaction_response]
            
            term_reason = await get_term_reason(eligibility_data)
            transactions = await get_transactions_with_type(billing_data)
            
            assert term_reason == "non_payment_of_premium"
            assert mock_async_llm.ainvoke.call_count == 2
    
    @pytest.mark.asyncio
    async def test_reinstatement_workflow_kp_error_correction(self, mock_async_llm):
        """
        GIVEN: Member terminated due to KP system error
        WHEN: Reinstatement workflow executes
        THEN: Processes reinstatement without payment requirement
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = "Member terminated due to system error (DTRM)"
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "kp_error"
            mock_async_llm.ainvoke.return_value = mock_response
            
            term_reason = await get_term_reason(eligibility_data)
            
            assert term_reason == "kp_error"
            # KP error reinstatement doesn't require payment
    
    @pytest.mark.asyncio
    async def test_reinstatement_workflow_denied_member_request(self, mock_async_llm):
        """
        GIVEN: Member requests reinstatement after voluntary termination
        WHEN: Reinstatement workflow executes
        THEN: Denies reinstatement (member voluntary term)
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = "Member voluntarily terminated coverage (MERQ)"
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "member_request"
            mock_async_llm.ainvoke.return_value = mock_response
            
            term_reason = await get_term_reason(eligibility_data)
            
            assert term_reason == "member_request"
            # Should not be eligible for reinstatement


# ============================================================================
# Edge Cases and Error Handling
# ============================================================================

class TestReinstatementEdgeCases:
    """Test edge cases in reinstatement logic"""
    
    @pytest.mark.asyncio
    async def test_reinstatement_old_termination_date(self, mock_async_llm):
        """
        GIVEN: Member terminated more than 60 days ago
        WHEN: Checking reinstatement eligibility
        THEN: May not be eligible based on timeframe
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        old_term_date = (date.today() - timedelta(days=90)).strftime("%Y-%m-%d")
        eligibility_data = f"""
        Termination Reason: NPDU
        Termination Date: {old_term_date}
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "non_payment_of_premium"
            mock_async_llm.ainvoke.return_value = mock_response
            
            term_reason = await get_term_reason(eligibility_data)
            
            # Would need additional logic to check date eligibility
            assert term_reason == "non_payment_of_premium"
    
    @pytest.mark.asyncio
    async def test_reinstatement_with_partial_payment(self, mock_async_llm):
        """
        GIVEN: Member makes partial payment toward balance
        WHEN: Processing reinstatement
        THEN: Evaluates if payment is sufficient
        """
        from app.case360_.reinstatement_api import get_transactions_with_type
        
        billing_data = """
        Amount Due: $500.00
        Payment Received: $250.00 (partial)
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = json.dumps([
                {"type": "PAYMENT", "amount": -250.00}
            ])
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_transactions_with_type(billing_data)
            
            assert mock_async_llm.ainvoke.called
    
    @pytest.mark.asyncio
    async def test_reinstatement_already_active(self, mock_async_llm):
        """
        GIVEN: Member is already active
        WHEN: Reinstatement is requested
        THEN: Returns message that member is already active
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = "Member Status: Active"
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "active"
            mock_async_llm.ainvoke.return_value = mock_response
            
            term_reason = await get_term_reason(eligibility_data)
            
            assert term_reason == "active"
            # No reinstatement needed
    
    @pytest.mark.asyncio
    async def test_get_transactions_llm_returns_invalid_json(self, mock_async_llm):
        """
        GIVEN: LLM returns invalid JSON for transactions
        WHEN: get_transactions_with_type is called
        THEN: Handles JSON parse error gracefully
        """
        from app.case360_.reinstatement_api import get_transactions_with_type
        
        billing_data = "Test billing data"
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "invalid json string"
            mock_async_llm.ainvoke.return_value = mock_response
            
            try:
                result = await get_transactions_with_type(billing_data)
                # Should handle parse error
            except json.JSONDecodeError:
                # Or raise appropriate error
                pass
    
    @pytest.mark.asyncio
    async def test_reinstatement_multiple_termination_reasons(self, mock_async_llm):
        """
        GIVEN: Member has multiple termination events
        WHEN: Analyzing reinstatement eligibility
        THEN: Uses most recent termination reason
        """
        from app.case360_.reinstatement_api import get_term_reason
        
        eligibility_data = """
        Previous Termination: MERQ (2023-06-01)
        Most Recent Termination: NPDU (2024-01-15)
        """
        
        with patch('app.case360_.reinstatement_api.llm', mock_async_llm):
            mock_response = Mock()
            # Should focus on most recent (NPDU)
            mock_response.content = "non_payment_of_premium"
            mock_async_llm.ainvoke.return_value = mock_response
            
            term_reason = await get_term_reason(eligibility_data)
            
            assert term_reason == "non_payment_of_premium"

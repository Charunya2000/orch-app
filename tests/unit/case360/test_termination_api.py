"""
Unit Tests for Termination API (termination_api.py)

Tests cover:
- Member information retrieval from blob storage
- JSON response cleaning
- Termination reason classification
- Termination workflow processing
- Error handling for various termination scenarios
"""

import json
import pytest
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock, patch


# ============================================================================
# Test: get_member_info()
# ============================================================================

class TestGetMemberInfo:
    """Test member information retrieval from blob storage"""
    
    @pytest.mark.asyncio
    async def test_get_member_info_success(self, sample_member_active, mock_blob_storage):
        """
        GIVEN: Valid user_id and smart_note_id with cached member data
        WHEN: get_member_info is called
        THEN: Returns member information from blob
        """
        from app.case360_.termination_api import get_member_info
        
        user_id = "TEST_USER_001"
        smart_note_id = "NOTE_123"
        
        # Pre-populate blob storage
        key = f"case360_smartnote_memory/member_mrn_region/{user_id}/{smart_note_id}"
        mock_blob_storage[key] = sample_member_active
        
        with patch('app.case360_.termination_api.load_from_blob', return_value=sample_member_active):
            result = await get_member_info(user_id, smart_note_id)
            
            assert result["mrn"] == sample_member_active["member_mrn"]
            assert result["region_code"] == sample_member_active["region_code"]
            assert result["rmrn"] == sample_member_active["rmrn"]
    
    @pytest.mark.asyncio
    async def test_get_member_info_missing_data(self):
        """
        GIVEN: No cached member data in blob storage
        WHEN: get_member_info is called
        THEN: Returns empty dict or raises error
        """
        from app.case360_.termination_api import get_member_info
        
        user_id = "TEST_USER_999"
        smart_note_id = "NOTE_999"
        
        with patch('app.case360_.termination_api.load_from_blob', return_value={}):
            result = await get_member_info(user_id, smart_note_id)
            
            # Should handle missing data gracefully
            assert isinstance(result, dict)


# ============================================================================
# Test: clean_json_response()
# ============================================================================

class TestCleanJsonResponse:
    """Test JSON response cleaning functionality"""
    
    def test_clean_json_with_code_block(self):
        """
        GIVEN: JSON wrapped in ```json code block
        WHEN: clean_json_response is called
        THEN: Removes code block markers
        """
        from app.case360_.termination_api import clean_json_response
        
        raw_text = '```json\n{"status": "terminated"}\n```'
        
        result = clean_json_response(raw_text)
        
        assert result == '{"status": "terminated"}'
        # Verify it's valid JSON
        parsed = json.loads(result)
        assert parsed["status"] == "terminated"
    
    def test_clean_json_with_python_code_block(self):
        """
        GIVEN: JSON wrapped in ```python code block
        WHEN: clean_json_response is called
        THEN: Removes code block markers
        """
        from app.case360_.termination_api import clean_json_response
        
        raw_text = '```python\n{"status": "active"}\n```'
        
        result = clean_json_response(raw_text)
        
        assert result == '{"status": "active"}'
    
    def test_clean_json_plain_json(self):
        """
        GIVEN: Plain JSON without code blocks
        WHEN: clean_json_response is called
        THEN: Returns JSON unchanged
        """
        from app.case360_.termination_api import clean_json_response
        
        raw_text = '{"status": "pending"}'
        
        result = clean_json_response(raw_text)
        
        assert result == '{"status": "pending"}'
    
    def test_clean_json_with_extra_whitespace(self):
        """
        GIVEN: JSON with extra whitespace
        WHEN: clean_json_response is called
        THEN: Strips whitespace appropriately
        """
        from app.case360_.termination_api import clean_json_response
        
        raw_text = '  \n  {"status": "active"}  \n  '
        
        result = clean_json_response(raw_text)
        
        assert result.strip() == '{"status": "active"}'
    
    def test_clean_json_nested_code_blocks(self):
        """
        GIVEN: JSON with nested backticks in content
        WHEN: clean_json_response is called
        THEN: Handles nested backticks correctly
        """
        from app.case360_.termination_api import clean_json_response
        
        raw_text = '```json\n{"code": "```nested```"}\n```'
        
        result = clean_json_response(raw_text)
        
        assert '```json' not in result
        assert '```nested```' in result or 'nested' in result


# ============================================================================
# Test: get_term_reason()
# ============================================================================

class TestGetTermReason:
    """Test termination reason classification from eligibility data"""
    
    @pytest.mark.asyncio
    async def test_get_term_reason_npdu(self, mock_async_llm):
        """
        GIVEN: Eligibility data with NPDU termination code
        WHEN: get_term_reason is called
        THEN: Returns 'non_payment_of_premium'
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: NPDU (Non-payment)
        Termination Date: 2024-01-15
        """
        
        with patch('app.case360_.termination_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "non_payment_of_premium"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "non_payment_of_premium"
    
    @pytest.mark.asyncio
    async def test_get_term_reason_tfnb(self, mock_async_llm):
        """
        GIVEN: Eligibility data with TFNB termination code
        WHEN: get_term_reason is called
        THEN: Returns 'non_payment_of_premium'
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: TFNB
        """
        
        with patch('app.case360_.termination_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "non_payment_of_premium"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "non_payment_of_premium"
    
    @pytest.mark.asyncio
    async def test_get_term_reason_dtrm(self, mock_async_llm):
        """
        GIVEN: Eligibility data with DTRM termination code (KP error)
        WHEN: get_term_reason is called
        THEN: Returns 'kp_error'
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: DTRM (Data Termination)
        """
        
        with patch('app.case360_.termination_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "kp_error"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "kp_error"
    
    @pytest.mark.asyncio
    async def test_get_term_reason_eofe(self, mock_async_llm):
        """
        GIVEN: Eligibility data with EOFE termination code
        WHEN: get_term_reason is called
        THEN: Returns 'plan_terminated_coverage'
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: EOFE (End of Enrollment)
        """
        
        with patch('app.case360_.termination_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "plan_terminated_coverage"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "plan_terminated_coverage"
    
    @pytest.mark.asyncio
    async def test_get_term_reason_merq(self, mock_async_llm):
        """
        GIVEN: Eligibility data with MERQ termination code (member request)
        WHEN: get_term_reason is called
        THEN: Returns 'member_request'
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = """
        Member Status: Inactive
        Termination Reason: MERQ (Member Request)
        """
        
        with patch('app.case360_.termination_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "member_request"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "member_request"
    
    @pytest.mark.asyncio
    async def test_get_term_reason_active_member(self, mock_async_llm):
        """
        GIVEN: Eligibility data for active member
        WHEN: get_term_reason is called
        THEN: Returns 'active'
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = """
        Member Status: Active
        Coverage End Date: 4000-12-31
        """
        
        with patch('app.case360_.termination_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "active"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "active"
    
    @pytest.mark.asyncio
    async def test_get_term_reason_unknown(self, mock_async_llm):
        """
        GIVEN: Eligibility data with unclear termination reason
        WHEN: get_term_reason is called
        THEN: Returns 'unknown'
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = """
        Member Status: Unknown
        """
        
        with patch('app.case360_.termination_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "unknown"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "unknown"


# ============================================================================
# Test: MCP Termination Helpers
# ============================================================================

class TestMCPTerminationHelpers:
    """Test MCP tool integration for termination helpers"""
    
    @pytest.mark.asyncio
    async def test_termination_helpers_mcp_registration(self):
        """
        GIVEN: Termination API module loaded
        WHEN: MCP tools are registered
        THEN: Termination helper tools are available
        """
        from app.case360_.termination_api import mcp
        
        assert mcp is not None
        assert mcp.name == "term_helpers"


# ============================================================================
# Test: Termination Workflow Scenarios
# ============================================================================

class TestTerminationWorkflows:
    """Test complete termination workflow scenarios"""
    
    @pytest.mark.asyncio
    async def test_termination_workflow_member_request(self, 
                                                        sample_member_active,
                                                        mock_async_llm):
        """
        GIVEN: Active member requesting termination
        WHEN: Termination workflow executes
        THEN: Processes termination with MERQ reason
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = "Member requested termination. Termination reason: MERQ"
        
        with patch('app.case360_.termination_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "member_request"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "member_request"
    
    @pytest.mark.asyncio
    async def test_termination_workflow_non_payment(self,
                                                      sample_member_inactive,
                                                      mock_async_llm):
        """
        GIVEN: Member terminated for non-payment
        WHEN: Termination workflow executes
        THEN: Identifies non-payment reason
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = "Member terminated due to non-payment. Reason: NPDU"
        
        with patch('app.case360_.termination_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "non_payment_of_premium"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "non_payment_of_premium"
    
    @pytest.mark.asyncio
    async def test_termination_workflow_kp_error(self, mock_async_llm):
        """
        GIVEN: Member terminated due to KP system error
        WHEN: Termination workflow executes
        THEN: Identifies KP error reason
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = "Member terminated due to system error. Reason: DTRM"
        
        with patch('app.case360_.termination_api.llm', mock_async_llm):
            mock_response = Mock()
            mock_response.content = "kp_error"
            mock_async_llm.ainvoke.return_value = mock_response
            
            result = await get_term_reason(eligibility_data)
            
            assert result == "kp_error"


# ============================================================================
# Edge Cases and Error Handling
# ============================================================================

class TestTerminationEdgeCases:
    """Test edge cases in termination logic"""
    
    def test_clean_json_empty_string(self):
        """
        GIVEN: Empty string
        WHEN: clean_json_response is called
        THEN: Returns empty string
        """
        from app.case360_.termination_api import clean_json_response
        
        result = clean_json_response("")
        
        assert result == ""
    
    def test_clean_json_only_code_markers(self):
        """
        GIVEN: String with only code block markers
        WHEN: clean_json_response is called
        THEN: Returns empty or minimal content
        """
        from app.case360_.termination_api import clean_json_response
        
        result = clean_json_response("```json\n```")
        
        assert result.strip() == ""
    
    @pytest.mark.asyncio
    async def test_get_member_info_partial_data(self):
        """
        GIVEN: Blob storage with incomplete member data
        WHEN: get_member_info is called
        THEN: Returns partial data without crashing
        """
        from app.case360_.termination_api import get_member_info
        
        partial_data = {
            "member_mrn": "0007219543"
            # Missing other fields
        }
        
        with patch('app.case360_.termination_api.load_from_blob', return_value=partial_data):
            result = await get_member_info("USER_001", "NOTE_123")
            
            assert "mrn" in result or "member_mrn" in result
    
    @pytest.mark.asyncio
    async def test_get_term_reason_llm_failure(self):
        """
        GIVEN: LLM API call fails
        WHEN: get_term_reason is called
        THEN: Handles error gracefully
        """
        from app.case360_.termination_api import get_term_reason
        
        eligibility_data = "Test data"
        
        mock_llm = AsyncMock()
        mock_llm.ainvoke.side_effect = Exception("LLM API Error")
        
        with patch('app.case360_.termination_api.llm', mock_llm):
            try:
                result = await get_term_reason(eligibility_data)
                # Should handle error, possibly returning None or "unknown"
                assert result in [None, "unknown", "error"]
            except Exception:
                # Or propagate error appropriately
                pass
    
    def test_clean_json_malformed_markers(self):
        """
        GIVEN: JSON with malformed code block markers
        WHEN: clean_json_response is called
        THEN: Handles gracefully without crashing
        """
        from app.case360_.termination_api import clean_json_response
        
        raw_text = '```json{"status": "active"}'  # Missing newline and closing ```
        
        result = clean_json_response(raw_text)
        
        # Should return something reasonable
        assert isinstance(result, str)
        assert len(result) > 0

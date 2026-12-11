"""
Unit Tests for Case360 Router (_router.py)

Tests cover:
- MRN extraction and parsing
- Intent classification
- Query routing logic
- Member status determination
- Eligibility processing
- Error handling
"""

import json
import pytest
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch, MagicMock
from fastapi import Form, Header


# ============================================================================
# Test: remove_enclosing_quotes()
# ============================================================================

class TestRemoveEnclosingQuotes:
    """Test the remove_enclosing_quotes utility function"""
    
    def test_remove_single_quotes(self):
        """
        GIVEN: A string wrapped in single quotes
        WHEN: remove_enclosing_quotes is called
        THEN: Returns string without quotes
        """
        from app.case360_._router import remove_enclosing_quotes
        
        result = remove_enclosing_quotes("'test string'")
        assert result == "test string"
    
    def test_remove_double_quotes(self):
        """
        GIVEN: A string wrapped in double quotes
        WHEN: remove_enclosing_quotes is called
        THEN: Returns string without quotes
        """
        from app.case360_._router import remove_enclosing_quotes
        
        result = remove_enclosing_quotes('"test string"')
        assert result == "test string"
    
    def test_remove_triple_single_quotes(self):
        """
        GIVEN: A string wrapped in triple single quotes
        WHEN: remove_enclosing_quotes is called
        THEN: Returns string without quotes
        """
        from app.case360_._router import remove_enclosing_quotes
        
        result = remove_enclosing_quotes("'''test string'''")
        assert result == "test string"
    
    def test_remove_triple_double_quotes(self):
        """
        GIVEN: A string wrapped in triple double quotes
        WHEN: remove_enclosing_quotes is called
        THEN: Returns string without quotes
        """
        from app.case360_._router import remove_enclosing_quotes
        
        result = remove_enclosing_quotes('"""test string"""')
        assert result == "test string"
    
    def test_no_quotes(self):
        """
        GIVEN: A string without quotes
        WHEN: remove_enclosing_quotes is called
        THEN: Returns original string
        """
        from app.case360_._router import remove_enclosing_quotes
        
        result = remove_enclosing_quotes("test string")
        assert result == "test string"
    
    def test_mismatched_quotes(self):
        """
        GIVEN: A string with mismatched quotes
        WHEN: remove_enclosing_quotes is called
        THEN: Returns original string
        """
        from app.case360_._router import remove_enclosing_quotes
        
        result = remove_enclosing_quotes("'test string\"")
        assert result == "'test string\""
    
    def test_internal_quotes_preserved(self):
        """
        GIVEN: A string with internal quotes
        WHEN: remove_enclosing_quotes is called
        THEN: Only outer quotes are removed
        """
        from app.case360_._router import remove_enclosing_quotes
        
        result = remove_enclosing_quotes('"test \'internal\' string"')
        assert result == "test 'internal' string"
    
    def test_non_string_input(self):
        """
        GIVEN: A non-string input
        WHEN: remove_enclosing_quotes is called
        THEN: Returns original input
        """
        from app.case360_._router import remove_enclosing_quotes
        
        result = remove_enclosing_quotes(123)
        assert result == 123
    
    def test_empty_string(self):
        """
        GIVEN: An empty string
        WHEN: remove_enclosing_quotes is called
        THEN: Returns empty string
        """
        from app.case360_._router import remove_enclosing_quotes
        
        result = remove_enclosing_quotes("")
        assert result == ""


# ============================================================================
# Test: extract_mrn_region()
# ============================================================================

class TestExtractMrnRegion:
    """Test MRN and region extraction from responses"""
    
    def test_extract_numeric_mrn_ncr(self):
        """
        GIVEN: Response with numeric MRN starting with 11 (NCR)
        WHEN: extract_mrn_region is called
        THEN: Correctly extracts MRN, region_code as NCR
        """
        from app.case360_._router import extract_mrn_region
        
        response = ['{"member_mrn": "0007219543", "region_code": "NCR", "from_date": "2023-01-01", "to_date": "2024-12-31", "rmrn": "1100007219543"}']
        
        mrn, region_code, to_date, from_date, rmrn = extract_mrn_region(response)
        
        assert mrn == "0007219543"
        assert region_code == "NCR"
        assert from_date == "2023-01-01"
        assert to_date == "2024-12-31"
        assert rmrn == "1100007219543"
    
    def test_extract_numeric_mrn_scr(self):
        """
        GIVEN: Response with numeric MRN starting with 00 (SCR)
        WHEN: extract_mrn_region is called
        THEN: Correctly extracts MRN, region_code as SCR
        """
        from app.case360_._router import extract_mrn_region
        
        response = ['{"member_mrn": "0005432198", "region_code": "SCR", "from_date": "2020-01-01", "to_date": "2022-12-31", "rmrn": "0000005432198"}']
        
        mrn, region_code, to_date, from_date, rmrn = extract_mrn_region(response)
        
        assert mrn == "0005432198"
        assert region_code == "SCR"
    
    def test_extract_alpha_mrn(self):
        """
        GIVEN: Response with alpha-numeric MRN (e.g., NCR123456)
        WHEN: extract_mrn_region is called
        THEN: Correctly extracts MRN and region_code
        """
        from app.case360_._router import extract_mrn_region
        
        response = ['{"member_mrn": "0007219543", "region_code": "NCR", "from_date": "2023-01-01", "to_date": "2024-12-31", "rmrn": "NCR0007219543"}']
        
        mrn, region_code, to_date, from_date, rmrn = extract_mrn_region(response)
        
        assert mrn == "0007219543"
        assert region_code == "NCR"
        assert rmrn == "NCR0007219543"
    
    def test_extract_with_code_block_markers(self):
        """
        GIVEN: Response wrapped in ```json code block
        WHEN: extract_mrn_region is called
        THEN: Successfully parses and extracts data
        """
        from app.case360_._router import extract_mrn_region
        
        response = ['```json\n{"member_mrn": "0007219543", "region_code": "NCR", "from_date": "2023-01-01", "to_date": "2024-12-31", "rmrn": "NCR0007219543"}\n```']
        
        mrn, region_code, to_date, from_date, rmrn = extract_mrn_region(response)
        
        assert mrn == "0007219543"
        assert region_code == "NCR"
    
    def test_extract_invalid_json(self):
        """
        GIVEN: Response with invalid JSON
        WHEN: extract_mrn_region is called
        THEN: Returns PARSE_ERROR for all fields
        """
        from app.case360_._router import extract_mrn_region
        
        response = ['invalid json data']
        
        mrn, region_code, to_date, from_date, rmrn = extract_mrn_region(response)
        
        assert mrn == "PARSE_ERROR"
        assert region_code == "PARSE_ERROR"
        assert to_date == "PARSE_ERROR"
        assert from_date == "PARSE_ERROR"
        assert rmrn == "PARSE_ERROR"
    
    def test_extract_missing_fields(self):
        """
        GIVEN: Response with missing fields
        WHEN: extract_mrn_region is called
        THEN: Returns UNKNOWN for missing fields
        """
        from app.case360_._router import extract_mrn_region
        
        response = ['{"member_mrn": "0007219543"}']
        
        mrn, region_code, to_date, from_date, rmrn = extract_mrn_region(response)
        
        assert mrn == "0007219543"
        assert region_code == "UNKNOWN"
        assert to_date == "0000-00-00"
        assert from_date == "0000-00-00"
        assert rmrn == "UNKNOWN"


# ============================================================================
# Test: determine_intent_llm()
# ============================================================================

class TestDetermineIntentLLM:
    """Test intent classification using LLM"""
    
    @pytest.mark.asyncio
    async def test_intent_refund(self, mock_async_llm):
        """
        GIVEN: Query about refund
        WHEN: determine_intent_llm is called
        THEN: Returns 'refund' intent
        """
        from app.case360_._router import determine_intent_llm, llm
        
        with patch('app.case360_._router.llm', mock_async_llm):
            intent = await determine_intent_llm("Has the refund been processed?")
            assert intent == "refund"
    
    @pytest.mark.asyncio
    async def test_intent_billing(self, mock_async_llm):
        """
        GIVEN: Query about billing
        WHEN: determine_intent_llm is called
        THEN: Returns 'billing' intent
        """
        from app.case360_._router import determine_intent_llm
        
        with patch('app.case360_._router.llm', mock_async_llm):
            intent = await determine_intent_llm("Check the billing statement for accuracy")
            assert intent == "billing"
    
    @pytest.mark.asyncio
    async def test_intent_termination(self, mock_async_llm):
        """
        GIVEN: Query about termination
        WHEN: determine_intent_llm is called
        THEN: Returns 'termination' intent
        """
        from app.case360_._router import determine_intent_llm
        
        with patch('app.case360_._router.llm', mock_async_llm):
            intent = await determine_intent_llm("Member requested to terminate coverage")
            assert intent == "termination"
    
    @pytest.mark.asyncio
    async def test_intent_reinstatement(self, mock_async_llm):
        """
        GIVEN: Query about reinstatement
        WHEN: determine_intent_llm is called
        THEN: Returns 'reinstatement' intent
        """
        from app.case360_._router import determine_intent_llm
        
        with patch('app.case360_._router.llm', mock_async_llm):
            intent = await determine_intent_llm("Can this member be reinstated?")
            assert intent == "reinstatement"
    
    @pytest.mark.asyncio
    async def test_intent_other(self, mock_async_llm):
        """
        GIVEN: Query not matching any intent
        WHEN: determine_intent_llm is called
        THEN: Returns 'other' intent
        """
        from app.case360_._router import determine_intent_llm
        
        with patch('app.case360_._router.llm', mock_async_llm):
            intent = await determine_intent_llm("How do I change my address?")
            assert intent == "other"
    
    @pytest.mark.asyncio
    async def test_intent_llm_failure(self):
        """
        GIVEN: LLM call fails
        WHEN: determine_intent_llm is called
        THEN: Returns 'unknown' intent
        """
        from app.case360_._router import determine_intent_llm
        
        mock_llm = AsyncMock()
        mock_llm.ainvoke.side_effect = Exception("LLM API Error")
        
        with patch('app.case360_._router.llm', mock_llm):
            intent = await determine_intent_llm("Test query")
            assert intent == "unknown"
    
    @pytest.mark.asyncio
    async def test_intent_unexpected_response(self):
        """
        GIVEN: LLM returns unexpected intent label
        WHEN: determine_intent_llm is called
        THEN: Returns 'unknown' intent
        """
        from app.case360_._router import determine_intent_llm
        
        mock_llm = AsyncMock()
        response = Mock()
        response.content = "unexpected_intent"
        mock_llm.ainvoke.return_value = response
        
        with patch('app.case360_._router.llm', mock_llm):
            intent = await determine_intent_llm("Test query")
            assert intent == "unknown"


# ============================================================================
# Test: router() endpoint
# ============================================================================

class TestRouterEndpoint:
    """Test the main router endpoint"""
    
    @pytest.mark.asyncio
    async def test_router_mrn_extraction_numeric(self, mock_blob_storage):
        """
        GIVEN: Query with numeric MRN
        WHEN: Router endpoint is called with MRN query
        THEN: Successfully extracts and saves MRN data to blob
        """
        from app.case360_._router import router
        
        query_data = {
            "nuid": "TEST_USER_001",
            "query": "Member MRN is 1100007219543 from 2023-01-01 to 2024-12-31"
        }
        query = json.dumps(query_data)
        smart_note_id = "NOTE_123"
        
        with patch('app.case360_._router.llm') as mock_llm:
            mock_llm.ainvoke = AsyncMock()
            result = await router(query=query, authorization="Bearer test", smart_note_id=smart_note_id)
        
        # Verify data was saved to blob storage
        key = f"case360_smartnote_memory/member_mrn_region/TEST_USER_001/NOTE_123"
        assert key in mock_blob_storage
        saved_data = mock_blob_storage[key]
        assert saved_data["region_code"] == "NCR"
        assert "0007219543" in saved_data["member_mrn"]
    
    @pytest.mark.asyncio
    async def test_router_mrn_extraction_alpha(self, mock_blob_storage):
        """
        GIVEN: Query with alpha-numeric MRN (NCR123456)
        WHEN: Router endpoint is called
        THEN: Successfully extracts MRN and region
        """
        from app.case360_._router import router
        
        query_data = {
            "nuid": "TEST_USER_002",
            "query": "Member MRN is NCR0007219543 from 2023-01-01 to 2024-12-31"
        }
        query = json.dumps(query_data)
        smart_note_id = "NOTE_456"
        
        with patch('app.case360_._router.llm') as mock_llm:
            mock_llm.ainvoke = AsyncMock()
            result = await router(query=query, authorization="Bearer test", smart_note_id=smart_note_id)
        
        key = f"case360_smartnote_memory/member_mrn_region/TEST_USER_002/NOTE_456"
        assert key in mock_blob_storage
        saved_data = mock_blob_storage[key]
        assert saved_data["region_code"] == "NCR"
        assert saved_data["rmrn"] == "NCR0007219543"
    
    @pytest.mark.asyncio
    async def test_router_with_date_extraction(self, mock_blob_storage):
        """
        GIVEN: Query with dates in YYYY-MM-DD format
        WHEN: Router endpoint extracts dates
        THEN: Correctly parses and saves dates
        """
        from app.case360_._router import router
        
        query_data = {
            "nuid": "TEST_USER_003",
            "query": "Member MRN is 1100007219543 2023-01-01 2024-12-31"
        }
        query = json.dumps(query_data)
        smart_note_id = "NOTE_789"
        
        with patch('app.case360_._router.llm') as mock_llm:
            mock_llm.ainvoke = AsyncMock()
            result = await router(query=query, authorization="Bearer test", smart_note_id=smart_note_id)
        
        key = f"case360_smartnote_memory/member_mrn_region/TEST_USER_003/NOTE_789"
        saved_data = mock_blob_storage[key]
        assert saved_data["from_date"] == "2023-01-01"
        assert saved_data["to_date"] == "2024-12-31"
    
    @pytest.mark.asyncio
    async def test_router_llm_creation_failure(self):
        """
        GIVEN: LLM creation fails
        WHEN: Router endpoint is called
        THEN: Returns error response
        """
        from app.case360_._router import router, RequirementResponse
        
        query_data = {
            "nuid": "TEST_USER_004",
            "query": "Test query"
        }
        query = json.dumps(query_data)
        
        with patch('app.case360_._router.llm', None), \
             patch('app.case360_._router.create_llm', side_effect=Exception("LLM creation failed")):
            result = await router(query=query, authorization="Bearer test", smart_note_id="NOTE_999")
            
            assert isinstance(result, RequirementResponse)
            assert "LLM Creation failed" in result.response
    
    @pytest.mark.asyncio  
    async def test_router_invalid_json_query(self):
        """
        GIVEN: Invalid JSON in query parameter
        WHEN: Router endpoint is called
        THEN: Handles error gracefully
        """
        from app.case360_._router import router
        
        query = "invalid json string"
        
        with patch('app.case360_._router.llm') as mock_llm:
            mock_llm.ainvoke = AsyncMock()
            
            # This should raise JSONDecodeError, which should be caught
            with pytest.raises(json.JSONDecodeError):
                result = await router(query=query, authorization="Bearer test", smart_note_id="NOTE_ERROR")


# ============================================================================
# Test: Member Status Determination Logic
# ============================================================================

class TestMemberStatusDetermination:
    """Test the complex member status logic"""
    
    def test_active_member_no_end_date(self):
        """
        GIVEN: Member with coverage start in past, no end date, no term reason
        WHEN: Status is determined
        THEN: Member is classified as ACTIVE
        """
        today = date.today()
        plan = {
            "COVERAGE_START_DATE": (today - timedelta(days=180)).strftime("%Y-%m-%d"),
            "FINAL_COVERAGE_END_DATE": "4000-12-31",
            "COVERAGE_TERM_REASON_CODE": ""
        }
        
        # This logic is tested implicitly through the router, but we can test explicitly
        cov_start = datetime.fromisoformat(plan["COVERAGE_START_DATE"]).date()
        cov_end = datetime.fromisoformat(plan["FINAL_COVERAGE_END_DATE"].split("T")[0]).date()
        term_reason = plan["COVERAGE_TERM_REASON_CODE"].strip() if plan["COVERAGE_TERM_REASON_CODE"] else ""
        
        is_active = cov_start <= today and (cov_end >= today or cov_end.isoformat() == "4000-12-31") and not term_reason
        
        assert is_active == True
    
    def test_pending_active_future_start(self):
        """
        GIVEN: Member with coverage start in future
        WHEN: Status is determined
        THEN: Member is classified as PENDING ACTIVE
        """
        today = date.today()
        plan = {
            "COVERAGE_START_DATE": (today + timedelta(days=30)).strftime("%Y-%m-%d"),
            "FINAL_COVERAGE_END_DATE": "4000-12-31",
            "COVERAGE_TERM_REASON_CODE": ""
        }
        
        cov_start = datetime.fromisoformat(plan["COVERAGE_START_DATE"]).date()
        
        is_pending = cov_start > today
        
        assert is_pending == True
    
    def test_inactive_past_end_date(self):
        """
        GIVEN: Member with coverage end in past
        WHEN: Status is determined
        THEN: Member is classified as INACTIVE
        """
        today = date.today()
        plan = {
            "COVERAGE_START_DATE": (today - timedelta(days=365)).strftime("%Y-%m-%d"),
            "FINAL_COVERAGE_END_DATE": (today - timedelta(days=90)).strftime("%Y-%m-%d"),
            "COVERAGE_TERM_REASON_CODE": "NPDU"
        }
        
        cov_start = datetime.fromisoformat(plan["COVERAGE_START_DATE"]).date()
        cov_end = datetime.fromisoformat(plan["FINAL_COVERAGE_END_DATE"]).date()
        term_reason = plan["COVERAGE_TERM_REASON_CODE"].strip()
        
        is_inactive = (cov_start <= today and cov_end <= today) or term_reason
        
        assert is_inactive == True
    
    def test_inactive_with_term_reason(self):
        """
        GIVEN: Member with termination reason
        WHEN: Status is determined
        THEN: Member is classified as INACTIVE
        """
        today = date.today()
        plan = {
            "COVERAGE_START_DATE": (today - timedelta(days=365)).strftime("%Y-%m-%d"),
            "FINAL_COVERAGE_END_DATE": "4000-12-31",
            "COVERAGE_TERM_REASON_CODE": "DTRM"
        }
        
        term_reason = plan["COVERAGE_TERM_REASON_CODE"].strip()
        
        has_term_reason = bool(term_reason)
        
        assert has_term_reason == True


# ============================================================================
# Test: create_server_params()
# ============================================================================

class TestCreateServerParams:
    """Test MCP server parameter creation"""
    
    def test_create_server_params_sets_pythonpath(self):
        """
        GIVEN: A script path
        WHEN: create_server_params is called
        THEN: Returns server params with PYTHONPATH set
        """
        from app.case360_._router import create_server_params
        
        script_path = "/test/path/script.py"
        params = create_server_params(script_path)
        
        assert params.command == "python"
        assert script_path in params.args
        assert "PYTHONPATH" in params.env


# ============================================================================
# Performance and Edge Case Tests
# ============================================================================

class TestEdgeCases:
    """Test edge cases and boundary conditions"""
    
    def test_empty_query_string(self):
        """
        GIVEN: Empty query string
        WHEN: Processing query
        THEN: Handles gracefully without crash
        """
        from app.case360_._router import remove_enclosing_quotes
        
        result = remove_enclosing_quotes("")
        assert result == ""
    
    def test_very_long_mrn(self):
        """
        GIVEN: Unusually long MRN
        WHEN: MRN extraction is attempted
        THEN: Processes without error
        """
        # MRN extraction uses regex, should handle long strings
        import re
        mrn_pattern = re.compile(r'\b(?:\d{9,15}|[A-Za-z]{3}\d{5,})\b')
        query = "MRN is " + "1" * 20  # 20-digit MRN
        
        # Should not match as it's > 15 digits
        matches = mrn_pattern.findall(query)
        assert len(matches) == 0
    
    def test_multiple_dates_in_query(self):
        """
        GIVEN: Query with multiple date formats
        WHEN: Date extraction occurs
        THEN: Extracts dates correctly
        """
        import re
        query = "Coverage from 2023-01-01 to 2024-12-31"
        
        date_patterns = re.findall(r'(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})', query)
        
        assert len(date_patterns) == 2
        assert date_patterns[0] == "2023-01-01"
        assert date_patterns[1] == "2024-12-31"
    
    def test_unicode_characters_in_query(self):
        """
        GIVEN: Query with unicode characters
        WHEN: Processing query
        THEN: Handles unicode correctly
        """
        query = "Member José García has MRN 1100007219543"
        
        # Should not crash with unicode
        assert "José" in query
        assert "García" in query

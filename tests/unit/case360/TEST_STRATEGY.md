# Case360 API - Comprehensive Test Strategy

## Overview
This document outlines the testing strategy for the Case360 API module, which handles member eligibility, billing, premium, refunds, terminations, and reinstatements workflows.

## Testing Goals
1. **Code Coverage**: Achieve >80% code coverage across all case360 modules
2. **Quality Assurance**: Ensure all API endpoints function correctly with various inputs
3. **Regression Prevention**: Catch bugs before they reach production
4. **Documentation**: Tests serve as living documentation of API behavior

---

## Module Structure

### Core APIs
1. **Router (`_router.py`)**: Main orchestration endpoint
2. **Billing API (`billing_api.py`)**: Billing statement analysis
3. **Refund API (`refund_api.py`)**: Refund processing and validation
4. **Termination API (`termination_api.py`)**: Coverage termination workflows
5. **Reinstatement API (`reinstatement_api.py`)**: Coverage reinstatement workflows

### Support Modules
- **SQL Queries (`sql_queries.py`)**: Database query definitions
- **Format Helpers (`_formathelpers.py`)**: Response formatting utilities
- **Blob Helpers (`_blob_helpers.py`)**: Azure Blob storage operations
- **Credit Balance (`_creditbal.py`)**: Credit balance calculations
- **Running Balance (`running_balance.py`)**: Balance tracking

---

## Test Levels

### 1. Unit Tests (Fast, Isolated)
**Location**: `tests/unit/case360/`
**Goal**: Test individual functions/methods in isolation
**Coverage Target**: 85%

#### Key Areas to Test:
- **Data Extraction & Parsing**
  - MRN/Region extraction from queries
  - Date parsing and normalization
  - JSON response cleaning and validation
  - Credit balance extraction from markdown

- **Business Logic**
  - Member status determination (Active/Inactive/Pending)
  - Eligibility plan categorization
  - Refund eligibility calculation
  - Termination reason classification
  - Reinstatement validation logic

- **Utility Functions**
  - `remove_enclosing_quotes()`
  - `extract_mrn_region()`
  - `clean_json_response()`
  - `safe_extract_content()`
  - Date comparison functions

- **LLM Interaction Mocking**
  - Intent classification
  - Response formatting
  - Prompt generation

### 2. Component Tests (Mocked External Dependencies)
**Location**: `tests/component/case360/`
**Goal**: Test module interactions with mocked external services
**Coverage Target**: 80%

#### Key Areas:
- API endpoints with mocked:
  - LLM responses
  - Database queries
  - Blob storage operations
  - MCP server interactions

- Workflow orchestration:
  - Multi-step processes
  - Error handling chains
  - Fallback mechanisms

### 3. Integration Tests (Real Dependencies)
**Location**: `tests/integration/case360/`
**Goal**: Test actual integration with external services
**Coverage Target**: 70%

#### Key Areas:
- Database connectivity and queries
- Blob storage read/write operations
- LLM API integration
- End-to-end workflow execution

### 4. E2E Tests (Full System)
**Location**: `tests/e2e/case360/`
**Goal**: Test complete user scenarios
**Coverage Target**: Key user journeys

#### Scenarios:
- Complete refund inquiry workflow
- Full termination processing
- Reinstatement request handling
- Billing statement analysis

---

## Test Categories by API

### Router API (`_router.py`)

#### Unit Tests:
- ✅ `test_extract_mrn_region_with_numeric_mrn()`
- ✅ `test_extract_mrn_region_with_alpha_mrn()`
- ✅ `test_extract_mrn_region_invalid_data()`
- ✅ `test_remove_enclosing_quotes()`
- ✅ `test_determine_intent_llm_refund()`
- ✅ `test_determine_intent_llm_billing()`
- ✅ `test_determine_intent_llm_termination()`
- ✅ `test_determine_intent_llm_reinstatement()`
- ✅ `test_determine_intent_llm_unknown()`

#### Component Tests:
- ✅ `test_router_endpoint_mrn_extraction()`
- ✅ `test_router_endpoint_plan_billing_details()`
- ✅ `test_router_endpoint_eligibility_workflow()`
- ✅ `test_router_endpoint_llm_failure()`
- ✅ `test_router_endpoint_malformed_query()`

#### Integration Tests:
- ✅ `test_full_router_workflow_with_real_llm()`
- ✅ `test_blob_storage_integration()`

---

### Billing API (`billing_api.py`)

#### Unit Tests:
- ✅ `test_check_refund_date_valid()`
- ✅ `test_check_refund_date_invalid()`
- ✅ `test_determine_overpaid_plan_logic()`
- ✅ `test_parse_credit_balance_output()`
- ✅ `test_analyze_credit_balance_accuracy()`

#### Component Tests:
- ✅ `test_billing_stm_helpers_mcp_tool()`
- ✅ `test_billing_workflow_with_mocked_sql()`
- ✅ `test_billing_error_handling()`

#### Integration Tests:
- ✅ `test_billing_with_real_database()`

---

### Refund API (`refund_api.py`)

#### Unit Tests:
- ✅ `test_safe_extract_content_aimessage()`
- ✅ `test_safe_extract_content_dict()`
- ✅ `test_safe_extract_content_none()`
- ✅ `test_get_refund_result_calculation()`
- ✅ `test_determine_overpaid_plan_multiple_plans()`

#### Component Tests:
- ✅ `test_refund_helpers_mcp_integration()`
- ✅ `test_refund_workflow_complete()`
- ✅ `test_refund_with_missing_data()`

#### Integration Tests:
- ✅ `test_refund_end_to_end()`

---

### Termination API (`termination_api.py`)

#### Unit Tests:
- ✅ `test_get_member_info_from_blob()`
- ✅ `test_clean_json_response_with_backticks()`
- ✅ `test_clean_json_response_plain_json()`
- ✅ `test_get_term_reason_npdu()`
- ✅ `test_get_term_reason_dtrm()`
- ✅ `test_get_term_reason_active()`

#### Component Tests:
- ✅ `test_termination_workflow_member_request()`
- ✅ `test_termination_workflow_non_payment()`
- ✅ `test_termination_workflow_kp_error()`

#### Integration Tests:
- ✅ `test_termination_full_workflow()`

---

### Reinstatement API (`reinstatement_api.py`)

#### Unit Tests:
- ✅ `test_get_term_reason_eligibility_data()`
- ✅ `test_get_transactions_with_type()`
- ✅ `test_reinstatement_eligibility_check()`

#### Component Tests:
- ✅ `test_reinstatement_workflow_non_payment()`
- ✅ `test_reinstatement_workflow_kp_error()`
- ✅ `test_reinstatement_workflow_ineligible()`

#### Integration Tests:
- ✅ `test_reinstatement_end_to_end()`

---

## Test Data Strategy

### 1. Fixtures (Reusable Test Data)
Location: `tests/unit/case360/conftest.py`

#### Member Data Fixtures:
```python
- sample_member_active
- sample_member_inactive
- sample_member_pending_active
- sample_member_terminated
```

#### Eligibility Data Fixtures:
```python
- eligibility_active_plan
- eligibility_inactive_plan
- eligibility_multiple_plans
- eligibility_future_start_date
```

#### Billing Data Fixtures:
```python
- billing_statement_with_balance
- billing_statement_paid
- billing_statement_overpaid
```

#### SQL Response Fixtures:
```python
- premium_query_response
- billing_query_response
- refund_query_response
```

### 2. Mock Responses
- LLM responses (intent classification, formatting)
- MCP tool responses
- Database query results
- Blob storage responses

### 3. Test Database
- SQLite in-memory database for fast tests
- Test data seeding scripts
- Cleanup after each test

---

## Coverage Requirements

### Overall Target: >80%

#### Per-Module Targets:
| Module | Target Coverage | Priority |
|--------|----------------|----------|
| _router.py | 85% | Critical |
| billing_api.py | 85% | Critical |
| refund_api.py | 85% | Critical |
| termination_api.py | 85% | Critical |
| reinstatement_api.py | 85% | Critical |
| _formathelpers.py | 90% | High |
| _blob_helpers.py | 80% | High |
| _creditbal.py | 80% | Medium |
| running_balance.py | 75% | Medium |
| sql_queries.py | N/A | (SQL strings) |

### Lines to Exclude from Coverage:
- Import statements
- Logger initialization
- `if __name__ == "__main__"` blocks
- Type hints and docstrings
- Defensive error handling for extreme edge cases

---

## Test Organization

### File Naming Convention:
```
test_<module_name>.py          # Unit tests
test_<module_name>_component.py  # Component tests
test_<module_name>_integration.py # Integration tests
test_<workflow>_e2e.py         # E2E tests
```

### Test Function Naming:
```python
def test_<function_name>_<scenario>_<expected_result>():
    """
    GIVEN: Initial conditions
    WHEN: Action taken
    THEN: Expected outcome
    """
```

### Example:
```python
def test_extract_mrn_region_numeric_mrn_returns_correct_values():
    """
    GIVEN: A query with numeric MRN '1100007219543'
    WHEN: extract_mrn_region is called
    THEN: Returns correct MRN, region code (NCR), and dates
    """
```

---

## Mocking Strategy

### What to Mock:
1. **External Services**:
   - Azure OpenAI LLM (`create_llm`, `llm.ainvoke`)
   - Database connections (`oracledb.connect`)
   - Blob storage (`save_to_blob`, `load_from_blob`)
   - MCP servers (`stdio_client`, `ClientSession`)

2. **Environment Variables**:
   - `AZURE_OPENAI_ENDPOINT`
   - `AZURE_OPENAI_API_KEY`
   - Database connection strings

3. **Time-Dependent Functions**:
   - `date.today()`
   - `datetime.now()`

### Mock Libraries to Use:
- `unittest.mock` (Mock, MagicMock, patch)
- `pytest-mock` (mocker fixture)
- `responses` (for HTTP requests)
- `fakeredis` (if Redis is used)

---

## Test Execution

### Running Tests:

#### All Tests:
```bash
pytest tests/unit/case360/ -v
```

#### Specific Test File:
```bash
pytest tests/unit/case360/test_router.py -v
```

#### With Coverage:
```bash
pytest tests/unit/case360/ --cov=app/case360_ --cov-report=html
```

#### By Marker:
```bash
pytest -m case360_unit
pytest -m case360_integration
pytest -m case360_e2e
```

#### Fast Tests Only:
```bash
pytest -m "not slow" tests/unit/case360/
```

---

## Continuous Integration

### Pre-commit Hooks:
1. Run unit tests
2. Check code coverage
3. Lint with flake8/black
4. Type check with mypy

### CI Pipeline (GitHub Actions):
1. **PR Checks**:
   - Unit tests (required)
   - Component tests (required)
   - Coverage report (required >80%)

2. **Merge to Main**:
   - All unit + component tests
   - Integration tests
   - E2E smoke tests

3. **Nightly Builds**:
   - Full E2E test suite
   - Performance tests
   - Security scans

---

## Test Maintenance

### When to Update Tests:
1. **New Feature**: Add tests before implementing
2. **Bug Fix**: Add regression test first
3. **Refactoring**: Ensure tests still pass
4. **API Change**: Update integration tests

### Test Review Checklist:
- [ ] Tests are independent (no test order dependency)
- [ ] Tests are deterministic (same input = same output)
- [ ] Tests are fast (<1 second for unit tests)
- [ ] Tests have clear names and documentation
- [ ] Mocks are used appropriately
- [ ] Edge cases are covered
- [ ] Error conditions are tested

---

## Key Test Scenarios

### 1. Member Status Determination
- Active member with current coverage
- Inactive member with past termination
- Pending active member with future start date
- Member with multiple plans (active + inactive)
- Member with no coverage data

### 2. MRN Extraction
- Numeric MRN (12-digit)
- Alpha-numeric MRN (NCR123456)
- Invalid MRN formats
- Missing MRN in query
- Multiple MRNs in query

### 3. Intent Classification
- "Has refund been processed?" → refund
- "Please terminate coverage" → termination
- "Can member be reinstated?" → reinstatement
- "Check billing statement" → billing
- Ambiguous queries → unknown

### 4. Date Handling
- Past dates
- Future dates
- Today's date
- Date format variations (YYYY-MM-DD, MM/DD/YYYY)
- Missing dates
- Invalid dates

### 5. Error Handling
- LLM API failures
- Database connection errors
- Blob storage unavailable
- Invalid JSON responses
- Missing required fields
- Timeout scenarios

### 6. Eligibility Workflows
- Single active plan
- Multiple active plans
- Mix of active and inactive plans
- Future-dated plans
- Terminated plans with various reasons (NPDU, DTRM, EOFE, MERQ)

### 7. Billing Workflows
- Credit balance accuracy
- Overpayment detection
- Refund calculations
- Transaction parsing
- Multiple billing accounts

---

## Performance Testing

### Benchmarks:
- Router endpoint: <2 seconds response time
- Database queries: <500ms
- LLM calls: <5 seconds (with timeout)
- Blob operations: <1 second

### Load Testing:
- Concurrent users: 100
- Requests per second: 50
- 95th percentile latency: <3 seconds

---

## Security Testing

### Test Cases:
1. **SQL Injection**:
   - Test MRN input sanitization
   - Parameterized query verification

2. **Input Validation**:
   - Malformed JSON
   - Extremely large inputs
   - Special characters in queries

3. **Authentication**:
   - Missing authorization header
   - Invalid tokens
   - Expired tokens

4. **Data Privacy**:
   - PII masking in logs
   - MRN redaction in responses

---

## Reporting

### Test Reports:
1. **Coverage Report**: HTML report in `htmlcov/`
2. **JUnit XML**: For CI/CD integration
3. **Test Summary**: Console output with pass/fail counts

### Metrics to Track:
- Total tests: Target >200
- Code coverage: >80%
- Test execution time: <5 minutes for unit tests
- Flaky tests: 0 (deterministic tests only)

---

## Next Steps

### Phase 1: Foundation (Week 1)
- ✅ Create test directory structure
- ✅ Write conftest.py with fixtures
- ✅ Implement unit tests for utility functions
- ✅ Achieve 50% coverage

### Phase 2: Core APIs (Week 2)
- ✅ Unit tests for router, billing, refund APIs
- ✅ Component tests with mocked dependencies
- ✅ Achieve 70% coverage

### Phase 3: Workflows (Week 3)
- ✅ Termination and reinstatement API tests
- ✅ Integration tests
- ✅ Achieve 80% coverage

### Phase 4: E2E & Polish (Week 4)
- ✅ E2E test scenarios
- ✅ Performance and security tests
- ✅ Documentation and CI/CD setup
- ✅ Achieve >85% coverage

---

## Resources

### Documentation:
- [Pytest Documentation](https://docs.pytest.org/)
- [unittest.mock Guide](https://docs.python.org/3/library/unittest.mock.html)
- [FastAPI Testing](https://fastapi.tiangolo.com/tutorial/testing/)

### Tools:
- pytest: Test framework
- pytest-cov: Coverage plugin
- pytest-asyncio: Async test support
- pytest-mock: Mocking utilities
- coverage.py: Coverage measurement

---

## Conclusion

This comprehensive test strategy ensures the Case360 API is:
- **Reliable**: Thorough testing catches bugs early
- **Maintainable**: Clear test organization and documentation
- **Scalable**: Easy to add new tests as features grow
- **Performant**: Fast feedback loop for developers

**Goal**: Deliver a production-ready, well-tested Case360 API with >80% code coverage and confidence in every release.

# Case360 Testing Guide

## Quick Start

### Run All Case360 Tests
```bash
pytest tests/unit/case360/ -v
```

### Run with Coverage Report
```bash
pytest tests/unit/case360/ --cov=app/case360_ --cov-report=html --cov-report=term-missing
```

### View Coverage Report
```bash
open htmlcov/index.html  # On macOS
# or
xdg-open htmlcov/index.html  # On Linux
```

---

## Running Specific Test Categories

### Unit Tests Only
```bash
pytest tests/unit/case360/ -m case360_unit -v
```

### Integration Tests Only
```bash
pytest tests/integration/case360/ -m case360_integration -v
```

### Specific API Tests

#### Router Tests
```bash
pytest tests/unit/case360/test_router.py -v
```

#### Billing API Tests
```bash
pytest tests/unit/case360/test_billing_api.py -v
```

#### Refund API Tests
```bash
pytest tests/unit/case360/test_refund_api.py -v
```

#### Termination API Tests
```bash
pytest tests/unit/case360/test_termination_api.py -v
```

#### Reinstatement API Tests
```bash
pytest tests/unit/case360/test_reinstatement_api.py -v
```

---

## Running Tests by Marker

### All Case360 Tests
```bash
pytest -m case360 -v
```

### Billing-Specific Tests
```bash
pytest -m case360_billing -v
```

### Router-Specific Tests
```bash
pytest -m case360_router -v
```

### Fast Tests Only (exclude slow tests)
```bash
pytest tests/unit/case360/ -m "not slow" -v
```

---

## Test Execution with Different Verbosity

### Minimal Output
```bash
pytest tests/unit/case360/ -q
```

### Verbose Output
```bash
pytest tests/unit/case360/ -v
```

### Very Verbose Output (shows test names during execution)
```bash
pytest tests/unit/case360/ -vv
```

### Show Print Statements
```bash
pytest tests/unit/case360/ -v -s
```

---

## Coverage Options

### Generate HTML Coverage Report
```bash
pytest tests/unit/case360/ --cov=app/case360_ --cov-report=html
```

### Generate XML Coverage Report (for CI/CD)
```bash
pytest tests/unit/case360/ --cov=app/case360_ --cov-report=xml
```

### Show Missing Lines in Terminal
```bash
pytest tests/unit/case360/ --cov=app/case360_ --cov-report=term-missing
```

### Coverage for Specific Module
```bash
# Router only
pytest tests/unit/case360/test_router.py --cov=app/case360_/_router.py --cov-report=html

# Billing API only
pytest tests/unit/case360/test_billing_api.py --cov=app/case360_/billing_api.py --cov-report=html
```

---

## Running Specific Tests

### Single Test File
```bash
pytest tests/unit/case360/test_router.py::TestExtractMrnRegion::test_extract_numeric_mrn_ncr -v
```

### Single Test Class
```bash
pytest tests/unit/case360/test_router.py::TestExtractMrnRegion -v
```

### Single Test Function
```bash
pytest tests/unit/case360/test_router.py::test_router_mrn_extraction_numeric -v
```

### Tests Matching Pattern
```bash
# All tests with "mrn" in name
pytest tests/unit/case360/ -k "mrn" -v

# All tests with "refund" in name
pytest tests/unit/case360/ -k "refund" -v

# All tests with "intent" in name
pytest tests/unit/case360/ -k "intent" -v
```

---

## Parallel Execution (Faster)

### Install pytest-xdist
```bash
pip install pytest-xdist
```

### Run Tests in Parallel
```bash
# Auto-detect number of CPUs
pytest tests/unit/case360/ -n auto -v

# Use 4 workers
pytest tests/unit/case360/ -n 4 -v
```

---

## Debugging Failed Tests

### Stop on First Failure
```bash
pytest tests/unit/case360/ -x -v
```

### Stop After N Failures
```bash
pytest tests/unit/case360/ --maxfail=3 -v
```

### Show Local Variables on Failure
```bash
pytest tests/unit/case360/ -v --showlocals
```

### Drop into Debugger on Failure
```bash
pytest tests/unit/case360/ -v --pdb
```

### Re-run Only Failed Tests
```bash
# First run
pytest tests/unit/case360/ -v

# Re-run only failed tests
pytest tests/unit/case360/ --lf -v

# Re-run failed tests first, then all
pytest tests/unit/case360/ --ff -v
```

---

## Test Selection Strategies

### Run New or Modified Tests First
```bash
pytest tests/unit/case360/ --ff -v
```

### Run Tests That Failed Last Time
```bash
pytest tests/unit/case360/ --lf -v
```

### Run Tests Based on File Changes
```bash
pytest tests/unit/case360/ --testmon -v
```

---

## Continuous Testing (Watch Mode)

### Install pytest-watch
```bash
pip install pytest-watch
```

### Run Tests on File Changes
```bash
ptw tests/unit/case360/ -- -v
```

---

## Test Reports

### Generate JUnit XML Report
```bash
pytest tests/unit/case360/ --junitxml=test-results.xml -v
```

### Generate HTML Test Report
```bash
pip install pytest-html
pytest tests/unit/case360/ --html=test-report.html --self-contained-html -v
```

---

## Performance Profiling

### Install pytest-benchmark
```bash
pip install pytest-benchmark
```

### Profile Test Performance
```bash
pytest tests/unit/case360/ --durations=10 -v
```

### Show Slowest 20 Tests
```bash
pytest tests/unit/case360/ --durations=20 -v
```

---

## Integration Tests

### Run All Integration Tests
```bash
pytest tests/integration/case360/ -v
```

### Run Integration Tests with Markers
```bash
pytest tests/integration/case360/ -m integration -v
```

---

## CI/CD Commands

### Full Test Suite with Coverage (for CI)
```bash
pytest tests/unit/case360/ \
    --cov=app/case360_ \
    --cov-report=xml \
    --cov-report=term-missing \
    --cov-fail-under=80 \
    --junitxml=test-results.xml \
    -v
```

### Quick Smoke Test
```bash
pytest tests/unit/case360/ -m "not slow" --tb=short -v
```

---

## Environment Setup

### Activate Virtual Environment
```bash
# If using cvenv
source cvenv/bin/activate

# If using mvenv
source mvenv/bin/activate
```

### Install Test Dependencies
```bash
pip install -r requirements_test.txt
```

### Required Packages for Testing
```bash
pip install pytest pytest-asyncio pytest-cov pytest-mock
```

---

## Coverage Goals

| Module | Current Target | Goal |
|--------|----------------|------|
| _router.py | 85% | 90% |
| billing_api.py | 85% | 90% |
| refund_api.py | 85% | 90% |
| termination_api.py | 85% | 90% |
| reinstatement_api.py | 85% | 90% |
| _formathelpers.py | 80% | 85% |
| _blob_helpers.py | 80% | 85% |
| Overall | 80% | 85%+ |

---

## Common Issues and Solutions

### Issue: Import Errors
**Solution:**
```bash
export PYTHONPATH="${PYTHONPATH}:/Users/P168817/Documents/GitHub/orchestration-app-api"
```

### Issue: Async Tests Not Running
**Solution:**
```bash
pip install pytest-asyncio
```

### Issue: Coverage Not Showing
**Solution:**
```bash
pytest tests/unit/case360/ --cov=app/case360_ --cov-report=term
```

### Issue: Tests Hanging
**Solution:**
```bash
# Add timeout
pytest tests/unit/case360/ --timeout=30 -v
```

---

## Best Practices

1. **Run tests before committing**
   ```bash
   pytest tests/unit/case360/ -v
   ```

2. **Check coverage regularly**
   ```bash
   pytest tests/unit/case360/ --cov=app/case360_ --cov-report=term-missing
   ```

3. **Run specific tests during development**
   ```bash
   pytest tests/unit/case360/test_router.py -v -k "test_extract_mrn"
   ```

4. **Use markers for organization**
   ```bash
   pytest -m case360_router -v
   ```

5. **Profile slow tests**
   ```bash
   pytest tests/unit/case360/ --durations=10
   ```

---

## Example Workflow

### Development Workflow
```bash
# 1. Make code changes to app/case360_/_router.py

# 2. Run relevant tests
pytest tests/unit/case360/test_router.py -v

# 3. Check coverage
pytest tests/unit/case360/test_router.py --cov=app/case360_/_router.py --cov-report=term-missing

# 4. Run all case360 tests
pytest tests/unit/case360/ -v

# 5. If all pass, commit
git add .
git commit -m "Updated router logic"
```

### Pre-Commit Workflow
```bash
# Run all tests with coverage
pytest tests/unit/case360/ --cov=app/case360_ --cov-report=html --cov-fail-under=80 -v

# View coverage report
open htmlcov/index.html

# If coverage is good, proceed with commit
```

### CI/CD Workflow
```bash
# Lint
flake8 app/case360_/ tests/unit/case360/

# Run tests
pytest tests/unit/case360/ \
    --cov=app/case360_ \
    --cov-report=xml \
    --cov-fail-under=80 \
    --junitxml=test-results.xml \
    -v

# Check coverage threshold
coverage report --fail-under=80
```

---

## Additional Resources

- [Pytest Documentation](https://docs.pytest.org/)
- [Pytest-Asyncio Documentation](https://pytest-asyncio.readthedocs.io/)
- [Coverage.py Documentation](https://coverage.readthedocs.io/)
- [Test Strategy Document](./tests/unit/case360/TEST_STRATEGY.md)

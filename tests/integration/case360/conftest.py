"""
Integration Test Configuration for Case360

Shared fixtures and configuration for integration tests.
"""

import pytest
import os
import sys

# Add project root to path
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# Import shared fixtures from unit tests
from tests.unit.case360.conftest import *


# Additional integration-specific fixtures can be added here

@pytest.fixture
def integration_test_marker():
    """Marker for integration tests"""
    return "integration"

"""
Pydantic-style schema hints for qTest search.

This file documents the search API contract.
"""

from __future__ import annotations

from typing import Dict

SEARCH_RESULT_FIELDS: Dict[str, str] = {
    "projectId": "qTest project ID",
    "projectName": "Project name",
    "moduleId": "Parent qTest module ID",
    "moduleName": "Parent module name",
    "qtestId": "qTest testcase ID",
    "name": "Testcase name",
    "description": "Testcase description",
    "precondition": "Testcase precondition",
    "status": "Status",
    "tcType": "Testcase type",
    "priority": "Priority",
    "automation": "Automation flag",
    "automationContent": "Automation content",
    "automationDate": "Automation date",
    "functionality": "Functionality area",
    "market": "Market",
    "shared": "Shared indicator",
    "testSteps": "Test steps",
    "score": "Ranking score",
    "matchedFields": "Matched field list",
    "breadcrumb": "Module breadcrumb",
    "preview": "Text preview",
    "lastModifiedDate": "Last modified timestamp",
}

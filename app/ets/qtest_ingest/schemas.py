"""
MongoDB schema definitions for qTest ingestion.

Reference documentation for the structure of collections used by the ingestion engine.
"""

# =============================================================================
# Collection: projects_meta
# =============================================================================
# Project metadata and sync tracking
PROJECTS_META_SCHEMA = {
    "id": {"type": "string", "description": "Unique document ID (UUID)"},
    "projectId": {"type": "integer", "description": "qTest project ID"},
    "name": {"type": "string", "description": "Project name from qTest"},
    "description": {"type": "string", "description": "Project description"},
    "testCaseCount": {"type": "integer", "description": "Total test cases in project"},
    "moduleCount": {"type": "integer", "description": "Total modules in project"},
    "sourceType": {"type": "string", "enum": ["qtest"], "description": "Data source"},
    "app": {"type": "string", "enum": ["SmartNotes"], "description": "Application name"},
    "createdAt": {"type": "string", "description": "ISO 8601 creation timestamp"},
    "updatedAt": {
        "type": "string",
        "description": "ISO 8601 last update timestamp (used for incremental sync)",
    },
}

PROJECTS_META_INDEXES = [
    {"fields": [("projectId", 1)], "unique": True, "name": "project_unique_idx"},
    {"fields": [("updatedAt", 1)], "name": "updated_at_idx"},
]

# =============================================================================
# Collection: modules_tree
# =============================================================================
# Module/folder hierarchy
MODULES_TREE_SCHEMA = {
    "id": {"type": "string", "description": "Unique document ID (UUID)"},
    "qtestModuleId": {"type": "integer", "description": "qTest module ID"},
    "projectId": {"type": "integer", "description": "Parent project ID"},
    "projectName": {"type": "string", "description": "Project name for reference"},
    "name": {"type": "string", "description": "Module/folder name"},
    "order": {"type": "integer", "description": "Display order within parent"},
    "pid": {"type": "integer", "description": "Project ID from qTest"},
    "parentId": {"type": "integer", "nullable": True, "description": "Parent module ID"},
    "description": {"type": "string", "description": "Module description"},
    "level": {
        "type": "integer",
        "description": "Hierarchy depth (1 = top level)",
    },
    "created_date": {
        "type": "string",
        "nullable": True,
        "description": "qTest creation date",
    },
    "last_modified_date": {
        "type": "string",
        "nullable": True,
        "description": "qTest last modified date",
    },
    "sourceType": {"type": "string", "enum": ["qtest-module"], "description": "Document type"},
    "app": {"type": "string", "enum": ["SmartNotes"], "description": "Application name"},
    "createdAt": {"type": "string", "description": "ISO 8601 creation timestamp"},
    "updatedAt": {"type": "string", "description": "ISO 8601 last update timestamp"},
}

MODULES_TREE_INDEXES = [
    {
        "fields": [("qtestModuleId", 1), ("projectId", 1)],
        "unique": True,
        "name": "module_project_unique_idx",
    },
    {
        "fields": [("projectId", 1), ("name", 1)],
        "name": "module_project_name_idx",
    },
]

# =============================================================================
# Collection: testcases_v2
# =============================================================================
# Test case details with steps and properties
TESTCASES_DETAIL_SCHEMA = {
    "id": {"type": "string", "description": "Unique document ID (UUID)"},
    "qtestId": {"type": "integer", "description": "qTest test case ID"},
    "projectId": {"type": "integer", "description": "Parent project ID"},
    "projectName": {"type": "string", "description": "Project name for reference"},
    "moduleId": {
        "type": "integer",
        "nullable": True,
        "description": "Parent module ID",
    },
    "moduleName": {"type": "string", "description": "Parent module name"},
    "name": {"type": "string", "description": "Test case name"},
    "order": {"type": "integer", "description": "Display order"},
    "pid": {"type": "integer", "description": "Project ID from qTest"},
    "description": {"type": "string", "description": "Test case description"},
    "precondition": {"type": "string", "description": "Preconditions"},
    "parentId": {"type": "integer", "nullable": True, "description": "Parent item ID"},
    # Properties (custom fields)
    "status": {"type": "string", "description": "Test status"},
    "tcType": {"type": "string", "description": "Test case type"},
    "priority": {"type": "string", "description": "Priority level"},
    "automation": {"type": "string", "description": "Automation status"},
    "automationContent": {"type": "string", "description": "Automation content/script"},
    "automationDate": {"type": "string", "description": "Automation date"},
    "functionality": {"type": "string", "description": "Functionality area"},
    "market": {"type": "string", "description": "Market/region"},
    "shared": {"type": "string", "description": "Shared indicator"},
    # Test steps
    "testSteps": {
        "type": "array",
        "description": "Test execution steps",
        "items": {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "description": {"type": "string"},
                "order": {"type": "integer"},
                "expected": {"type": "string"},
                "plain_value_text": {"type": "string"},
            },
        },
    },
    "created_date": {
        "type": "string",
        "nullable": True,
        "description": "qTest creation date",
    },
    "last_modified_date": {
        "type": "string",
        "nullable": True,
        "description": "qTest last modified date",
    },
    "sourceType": {"type": "string", "enum": ["qtest-testcase"], "description": "Document type"},
    "app": {"type": "string", "enum": ["SmartNotes"], "description": "Application name"},
    "createdAt": {"type": "string", "description": "ISO 8601 creation timestamp"},
    "updatedAt": {"type": "string", "description": "ISO 8601 last update timestamp"},
}

TESTCASES_DETAIL_INDEXES = [
    {
        "fields": [("qtestId", 1), ("projectId", 1)],
        "unique": True,
        "name": "qtest_project_unique_idx",
    },
    {
        "fields": [("projectId", 1), ("type", 1)],
        "name": "project_type_idx",
    },
    {
        "fields": [("projectId", 1), ("moduleId", 1)],
        "name": "project_module_idx",
    },
    {
        "fields": [("pid", 1), ("projectId", 1)],
        "name": "pid_project_idx",
    },
    {
        "fields": [("name", 1)],
        "name": "name_idx",
    },
]

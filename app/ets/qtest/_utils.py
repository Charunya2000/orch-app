import requests
import json
import os
import sys
from datetime import datetime

from app.config import Config
global_config = Config()

# Configuration
QTEST_URL = global_config.QTEST_URL
QTEST_PROJECT_ID = "484" # Default 
QTEST_API_TOKEN = global_config.QTEST_API_TOKEN

headers = {
    "Authorization": f"Bearer {QTEST_API_TOKEN}",
    "Content-Type": "application/json"
}

def make_api_request(endpoint, project_id=QTEST_PROJECT_ID, method='GET', data=None):
    """Generic API request handler"""
    url = f"{QTEST_URL}/api/v3/projects/{project_id}/{endpoint}"
    try:
        if method == 'GET':
            response = requests.get(url, headers=headers)
        elif method == 'POST':
            response = requests.post(url, headers=headers, json=data)
        
        if response.status_code == 200:
            return response.json()
        else:
            print(f"Error {response.status_code}: {response.text}")
            return None
    except Exception as e:
        print(f"Request failed: {e}")
        return None



def test_connection():
    """Test basic connection to qTest"""
    print("🔍 Testing qTest Connection...")
    url = f"{QTEST_URL}/api/v3/projects/{QTEST_PROJECT_ID}"
    response = requests.get(url, headers=headers)
    
    if response.status_code == 200:
        project = response.json()
        print(f"Connected to Project: {project.get('name')}")

        return True
    else:
        print(f"Connection failed: {response.status_code}")
        return False


def get_all_project_modules(project_id=QTEST_PROJECT_ID):
    try:
        all_items = []
        
        # Get all modules
        modules = make_api_request("modules", project_id=project_id)
        if modules:
            for module in modules:
                module_id = str(module.get('id'))
                all_items.append({"id": module_id, "name": module.get('name', ''), "type": "module"})
        
        # Get all test cases (not filtered by parent)
        test_cases = make_api_request("test-cases", project_id=project_id)
        if test_cases:
            for tc in test_cases:
                tc_id = str(tc.get('id'))
                all_items.append({"id": tc_id, "name": tc.get('name', ''), "type": "test_case"})
        
        return all_items
    
    except Exception as e:
        return []


def get_module_children(module_id, project_id=QTEST_PROJECT_ID, limit: int = 300):
    """Return direct children (modules + test cases) for a module (one level only).

    Minimal pagination: qTest returns first page (often 20). We iterate using skip
    until we reach the requested `limit` or no more results.

    Args:
        module_id: Module ID whose direct children we want.
        project_id: Project ID.
        limit: Max total items (modules + test cases) to return. Default 300.

    Returns:
        list[dict]: Each child with id, name, type.
    """
    try:
        children: list = []

        # 1. Child modules (single call)
        child_modules = make_api_request(f"modules?parentId={module_id}", project_id=project_id) or []
        for m in child_modules:
            children.append({
                "id": str(m.get('id')),
                "name": m.get('name', ''),
                "type": "module"
            })
            if len(children) >= limit:
                return children

        # 2. Test cases with simple pagination
        skip = 0
        # Ask for a larger pageSize; server may cap actual returned size (e.g. 20)
        requested_page_size = 200
        while len(children) < limit:
            endpoint = f"test-cases?parentId={module_id}&skip={skip}&pageSize={requested_page_size}"
            page = make_api_request(endpoint, project_id=project_id) or []
            received = len(page)
            if received == 0:
                break  # no more pages
            for tc in page:
                children.append({
                    "id": str(tc.get('id')),
                    "name": tc.get('name', ''),
                    "type": "test_case"
                })
                if len(children) >= limit:
                    return children
            # Advance skip by actual received count (not requested_page_size)
            skip += received
            # If server returned fewer than requested_page_size we still continue until empty page
            # but guard against extremely large loops
            if skip > 5000:  # safety cap
                break

        return children
    except Exception:
        return []


def get_test_case_details_func(test_case_ids, project_id=QTEST_PROJECT_ID):
    """
    Get test case details with basic info and test steps for multiple test cases
    
    Args:
        test_case_ids (str or list): Test case ID(s) - can be single string or list of strings
        project_id (str): Project ID
    
    Returns:
        list: List of test case details with basic info and test steps
        Format: [
            {
                "id": "test_case_id",
                "name": "Test Case Name",
                "description": "description",
                "test_steps": [
                    {
                        "id": "step_id",
                        "description": "step description", 
                        "expected": "expected result"
                    }
                ]
            }
        ]
    """
    try:
        # Handle single test case ID or list
        if isinstance(test_case_ids, str):
            test_case_ids = [test_case_ids]
        
        results = []
        
        for test_case_id in test_case_ids:
            # Get test case basic info
            test_case = make_api_request(f"test-cases/{test_case_id}", project_id=project_id)
            if not test_case:
                continue  # Skip if test case not found
            
            # Get test steps
            test_steps_data = make_api_request(f"test-cases/{test_case_id}/test-steps", project_id=project_id)
            
            # Extract test steps
            test_steps = []
            if test_steps_data:
                for step in test_steps_data:
                    test_steps.append({
                        "id": step.get('id'),
                        "description": step.get('description', ''),
                        "expected": step.get('expected', '')
                    })
            
            results.append({
                "id": test_case.get('id'),
                "name": test_case.get('name', ''),
                "description": test_case.get('description', ''),
                "test_steps": test_steps
            })
        
        return results
    
    except Exception as e:
        return []


def get_all_qtest_project_ids():
    """Return all available qTest project IDs with their names.

    Returns:
        dict[str, str]: Mapping of project ID (as string) -> project name.
        Returns an empty dict on failure.
    """
    try:
        url = f"{QTEST_URL}/api/v3/projects"
        response = requests.get(url, headers=headers)
        if response.status_code != 200:
            print(f"Failed to get projects: {response.status_code}")
            return {}
        projects_data = response.json() or []

        id_name_map = {
            str(proj.get('id')): proj.get('name', '')
            for proj in projects_data
            if proj.get('id') is not None
        }
        return id_name_map
    except Exception as e:
        print(f"API Error: {e}")
        return {}

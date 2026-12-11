import requests
import json
import time
import os
from io import BytesIO

# Base URL - change port if needed
BASE_URL = "http://localhost:8080"
API_PREFIX = "/api/v3/hppdm"

def test_reqcomplex_with_file(issue_key, file_path, record_scope="all"):
    """Test POST /reqcomplex with file upload"""
    print(f"\n=== Testing /reqcomplex with File Upload ===")
    print(f"Issue: {issue_key}, File: {file_path}, Record Scope: {record_scope}")
    
    try:
        # Prepare the file
        if os.path.exists(file_path):
            files = {'file': open(file_path, 'rb')}
        else:
            # Create a sample file if the specified file doesn't exist
            print(f"File {file_path} not found. Creating sample file...")
            sample_content = "96-Pvd_NPI|Pvd_Frst_Nme|Pvd_Lst_Nme\n1234567890|John|Doe\n9876543210|Jane|Smith"
            files = {'file': ('sample_data.txt', BytesIO(sample_content.encode()), 'text/plain')}
        
        data = {
            'issue': issue_key,
            'source_type': 'file',
            'record_scope': record_scope
        }
        
        response = requests.post(
            f"{BASE_URL}{API_PREFIX}/reqcomplex",
            files=files,
            data=data,
            timeout=30
        )
        
        print(f"Status Code: {response.status_code}")
        if response.status_code in [200, 201, 202]:
            result = response.json()
            print(f"Response: {json.dumps(result, indent=2)}")
            return result.get('job_id')
        else:
            print(f"Response: {response.text}")
            return None
            
    except Exception as e:
        print(f"Error: {e}")
        return None
    finally:
        if 'files' in locals() and hasattr(files['file'], 'close'):
            try:
                files['file'].close()
            except:
                pass

def test_reqcomplex_with_link(issue_key, sharepoint_link, record_scope="all"):
    """Test POST /reqcomplex with SharePoint link"""
    print(f"\n=== Testing /reqcomplex with SharePoint Link ===")
    print(f"Issue: {issue_key}, Link: {sharepoint_link}, Record Scope: {record_scope}")
    
    try:
        data = {
            'issue': issue_key,
            'source_type': 'link',
            'record_scope': record_scope,
            'sharepointlink': sharepoint_link
        }
        
        response = requests.post(
            f"{BASE_URL}{API_PREFIX}/reqcomplex",
            data=data,
            timeout=30
        )
        
        print(f"Status Code: {response.status_code}")
        if response.status_code in [200, 201, 202]:
            result = response.json()
            print(f"Response: {json.dumps(result, indent=2)}")
            return result.get('job_id')
        else:
            print(f"Response: {response.text}")
            return None
            
    except Exception as e:
        print(f"Error: {e}")
        return None

def test_reqcomplex_with_db(issue_key, db_name, record_scope="all"):
    """Test POST /reqcomplex with database"""
    print(f"\n=== Testing /reqcomplex with Database ===")
    print(f"Issue: {issue_key}, DB: {db_name}, Record Scope: {record_scope}")
    
    try:
        data = {
            'issue': issue_key,
            'source_type': 'db',
            'record_scope': record_scope,
            'db_name': db_name
        }
        
        response = requests.post(
            f"{BASE_URL}{API_PREFIX}/reqcomplex",
            data=data,
            timeout=30
        )
        
        print(f"Status Code: {response.status_code}")
        if response.status_code in [200, 201, 202]:
            result = response.json()
            print(f"Response: {json.dumps(result, indent=2)}")
            return result.get('job_id')
        else:
            print(f"Response: {response.text}")
            return None
            
    except Exception as e:
        print(f"Error: {e}")
        return None

def test_check_job_status(job_id):
    """Test GET /reqcomplex/status/{job_id} - Check job status"""
    print(f"\n=== Testing Check Job Status (Job ID: {job_id}) ===")
    try:
        response = requests.get(
            f"{BASE_URL}{API_PREFIX}/reqcomplex/status/{job_id}",
            timeout=10
        )
        
        print(f"Status Code: {response.status_code}")
        if response.status_code == 200:
            data = response.json()
            print(f"Response: {json.dumps(data, indent=2)}")
            print(f"\nJob Status: {data.get('status')}")
            print(f"Message: {data.get('message')}")
            if data.get('file_path'):
                print(f"File Download: {data.get('file_path')}")
            return True
        else:
            print(f"Response: {response.text}")
            return False
            
    except Exception as e:
        print(f"Error: {e}")
        return False

def test_with_variations():
    """Test various combinations of source_type and record_scope"""
    print("=" * 70)
    print("Testing /reqcomplex Endpoint - All Variations")
    print("=" * 70)
    
    # Variation 1: File upload with different record scopes
    job_ids = []
    
    print("\n--- VARIATION 1: File Upload with 'all' scope ---")
    job_id = test_reqcomplex_with_file(
        issue_key="HPPDMCM-8888",
        file_path="test_data.txt",
        record_scope="all"
    )
    if job_id:
        job_ids.append(job_id)
        time.sleep(2)
    
    print("\n--- VARIATION 2: File Upload with 'selected' scope ---")
    job_id = test_reqcomplex_with_file(
        issue_key="HPPDMCM-8889",
        file_path="test_data.txt",
        record_scope="selected"
    )
    if job_id:
        job_ids.append(job_id)
        time.sleep(2)
    
    print("\n--- VARIATION 3: SharePoint Link ---")
    job_id = test_reqcomplex_with_link(
        issue_key="HPPDMCM-8890",
        sharepoint_link="https://sharepoint.example.com/documents/test.xlsx",
        record_scope="all"
    )
    if job_id:
        job_ids.append(job_id)
        time.sleep(2)
    
    print("\n--- VARIATION 4: Database Source ---")
    job_id = test_reqcomplex_with_db(
        issue_key="HPPDMCM-8891",
        db_name="EPDM",
        record_scope="all"
    )
    if job_id:
        job_ids.append(job_id)
        time.sleep(2)
    
    # Check status of all jobs
    if job_ids:
        print("\n" + "=" * 70)
        print("Checking Status of All Jobs")
        print("=" * 70)
        for job_id in job_ids:
            test_check_job_status(job_id)
            time.sleep(1)

if __name__ == "__main__":
    print("=" * 70)
    print("Testing /reqcomplex Endpoint - datagen_v3.py")
    print("=" * 70)
    
    print("\nChoose test mode:")
    print("1. Test all variations")
    print("2. Test specific file upload")
    print("3. Check existing job status")
    
    choice = input("\nEnter choice (1-3, default=1): ").strip()
    
    if choice == "3":
        job_id = input("Enter Job ID to check: ").strip()
        if job_id:
            test_check_job_status(job_id)
    elif choice == "2":
        issue = input("Enter Jira Issue Key (e.g., HPPDMCM-8888): ").strip() or "HPPDMCM-8746"
        file_path = input("Enter file path (or press Enter to create sample): ").strip() or "test_data.txt"
        scope = input("Enter record scope (all/selected, default=all): ").strip() or "all"
        job_id = test_reqcomplex_with_file(issue, file_path, scope)
        if job_id:
            print(f"\nJob created: {job_id}")
            time.sleep(3)
            test_check_job_status(job_id)
    else:
        test_with_variations()
    
    print("\n" + "=" * 70)

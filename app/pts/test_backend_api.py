"""
PTS Backend API Testing Script
Tests the PTS backend API deployed in AKS

Usage:
    python test_backend_api.py --url https://your-aks-service.com/api/pts
    
Or modify API_BASE_URL directly in this script
"""

import requests
import argparse
import json
import os
from pathlib import Path
from typing import Dict, List, Optional
import time
import urllib3

# Disable SSL warnings when verify=False is used
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Default API base URL - AKS deployment
API_BASE_URL = "https://dev-aiasstsvc-bff-1.aisvc.aksnp.azure.kp.org/api/pts"


class PTSAPITester:
    def __init__(self, base_url: str, verify_ssl: bool = False):
        self.base_url = base_url.rstrip('/')
        self.session_id = f"test_session_{int(time.time())}"
        self.sas_urls = {}
        self.verify_ssl = verify_ssl
        
    def print_section(self, title: str):
        """Print a section header"""
        print("\n" + "="*60)
        print(f"  {title}")
        print("="*60)
    
    def print_success(self, message: str):
        """Print success message"""
        print(f"✓ {message}")
    
    def print_error(self, message: str):
        """Print error message"""
        print(f"✗ {message}")
    
    def print_info(self, message: str):
        """Print info message"""
        print(f"ℹ {message}")
    
    def test_health(self) -> bool:
        """Test if the API is reachable"""
        self.print_section("Testing API Health")
        
        # Try multiple endpoints to diagnose the issue
        endpoints_to_try = [
            ("/sessions", "Sessions endpoint"),
            ("", "Base API endpoint"),
            ("/health", "Health check endpoint"),
        ]
        
        for endpoint, description in endpoints_to_try:
            try:
                url = f"{self.base_url}{endpoint}"
                self.print_info(f"Trying {description}: {url}")
                
                response = requests.get(url, timeout=10, verify=self.verify_ssl)
                self.print_info(f"  Status: {response.status_code}")
                
                if response.status_code in [200, 404, 405]:  # 404/405 means API is up but endpoint may not exist
                    self.print_success(f"API is reachable at {self.base_url}")
                    self.print_info(f"  Response headers: {dict(response.headers)}")
                    if response.text:
                        self.print_info(f"  Response preview: {response.text[:200]}")
                    return True
                elif response.status_code == 502:
                    self.print_error(f"Bad Gateway (502) - Backend service may be down or not responding")
                    self.print_info(f"  Check if the PTS service is running in AKS")
                    self.print_info(f"  Check ingress/service configuration")
                elif response.status_code == 503:
                    self.print_error(f"Service Unavailable (503) - Backend may be starting up")
                elif response.status_code == 504:
                    self.print_error(f"Gateway Timeout (504) - Backend is too slow to respond")
                else:
                    self.print_error(f"Unexpected status code: {response.status_code}")
                    
            except requests.exceptions.Timeout:
                self.print_error(f"Request timeout for {description}")
            except requests.exceptions.ConnectionError as e:
                self.print_error(f"Connection error for {description}: {e}")
            except requests.exceptions.RequestException as e:
                self.print_error(f"Request failed for {description}: {e}")
        
        self.print_error("Could not reach any API endpoint")
        return False
    
    def test_get_upload_urls_loadrunner(self) -> bool:
        """Test getting SAS URLs for LoadRunner files"""
        self.print_section("Testing: Get Upload URLs (LoadRunner)")
        try:
            payload = {
                "run_id": self.session_id,
                "source_type": "loadrunner"
            }
            
            response = requests.post(
                f"{self.base_url}/get-upload-urls",
                json=payload,
                timeout=30
            )
            
            if response.status_code == 200:
                data = response.json()
                sas_urls = data.get("sas_urls", [])
                self.print_success(f"Retrieved {len(sas_urls)} SAS URLs for LoadRunner")
                
                # Store for later use
                for item in sas_urls:
                    filename = item.get("filename")
                    self.sas_urls[filename] = item.get("sas_url")
                    self.print_info(f"  - {filename}")
                
                return True
            else:
                self.print_error(f"Failed to get URLs: {response.status_code}")
                self.print_error(f"Response: {response.text}")
                return False
                
        except Exception as e:
            self.print_error(f"Error: {e}")
            return False
    
    def test_get_upload_urls_azure(self, filenames: List[str]) -> bool:
        """Test getting SAS URLs for Azure files"""
        self.print_section("Testing: Get Upload URLs (Azure)")
        try:
            payload = {
                "run_id": self.session_id,
                "source_type": "azure",
                "azure_filenames": filenames
            }
            
            response = requests.post(
                f"{self.base_url}/get-upload-urls",
                json=payload,
                timeout=30,
                verify=self.verify_ssl
            )
            
            if response.status_code == 200:
                data = response.json()
                sas_urls = data.get("sas_urls", [])
                self.print_success(f"Retrieved {len(sas_urls)} SAS URLs for Azure")
                
                for item in sas_urls:
                    filename = item.get("filename")
                    self.sas_urls[filename] = item.get("sas_url")
                    self.print_info(f"  - {filename}")
                
                return True
            else:
                self.print_error(f"Failed to get URLs: {response.status_code}")
                self.print_error(f"Response: {response.text}")
                return False
                
        except Exception as e:
            self.print_error(f"Error: {e}")
            return False
    
    def test_upload_file(self, file_path: str, sas_url: str) -> bool:
        """Upload a file using SAS URL"""
        filename = os.path.basename(file_path)
        self.print_info(f"Uploading {filename}...")
        
        try:
            if not os.path.exists(file_path):
                self.print_error(f"File not found: {file_path}")
                return False
            
            with open(file_path, 'rb') as f:
                data = f.read()
            
            response = requests.put(
                sas_url,
                data=data,
                headers={"x-ms-blob-type": "BlockBlob"},
                timeout=60,
                verify=self.verify_ssl
            )
            
            if 200 <= response.status_code < 300:
                self.print_success(f"Uploaded {filename} ({len(data)} bytes)")
                return True
            else:
                self.print_error(f"Upload failed: {response.status_code}")
                return False
                
        except Exception as e:
            self.print_error(f"Error uploading {filename}: {e}")
            return False
    
    def test_upload_sla_file(self, file_path: str) -> bool:
        """Test uploading SLA file"""
        self.print_section("Testing: Upload SLA File")
        
        try:
            # Use the actual filename for SLA upload
            sla_filename = os.path.basename(file_path)
            payload = {
                "run_id": self.session_id,
                "source_type": "sla",
                "sla_filename": sla_filename
            }
            response = requests.post(
                f"{self.base_url}/get-upload-urls",
                json=payload,
                timeout=30,
                verify=self.verify_ssl
            )
            if response.status_code != 200:
                self.print_error(f"Failed to get SLA upload URL: {response.status_code}")
                return False
            sas_data = response.json()
            sas_urls = sas_data.get("sas_urls", [])
            if not sas_urls:
                self.print_error("No SAS URL returned for SLA file")
                return False
            sas_url = sas_urls[0].get("sas_url")
            # Upload the file
            return self.test_upload_file(file_path, sas_url)
        except Exception as e:
            self.print_error(f"Error: {e}")
            return False
    
    def test_load_sla(self) -> bool:
        """Test loading SLA data"""
        self.print_section("Testing: Load SLA Data")
        
        try:
            response = requests.post(
                f"{self.base_url}/load-sla/{self.session_id}",
                timeout=30,
                verify=self.verify_ssl
            )
            
            if response.status_code == 200:
                data = response.json()
                sla_data = data.get("sla_data", {})
                response_time_sla = sla_data.get("response_time_sla", {})
                tps_data = sla_data.get("tps", {})
                
                self.print_success(f"Loaded SLA data")
                self.print_info(f"  - Response Time SLAs: {len(response_time_sla)}")
                self.print_info(f"  - TPS Data: {len(tps_data)}")
                
                return True
            else:
                self.print_error(f"Failed to load SLA: {response.status_code}")
                self.print_error(f"Response: {response.text}")
                return False
                
        except Exception as e:
            self.print_error(f"Error: {e}")
            return False
    
    def test_check_session_files(self, source_type: str = "loadrunner") -> bool:
        """Test checking session files in blob storage"""
        self.print_section("Testing: Check Session Files")
        
        try:
            response = requests.get(
                f"{self.base_url}/check-session-files/{self.session_id}",
                params={"source_type": source_type},
                timeout=30,
                verify=self.verify_ssl
            )
            
            if response.status_code == 200:
                data = response.json()
                data_files = data.get("data_files", {})
                found = data_files.get("found", [])
                missing = data_files.get("missing", [])
                
                self.print_success(f"Session file check complete")
                self.print_info(f"  - Found: {len(found)} files")
                self.print_info(f"  - Missing: {len(missing)} files")
                
                if found:
                    for f in found:
                        self.print_info(f"    ✓ {f}")
                
                return True
            else:
                self.print_error(f"Failed to check files: {response.status_code}")
                return False
                
        except Exception as e:
            self.print_error(f"Error: {e}")
            return False
    
    def test_run_analysis(self, source_type: str = "loadrunner") -> bool:
        """Test running analysis workflow"""
        self.print_section("Testing: Run Analysis Workflow")
        
        try:
            payload = {"source_type": source_type}
            
            self.print_info("Starting analysis (this may take a while)...")
            response = requests.post(
                f"{self.base_url}/run-session-workflow",
                params={"session_id": self.session_id},
                json=payload,
                timeout=300,  # 5 minutes timeout
                verify=self.verify_ssl
            )
            
            if response.status_code == 200:
                data = response.json()
                self.print_success("Analysis completed!")
                
                # Print summary if available
                result = data.get("analysis_result", {})
                if result:
                    self.print_info(f"Analysis result keys: {list(result.keys())}")
                
                return True
            else:
                self.print_error(f"Analysis failed: {response.status_code}")
                self.print_error(f"Response: {response.text}")
                return False
                
        except Exception as e:
            self.print_error(f"Error: {e}")
            return False
    
    def test_get_session(self) -> bool:
        """Test getting session data"""
        self.print_section("Testing: Get Session Data")
        
        try:
            response = requests.get(
                f"{self.base_url}/session/{self.session_id}",
                timeout=30,
                verify=self.verify_ssl
            )
            
            if response.status_code == 200:
                data = response.json()
                status = data.get("status", "unknown")
                
                self.print_success(f"Retrieved session data")
                self.print_info(f"  - Status: {status}")
                self.print_info(f"  - Has Summary: {bool(data.get('summary'))}")
                self.print_info(f"  - Has Report: {bool(data.get('report'))}")
                self.print_info(f"  - Report URL: {data.get('report_url', 'N/A')}")
                
                return True
            else:
                self.print_error(f"Failed to get session: {response.status_code}")
                return False
                
        except Exception as e:
            self.print_error(f"Error: {e}")
            return False
    
    def test_chat(self, question: str, source_type: str = "loadrunner") -> bool:
        """Test chat endpoint"""
        self.print_section(f"Testing: Chat - '{question}'")
        
        try:
            payload = {
                "question": question,
                "source_type": source_type
            }
            
            response = requests.post(
                f"{self.base_url}/chat",
                params={"session_id": self.session_id},
                json=payload,
                timeout=60,
                verify=self.verify_ssl
            )
            
            if response.status_code == 200:
                data = response.json()
                answer = data.get("answer", "")
                
                self.print_success("Chat response received")
                self.print_info(f"Answer: {answer[:200]}..." if len(answer) > 200 else f"Answer: {answer}")
                
                return True
            else:
                self.print_error(f"Chat failed: {response.status_code}")
                self.print_error(f"Response: {response.text}")
                return False
                
        except Exception as e:
            self.print_error(f"Error: {e}")
            return False


def create_sample_csv(filepath: str, content: str):
    """Create a sample CSV file for testing"""
    with open(filepath, 'w') as f:
        f.write(content)


def main():
    parser = argparse.ArgumentParser(description="Test PTS Backend API")
    parser.add_argument("--url", type=str, help="API base URL (e.g., https://your-aks.com/api/pts)")
    parser.add_argument("--sla-file", type=str, help="Path to SLA file (Excel or CSV)")
    parser.add_argument("--test-file", type=str, help="Path to a test data file to upload")
    parser.add_argument("--source-type", type=str, default="loadrunner", 
                       choices=["loadrunner", "dynatrace", "azure"],
                       help="Source type for testing")
    parser.add_argument("--verify-ssl", action="store_true", 
                       help="Verify SSL certificates (default: False for self-signed certs)")
    
    args = parser.parse_args()
    
    # Use provided URL or default
    api_url = args.url if args.url else API_BASE_URL
    
    print("\n" + "="*60)
    print("  PTS Backend API Testing")
    print("="*60)
    print(f"API URL: {api_url}")
    print(f"Source Type: {args.source_type}")
    print(f"SSL Verification: {'Enabled' if args.verify_ssl else 'Disabled (using self-signed certs)'}")
    print("="*60)
    
    # Initialize tester
    tester = PTSAPITester(api_url, verify_ssl=args.verify_ssl)
    
    # Test 1: Health check
    if not tester.test_health():
        print("\n⚠ API is not reachable. Stopping tests.")
        return
    
    # Test 2: Get upload URLs
    if args.source_type == "azure":
        # Test with sample Azure filenames
        azure_files = ["AzureData_Test.csv", "AzureMetrics.xlsx"]
        tester.test_get_upload_urls_azure(azure_files)
    else:
        tester.test_get_upload_urls_loadrunner()
    

    # Test 3: Upload SLA file from directory
    sla_dir = r"C:\Users\Y768745\OneDrive - Kaiser Permanente\Documents\ETS-PerformanceTestData\Raw Data\Raw Data"
    sla_files = list(Path(sla_dir).glob("SLA*.csv")) + list(Path(sla_dir).glob("SLA*.xlsx"))
    if sla_files:
        for sla_file in sla_files:
            tester.print_section(f"Uploading SLA file: {sla_file}")
            tester.test_upload_sla_file(str(sla_file))
            tester.test_load_sla()
    else:
        tester.print_error(f"No SLA files found in {sla_dir}")

    # Test 4: Upload all LoadRunner CSV files from directory
    lr_dir = r"C:\Users\Y768745\OneDrive - Kaiser Permanente\Documents\ETS-PerformanceTestData\Raw Data\Raw Data\LoadRunner"
    lr_files = list(Path(lr_dir).glob("*.csv"))
    if lr_files:
        for lr_file in lr_files:
            filename = os.path.basename(lr_file)
            if filename in tester.sas_urls:
                tester.print_section(f"Uploading LoadRunner file: {lr_file}")
                tester.test_upload_file(str(lr_file), tester.sas_urls[filename])
            else:
                tester.print_error(f"No SAS URL for {filename}")
    else:
        tester.print_error(f"No LoadRunner files found in {lr_dir}")

    # Test 5: Check session files
    tester.test_check_session_files(args.source_type)

    # Test 6: Get session data
    tester.test_get_session()

    # Test 7: Chat (only if analysis was run)
    # tester.test_chat("What is the average response time?", args.source_type)

    print("\n" + "="*60)
    print("  Testing Complete!")
    print("="*60)
    print(f"\nSession ID: {tester.session_id}")
    print("\nTo run analysis with uploaded files, use:")
    print(f"  tester.test_run_analysis('{args.source_type}')")
    print("\n")


if __name__ == "__main__":
    main()

# PTS Backend API Testing

This directory contains testing scripts for the PTS backend API.

## test_backend_api.py

Comprehensive testing script for the PTS backend API deployed in AKS or running locally.

### Usage

#### Basic Usage (Local)
```bash
python test_backend_api.py
```

#### Test AKS Deployment
```bash
python test_backend_api.py --url https://dev-aiasstsvc-bff-1.aisvc.aksnp.azure.kp.org/api/pts
```

#### Upload SLA File
```bash
python test_backend_api.py \
  --url https://dev-aiasstsvc-bff-1.aisvc.aksnp.azure.kp.org/api/pts \
  --sla-file path/to/SLA_Limits.xlsx
```

#### Upload Test Data File
```bash
python test_backend_api.py \
  --url https://dev-aiasstsvc-bff-1.aisvc.aksnp.azure.kp.org/api/pts \
  --source-type loadrunner \
  --test-file path/to/AverageTransactionResponseTime.csv
```

#### Test Azure Source Type
```bash
python test_backend_api.py \
  --url https://dev-aiasstsvc-bff-1.aisvc.aksnp.azure.kp.org/api/pts \
  --source-type azure
```

### Command Line Arguments

- `--url`: API base URL (default: https://dev-aiasstsvc-bff-1.aisvc.aksnp.azure.kp.org/api/pts)
- `--sla-file`: Path to SLA limits file (Excel or CSV)
- `--test-file`: Path to a test data file to upload
- `--source-type`: Source type - loadrunner, dynatrace, or azure (default: loadrunner)

### What It Tests

1. **API Health Check** - Verifies the API is reachable
2. **Get Upload URLs** - Tests SAS URL generation for file uploads
3. **Upload SLA File** - Tests uploading and loading SLA configuration
4. **Upload Test Files** - Tests uploading data files to blob storage
5. **Check Session Files** - Verifies files in blob storage
6. **Get Session Data** - Retrieves session information
7. **Chat Interface** - Tests the chat/Q&A endpoint

### Example Output

```
============================================================
  PTS Backend API Testing
============================================================
API URL: https://dev-aiasstsvc-bff-1.aisvc.aksnp.azure.kp.org/api/pts
Source Type: loadrunner
============================================================

============================================================
  Testing API Health
============================================================
✓ API is reachable at https://dev-aisvc-bff-1.aisvc.aksnp.azure.kp.org/api/pts

============================================================
  Testing: Get Upload URLs (LoadRunner)
============================================================
✓ Retrieved 6 SAS URLs for LoadRunner
ℹ   - AverageTransactionResponseTime.csv
ℹ   - ConnectionsPerSecond.csv
ℹ   - ControllerandLoadGeneratorsResources.csv
...

============================================================
  Testing Complete!
============================================================

Session ID: test_session_1733097234
```

### Sample Test Files

Create sample CSV files for testing:

#### Sample LoadRunner File (AverageTransactionResponseTime.csv)
```csv
Transaction Name,Average,Minimum,Maximum,Std. Deviation
Login,1.234,0.500,3.456,0.234
Search,2.345,1.000,5.678,0.456
Checkout,3.456,2.000,7.890,0.678
```

#### Sample SLA File (SLA_Limits.xlsx or SLA_Limits.csv)
```csv
Transaction Name,Transaction per second,Response time SLA (95th percentile)
Login,10,2.0
Search,20,3.0
Checkout,5,5.0
```

### Programmatic Usage

You can also use the `PTSAPITester` class directly in your Python code:

```python
from test_backend_api import PTSAPITester

# Initialize tester
tester = PTSAPITester("https://dev-aiasstsvc-bff-1.aisvc.aksnp.azure.kp.org/api/pts")

# Test API health
if tester.test_health():
    # Get upload URLs
    tester.test_get_upload_urls_loadrunner()
    
    # Upload a file
    if "AverageTransactionResponseTime.csv" in tester.sas_urls:
        tester.test_upload_file(
            "path/to/file.csv",
            tester.sas_urls["AverageTransactionResponseTime.csv"]
        )
    
    # Run analysis
    tester.test_run_analysis("loadrunner")
    
    # Get results
    tester.test_get_session()
    
    # Ask questions
    tester.test_chat("What is the average response time for Login?")
```

### Requirements

```bash
pip install requests
```

### Notes

- The script generates a unique session ID for each run using timestamp
- SAS URLs are valid for 1 hour by default
- Upload timeout is set to 60 seconds for files, 300 seconds for analysis
- All tests include detailed error messages and status codes

### Delete or replace an uploaded data file

`GET /api/pts/check-session-files/{session_id}?source_type=...` returns
`data_files.found` with the names actually stored in the session, and
`data_files.expected` with the supported upload slots. `data_files.missing`
contains expected slots that do not exist yet. Azure has no fixed upload slots,
so its `expected` and `missing` lists are empty. Use `found` for the uploaded
file list and `expected` for the LoadRunner and Dynatrace upload controls.
These slot names are used by the analyzers and do not necessarily reflect the
original name of the user's local file.

Call `DELETE /api/pts/session/{session_id}/files/{source_type}?filename=...`
with the exact filename returned by `check-session-files`, URL-encoded as a
query parameter. The source can be `loadrunner`, `dynatrace`, `azure`, or
another lowercase data-source name. This route does not delete SLA files or
analysis artifacts. It returns 404 if the file does not exist.

To replace a file, delete it and upload the new file using `get-upload-urls`.
Refresh `check-session-files` after deletion or upload. Existing analysis and
reports are preserved; rerun the analysis to reflect the changed inputs.

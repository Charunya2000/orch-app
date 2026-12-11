import subprocess
import json
import os

BASE_URL = "http://localhost:8080/api/v3/hppdm/format"
FILE_PATH = r"C:\Users\Y768745\OneDrive - Kaiser Permanente\Documents\HPPDM-TestData\mapping_2.xlsx"
ISSUE_KEY = "TEST-004"
MAPPING_SOURCE_COL = "Standard Trigger File"
MAPPING_TARGET_COL = "Current 'NV Provider Directory' File"  # ← adjust if needed
MAPPING_SHEET_IDX  = 0
DATA_SHEET_IDX     = 3

# ── Step 1: Get upload URL ────────────────────────────────────────────────────
print("\n── Step 1: Getting upload URL...")
resp = subprocess.run([
    "curl", "-s", "-X", "POST", f"{BASE_URL}/get-upload-url",
    "-H", "Content-Type: application/json",
    "-d", json.dumps({
        "file_name": os.path.basename(FILE_PATH),
        "issue_key": ISSUE_KEY,
    })
], capture_output=True, text=True)

data = json.loads(resp.stdout)
print(json.dumps(data, indent=2))

job_id  = data["job_id"]
sas_url = data["sas_url"]
print(f"\n✅ job_id:  {job_id}")
print(f"✅ sas_url: {sas_url[:80]}...")

# ── Step 2: Upload file via SAS URL ──────────────────────────────────────────
print("\n── Step 2: Uploading file to Azure Blob...")
upload = subprocess.run([
    "curl", "-s", "-X", "PUT", sas_url,
    "-H", "x-ms-blob-type: BlockBlob",
    "-H", "Content-Type: application/octet-stream",
    "--data-binary", f"@{FILE_PATH}",
    "-w", "\nHTTP_STATUS:%{http_code}"
], capture_output=True, text=True)

output = upload.stdout
if "HTTP_STATUS:201" in output or "HTTP_STATUS:200" in output:
    print("✅ File uploaded successfully")
else:
    print(f"❌ Upload failed: {output}")
    exit(1)

# ── Step 3: Confirm upload ────────────────────────────────────────────────────
print("\n── Step 3: Confirming upload...")
confirm = subprocess.run([
    "curl", "-s", "-X", "POST", f"{BASE_URL}/confirm-upload",
    "-H", "Content-Type: application/json",
    "-d", json.dumps({"job_id": job_id})
], capture_output=True, text=True)

confirm_data = json.loads(confirm.stdout)
print(json.dumps(confirm_data, indent=2))

if confirm_data.get("status") != "Uploaded":
    print("❌ Confirm failed — stopping.")
    exit(1)
print(f"✅ Confirmed: {confirm_data['file_size_mb']} MB")

# ── Step 4: Trigger conversion ────────────────────────────────────────────────
print("\n── Step 4: Triggering conversion...")
convert = subprocess.run([
    "curl", "-s", "-X", "POST", f"{BASE_URL}/convert",
    "-H", "Content-Type: application/json",
    "-d", json.dumps({
        "job_id":             job_id,
        "mapping_sheet_idx":  MAPPING_SHEET_IDX,
        "mapping_source_col": MAPPING_SOURCE_COL,
        "mapping_target_col": MAPPING_TARGET_COL,
        "data_sheet_idx":     DATA_SHEET_IDX,
        "source_encoding":    "auto",
    })
], capture_output=True, text=True)

convert_data = json.loads(convert.stdout)
print(json.dumps(convert_data, indent=2))

if convert_data.get("status") not in ("Processing", "Completed"):
    print("❌ Conversion trigger failed — stopping.")
    exit(1)
print(f"✅ Conversion started: {convert_data.get('message')}")

# ── Step 5: Poll status ───────────────────────────────────────────────────────
import time
print("\n── Step 5: Polling status...")

while True:
    time.sleep(5)
    status_resp = subprocess.run([
        "curl", "-s", f"{BASE_URL}/status/{job_id}"
    ], capture_output=True, text=True)

    status_data = json.loads(status_resp.stdout)
    status      = status_data.get("status")
    message     = status_data.get("message")
    print(f"  [{status}] {message}")

    if status == "Completed":
        print(f"\n✅ Done! {status_data.get('row_count'):,} rows converted.")
        print(f"   Download: {BASE_URL.replace('/api/v3/hppdm/format', '')}{status_data.get('file_path')}")
        break
    elif status == "Failed":
        print(f"\n❌ Conversion failed: {message}")
        break
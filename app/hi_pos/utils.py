import json
import math
from app.config import Config
global_config = Config()

from azure.storage.blob import BlobServiceClient
from azure.core.exceptions import ResourceNotFoundError


def save_to_blob(user_id: str, memory_content: str, blob_prefix) -> None:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"{blob_prefix}/{user_id}.json"

    memory_data = {"memory": memory_content}
    memory_json = json.dumps(memory_data, indent=4)

    # Upload to blob 
    blob_client = container_client.get_blob_client(blob_name)
    blob_client.upload_blob(memory_json, overwrite=True)
    if blob_client.exists():
        print(f"[Blob] Successfully saved to {blob_name}")
    else:
        print(f"[Blob] Failed to save to {blob_name}")

def load_from_blob(user_id: str, blob_prefix) -> str:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    
    try:
        blob_name = f"{blob_prefix}/{user_id}.json"

        blob_client = container_client.get_blob_client(blob_name)
        blob_data = blob_client.download_blob().readall()
        previous_memory_data = json.loads(blob_data)
        return previous_memory_data.get("memory", "")

    except ResourceNotFoundError:
        print(f"No Memory found for user {user_id}")
        return ""


def convert_nan_to_string(obj):
    if isinstance(obj, dict):
        return {k: convert_nan_to_string(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [convert_nan_to_string(item) for item in obj]
    elif isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        return "none"
    elif obj is None:
        return "none"
    else:
        return obj

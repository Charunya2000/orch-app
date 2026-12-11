import json
from azure.storage.blob import BlobServiceClient
from azure.core.exceptions import ResourceNotFoundError

from app.config import Config
global_config = Config()

def save_to_blob(user_id: str,smart_note_id: str, memory_content: str, blob_prefix) -> None:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"{blob_prefix}/{user_id}/{smart_note_id}.json"

    memory_data = {"memory": memory_content}
    memory_json = json.dumps(memory_data)

    # Upload to blob 
    blob_client = container_client.get_blob_client(blob_name)
    blob_client.upload_blob(memory_json, overwrite=True)


def load_from_blob(user_id: str, smart_note_id: str, blob_prefix) -> str:
    
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    
    try:
        blob_name = f"{blob_prefix}/{user_id}/{smart_note_id}.json"

        blob_client = container_client.get_blob_client(blob_name)
        blob_data = blob_client.download_blob().readall()
        previous_memory_data = json.loads(blob_data)
        return previous_memory_data.get("memory", "")

    except ResourceNotFoundError:
        return ""

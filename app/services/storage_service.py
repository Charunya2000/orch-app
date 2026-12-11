from azure.storage.blob import BlobServiceClient, ContainerClient
import logging

class StorageService:
    def __init__(self, conn_str: str, container_name: str):
        self.blob_service_client = BlobServiceClient.from_connection_string(conn_str)
        self.container_name = container_name

    def get_container_client(self) -> ContainerClient:
        return self.blob_service_client.get_container_client(self.container_name)

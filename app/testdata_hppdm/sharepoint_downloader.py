"""
SharePoint Downloader Module

This module provides functionality to download files from SharePoint and upload them
to Azure Blob Storage. It handles authentication using MSAL (Microsoft Authentication Library)
and supports streaming downloads for efficient memory usage.
"""

import re
import gc
import jwt
import msal
import httpx
import requests
import logging
import traceback
from datetime import datetime
from typing import Optional
from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobServiceClient


logger = logging.getLogger(__name__)


class SharePointDownloader:
    """
    A class to handle downloading files from SharePoint and uploading them to Azure Blob Storage.
    Uses certificate-based authentication via MSAL.
    """
    
    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        thumbprint: str,
        private_key: str,
        certificate: str,
        site_url: str
    ):
        """
        Initialize the SharePoint Downloader.
        
        Args:
            tenant_id: Azure AD tenant ID
            client_id: Azure AD application (client) ID
            thumbprint: Certificate thumbprint for authentication
            private_key: Private key content for certificate authentication
            certificate: Certificate content for authentication
            site_url: Base SharePoint site URL (e.g., 'https://sp-cloud.kp.org/sites/...')
        """
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.thumbprint = thumbprint
        self.private_key = private_key
        self.certificate = certificate
        self.site_url = site_url
        self.access_token = None
        self.scope_url = "https://sp-cloud.kp.org"

    @staticmethod
    def sharepoint_link_to_relative_path(link: str) -> str:
        """
        Converts a SharePoint sharing link to a server-relative file path.
        
        Args:
            link: SharePoint sharing link URL
            
        Returns:
            Server-relative file path
            
        Raises:
            ValueError: If the link format is invalid
        """
        match = re.search(r"/r(/.+?)(?:\?|$)", link)
        if not match:
            raise ValueError("Invalid SharePoint link format")
        return match.group(1)

    @staticmethod
    def is_token_expired(token: str) -> bool:
        """
        Check if a JWT token is expired.
        
        Args:
            token: JWT token string
            
        Returns:
            True if token is expired or invalid, False otherwise
        """
        try:
            decoded_token = jwt.decode(token, options={"verify_signature": False})
            if not decoded_token or 'exp' not in decoded_token:
                raise ValueError('Invalid token')
            current_time = int(datetime.now().timestamp())
            return decoded_token['exp'] < current_time
        except Exception:
            return True

    def create_msal_client(self) -> msal.ConfidentialClientApplication:
        """
        Create an MSAL confidential client application for authentication.
        
        Returns:
            MSAL ConfidentialClientApplication instance
        """
        authority = f"https://login.microsoftonline.com/{self.tenant_id}"
        return msal.ConfidentialClientApplication(
            client_id=self.client_id,
            authority=authority,
            client_credential={
                "thumbprint": self.thumbprint,
                "private_key": self.private_key,
                "certificate": self.certificate
            }
        )

    def get_access_token(self) -> str:
        """
        Acquire an access token for SharePoint API access.
        
        Returns:
            Access token string
            
        Raises:
            RuntimeError: If token acquisition fails
        """
        msal_client = self.create_msal_client()
        token_response = msal_client.acquire_token_for_client(scopes=[f'{self.scope_url}/.default'])
        if 'access_token' in token_response:
            return token_response['access_token']
        else:
            raise RuntimeError(
                f"Error in token response: {token_response.get('error_description', token_response)}"
            )

    def validate_and_acquire_token(self) -> str:
        """
        Validate required credentials and acquire/refresh access token if needed.
        
        Returns:
            Valid access token
            
        Raises:
            ValueError: If required credentials are missing
        """
        if not all([self.client_id, self.tenant_id, self.certificate, self.private_key, self.thumbprint]):
            raise ValueError("One or more required environment variables are missing.")
        
        if self.access_token is None or self.is_token_expired(self.access_token):
            self.access_token = self.get_access_token()
        
        return self.access_token

    def download_file(self, sharepoint_link: str, local_filename: Optional[str] = None) -> bool:
        """
        Download a file from SharePoint to local filesystem.
        
        Args:
            sharepoint_link: SharePoint sharing link URL
            local_filename: Optional local filename to save to (defaults to filename from link)
            
        Returns:
            True if download succeeded, False otherwise
        """
        access_token = self.validate_and_acquire_token()
        file_relative_path = self.sharepoint_link_to_relative_path(sharepoint_link)
        
        if not local_filename:
            local_filename = file_relative_path.split('/')[-1]
        
        headers = {"Authorization": f"Bearer {access_token}"}
        endpoint = f"{self.site_url}/_api/web/GetFileByServerRelativeUrl('{file_relative_path}')/$value"
        
        response = requests.get(endpoint, headers=headers)
        
        if response.status_code == 200:
            with open(local_filename, 'wb') as f:
                f.write(response.content)
            print(f"File downloaded successfully to {local_filename}")
            return True
        else:
            print(f"Failed to download file. Status code: {response.status_code}")
            print(response.text)
            return False

    async def download_file_from_sharepoint(
        self,
        sharepoint_link: str,
        blob_name: str,
        azure_connection_string: str,
        container_name: str = "hptsapis",
        track_memory_func: Optional[callable] = None
    ) -> str:
        """
        Asynchronously download a file from SharePoint and upload to Azure Blob Storage in chunks.
        Uses append blob strategy for efficient memory usage.
        
        Args:
            sharepoint_link: SharePoint sharing link URL
            blob_name: Name for the blob in Azure Storage
            azure_connection_string: Azure Blob Storage connection string
            container_name: Azure container name (default: "hptsapis")
            track_memory_func: Optional function to call for memory tracking
            
        Returns:
            Success message with transfer statistics
            
        Raises:
            ValueError: If authentication, download, or upload fails
        """
        try:
            # Validate token
            print(f"Starting SharePoint to Azure Blob transfer {blob_name}")
            try:
                access_token = self.validate_and_acquire_token()
            except Exception as e:
                raise ValueError(f"Failed to acquire authentication token: {str(e)}")

            # Extract file path
            try:
                file_relative_path = self.sharepoint_link_to_relative_path(sharepoint_link)
            except ValueError as e:
                raise ValueError(f"Invalid SharePoint link format: {sharepoint_link}. {str(e)}")

            headers = {"Authorization": f"Bearer {access_token}"}
            endpoint = f"{self.site_url}/_api/web/GetFileByServerRelativeUrl('{file_relative_path}')/$value"

            # Prepare Azure Blob Storage
            try:
                blob_service_client = BlobServiceClient.from_connection_string(azure_connection_string)
                container_client = blob_service_client.get_container_client(container_name)
                try:
                    container_client.get_container_properties()
                except ResourceNotFoundError:
                    container_client.create_container()
                blob_client = container_client.get_blob_client(blob_name)
            except Exception as e:
                raise ValueError(f"Failed to initialize Azure Blob Storage: {str(e)}")

            # Create append blob
            try:
                # Check if blob already exists
                try:
                    blob_client.get_blob_properties()
                    blob_exists = True
                    blob_client.delete_blob()
                    blob_client.create_append_blob()
                except ResourceNotFoundError:
                    blob_exists = False
                
                # Create append blob if it doesn't exist
                if not blob_exists:
                    blob_client.create_append_blob()
                    
            except Exception as e:
                raise ValueError(f"Failed to create append blob: {str(e)}")
                
            chunk_size = 1 * 1024 * 1024  # 1MB per chunk
            chunk_index = 0
            total_bytes_downloaded = 0

            try:
                timeout_config = httpx.Timeout(connect=30.0, read=300.0, write=30.0, pool=30.0)
                async with httpx.AsyncClient(timeout=timeout_config) as client:
                    async with client.stream("GET", endpoint, headers=headers) as response:
                        if response.status_code != 200:
                            error_body = await response.aread()
                            raise Exception(
                                f"Failed to download file from SharePoint. "
                                f"Status code: {response.status_code}. "
                                f"Details: {error_body.decode('utf-8', errors='ignore')[:200]}..."
                            )

                        if track_memory_func:
                            track_memory_func("Before downloading SharePoint file (streaming with immediate append)")
                        
                        chunks_found = False
                        
                        async for chunk in response.aiter_bytes(chunk_size):
                            if not chunk:
                                continue
                                
                            chunks_found = True
                            chunk_index += 1
                            total_bytes_downloaded += len(chunk)
                            
                            try:
                                # Append block immediately instead of staging
                                blob_client.append_block(chunk)
                                
                                if track_memory_func:
                                    track_memory_func(
                                        f"After appending chunk {chunk_index} ({len(chunk)/1024:.1f}KB) "
                                        f"to Azure Blob from SharePoint - Total: {total_bytes_downloaded/1024/1024:.2f}MB"
                                    )

                                # Force garbage collection every 5 chunks to manage memory
                                if chunk_index % 5 == 0:
                                    gc.collect()
                                    
                            except Exception as e:
                                raise ValueError(f"Failed to append chunk {chunk_index} to Azure Blob: {str(e)}")
                        
                        if not chunks_found:
                            raise ValueError("No data received from SharePoint link or file is empty")
                            
                        if track_memory_func:
                            track_memory_func(
                                f"SharePoint download complete - {chunk_index} chunks, "
                                f"{total_bytes_downloaded/1024/1024:.2f}MB total"
                            )
                        
                        return (
                            f"Uploaded from Sharepoint to Azure Blob - "
                            f"{total_bytes_downloaded/1024/1024:.2f}MB in {chunk_index} chunks"
                        )
                        
            except httpx.RequestError as e:
                raise ValueError(f"Error making request to SharePoint: {str(e)}")
            except httpx.TimeoutException as e:
                raise ValueError(f"Request to SharePoint timed out: {str(e)}")
                
        except Exception as e:
            logger.error(f"SharePoint to Azure Blob transfer failed: {str(e)}")
            logger.error(traceback.format_exc())
            raise  # Re-raise for higher-level handling

"""
Azure Blob Job Store Module

This module provides a job storage implementation using Azure Blob Storage
as the backend instead of MongoDB. Jobs are stored as JSON files in blob storage.
"""

import json
import logging
import os
from datetime import datetime
from typing import Dict, Any, Optional
from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobServiceClient

logger = logging.getLogger(__name__)


class AzureBlobJobStore:
    """
    A job store that uses Azure Blob Storage to persist job metadata.
    Each job is stored as a separate JSON blob in the specified container.
    """

    _MAX_CACHE       = 100
    _TERMINAL_STATES = frozenset({"Completed", "Failed"})
    
    def __init__(self, connection_string: str, container_name: str = "job-metadata"):
        """
        Initialize the Azure Blob Job Store.
        
        Args:
            connection_string: Azure Blob Storage connection string
            container_name: Name of the container to store job metadata (default: "job-metadata")
        """
        self._connection_string = connection_string
        self._container_name = container_name
        self.blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        self.container_client = self.blob_service_client.get_container_client(container_name)
        # In-memory fallback so status checks work even if Azure blob has a transient error
        self._memory_cache: Dict[str, Dict[str, Any]] = {}

        # Create container if it doesn't exist
        try:
            self.container_client.get_container_properties()
            logger.info("[JobStore] Connected to container '%s'", container_name)
        except Exception as e:
            logger.warning("[JobStore] Container '%s' not found, attempting to create: %s", container_name, str(e))
            try:
                self.container_client.create_container()
                logger.info("[JobStore] Container '%s' created successfully", container_name)
            except Exception as ce:
                logger.error("[JobStore] Failed to create container '%s': %s", container_name, str(ce))

    def _ensure_client(self) -> None:
        """Recreate the Azure client if the HTTP transport has been closed."""
        try:
            # A lightweight probe — will raise ValueError if transport is closed
            self.container_client.get_container_properties()
        except ValueError:
            logger.warning("[JobStore] HTTP transport was closed; recreating Azure client")
            self.blob_service_client = BlobServiceClient.from_connection_string(self._connection_string)
            self.container_client = self.blob_service_client.get_container_client(self._container_name)
        except Exception:
            pass  # Other errors (auth, network) are handled by callers

    def _blob_name(self, job_id: str) -> str:
        """Generate blob name from job ID"""
        return f"{job_id}.json"

    def _serialize_for_json(self, obj: Any) -> Any:
        """
        Recursively convert datetime objects to isoformat strings for JSON serialization.
        
        Args:
            obj: Object to serialize (can be dict, list, datetime, or primitive)
            
        Returns:
            JSON-serializable version of the object
        """
        if isinstance(obj, dict):
            return {k: self._serialize_for_json(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [self._serialize_for_json(v) for v in obj]
        elif isinstance(obj, datetime):
            return obj.isoformat()
        else:
            return obj

    def insert_job(self, job_data: Dict[str, Any]) -> None:
        """
        Insert or update a job in blob storage.
        
        Args:
            job_data: Dictionary containing job information (must include "job_id" key)
        """
        job_id = job_data["job_id"]
        job_data_serialized = self._serialize_for_json(job_data)
        # Always write to in-memory cache first so status checks never miss
        self._memory_cache[job_id] = job_data_serialized
        self._prune_cache()
        self._ensure_client()
        try:
            blob_client = self.container_client.get_blob_client(self._blob_name(job_id))
            blob_client.upload_blob(json.dumps(job_data_serialized), overwrite=True)
            logger.debug("[JobStore] Inserted/updated job '%s' in blob storage", job_id)
        except Exception as e:
            logger.error("[JobStore] Failed to write job '%s' to blob storage (in-memory cache is up to date): %s", job_id, str(e))

    def _prune_cache(self) -> None:
        """Keep _memory_cache bounded. Evicts terminal-state entries first (oldest
        insertion order), then non-terminal entries if still over the limit."""
        if len(self._memory_cache) <= self._MAX_CACHE:
            return
        to_evict = len(self._memory_cache) - self._MAX_CACHE
        # Pass 1: terminal states (Completed / Failed) — safe to drop
        for key in list(self._memory_cache.keys()):
            if to_evict <= 0:
                break
            if self._memory_cache[key].get("status") in self._TERMINAL_STATES:
                del self._memory_cache[key]
                to_evict -= 1
        # Pass 2: oldest non-terminal entries if still over budget
        for key in list(self._memory_cache.keys()):
            if to_evict <= 0:
                break
            del self._memory_cache[key]
            to_evict -= 1
        logger.debug("[JobStore] Cache pruned to %d entries", len(self._memory_cache))

    def update_job(self, job_id: str, update_fields: Dict[str, Any]) -> None:
        """
        Update specific fields of an existing job.
        
        Args:
            job_id: ID of the job to update
            update_fields: Dictionary of fields to update
            
        Raises:
            ValueError: If job is not found
        """
        job = self.find_job(job_id)
        if not job:
            raise ValueError("Job not found")
        job.update(self._serialize_for_json(update_fields))
        self.insert_job(job)

    def find_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """
        Find a job by its ID.
        
        Args:
            job_id: ID of the job to find
            
        Returns:
            Job data dictionary or None if not found
        """
        # Try blob storage first
        self._ensure_client()
        blob_client = self.container_client.get_blob_client(self._blob_name(job_id))
        try:
            data = blob_client.download_blob().readall()
            return json.loads(data)
        except ResourceNotFoundError:
            pass
        except Exception as e:
            logger.error("[JobStore] Unexpected error reading job '%s' from blob, falling back to memory cache: %s", job_id, str(e))
        # Fall back to in-memory cache (covers same process lifetime)
        cached = self._memory_cache.get(job_id)
        if cached:
            logger.warning("[JobStore] Returning job '%s' from in-memory cache (blob miss)", job_id)
        return cached

    def find_one(self, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Find a job matching the query criteria.
        Currently only supports {"job_id": ...} or {"file_id": ...} queries.
        
        Args:
            query: Dictionary with search criteria
            
        Returns:
            Job data dictionary or None if not found
        """
        key, value = next(iter(query.items()))
        if key == "job_id":
            return self.find_job(value)
        
        # Scan all blobs for file_id match (inefficient, but works for small job counts)
        self._ensure_client()
        for blob in self.container_client.list_blobs():
            job = self.find_job(blob.name.replace('.json', ''))
            if job and job.get(key) == value:
                return job
        return None

    def update_one(self, query: Dict[str, Any], update_fields: Dict[str, Any]) -> None:
        """
        Update a job matching the query criteria.
        For backward compatibility with MongoDB-style API.
        
        Args:
            query: Dictionary with search criteria
            update_fields: Dictionary of fields to update (supports MongoDB-style {"$set": {...}})
            
        Raises:
            ValueError: If job is not found
        """
        job = self.find_one(query)
        if not job:
            raise ValueError("Job not found")
        
        # Support MongoDB-style {"$set": {...}} or flat dict
        if "$set" in update_fields:
            update_fields = update_fields["$set"]
        
        self.update_job(job["job_id"], update_fields)

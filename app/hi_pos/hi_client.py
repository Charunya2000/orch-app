import json
import os
import tempfile
import io
import uuid
from datetime import datetime
from typing import List, Optional, Dict, Any, Union
from fastapi import APIRouter, Header, UploadFile, File, Form, BackgroundTasks, HTTPException
from pydantic import BaseModel
from azure.storage.blob import BlobServiceClient, ContentSettings

from app.hi_pos.process_excel import process_excel
from app.hi_pos.process_pptx import process_pptx
from app.hi_pos.index import creat_index, creat_index_pptx, run_index, run_index_pptx, index_exists, index_exists_pptx
from app.hi_pos.utils import convert_nan_to_string


from app.config import Config

global_config = Config()
hipos_router = APIRouter()

# Schemas for requirements router
class RequirementRequest(BaseModel):
    query: str
    nuid: str
    filter: str
    doc_upload: Optional[dict] = None


class RequirementResponse(BaseModel):
    status: str
    id: str
    message: Optional[str] = None


class StatusResponse(BaseModel):
    id: str
    status: str
    message: Optional[str] = None
    file_name: Optional[str] = None
    created_at: Optional[str] = None
    completed_at: Optional[str] = None


# Helper functions for blob storage operations
def get_blob_service_client():
    """Get Azure Blob Service Client."""
    #connection_string = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
    connection_string = global_config.AZURE_BLOB_STRING
    if not connection_string:
        raise ValueError("Azure Storage Connection String not found in environment variables")
    return BlobServiceClient.from_connection_string(connection_string)

def save_status(job_id: str, status_data: Dict[str, Any]):
    """Save job status to Azure Blob Storage."""
    try:
        blob_service_client = get_blob_service_client()
        container_name = "hptsapis"
        blob_client = blob_service_client.get_blob_client(
            container=container_name, 
            blob=f"hipos/status-{job_id}.json"
        )
        
        # Convert to JSON string
        status_json = json.dumps(status_data)
        
        # Upload to blob with content settings
        blob_client.upload_blob(
            status_json, 
            overwrite=True,
            content_settings=ContentSettings(content_type="application/json")
        )
        return True
    except Exception as e:
        print(f"Error saving status to blob storage: {e}")
        return False

def get_status(job_id: str) -> Dict[str, Any]:
    """Get job status from Azure Blob Storage."""
    try:
        blob_service_client = get_blob_service_client()
        container_name = "hptsapis"
        blob_client = blob_service_client.get_blob_client(
            container=container_name, 
            blob=f"hi_pos/status-{job_id}.json"
        )
        
        # Download blob
        blob_data = blob_client.download_blob()
        status_json = blob_data.readall()
        
        # Parse JSON
        status_data = json.loads(status_json)
        return status_data
    except Exception as e:
        print(f"Error retrieving status from blob storage: {e}")
        return {"status": "unknown", "message": f"Error retrieving status: {str(e)}"}


@hipos_router.post("/file-process", response_model=RequirementResponse)
async def jira_endpoint(
    background_tasks: BackgroundTasks,  
    query: str = Form(None), 
    files: List[UploadFile] = File([]), 
    authorization: str = Header(None)
):
    # Initialize response variables
    job_id = str(uuid.uuid4())
    
    try:
        # Parse query data with error handling
        try:
            query_data = json.loads(query) if query else {}
        except json.JSONDecodeError:
            return RequirementResponse(
                status="error",
                id=job_id,
                message="Invalid JSON in query parameter"
            )
        
        smartnote_id = query_data.get('smartnote_id', '')
        
        # No files to process
        if not files:
            return RequirementResponse(
                status="error",
                id=job_id,
                message="No files provided for processing"
            )
        
        # Process only the first file for now
        file = files[0]
        file_name = file.filename
        file_name_, file_ext = os.path.splitext(file_name.lower())
        
        # Check if it's an Excel file
        if file_ext != '.xlsx' and file_ext != '.pptx':
            return RequirementResponse(
                status="error",
                id=job_id,
                message=f"Unsupported file format: {file_ext}. Only .xlsx files are supported."
            )
        
        # Read file data
        file_data = await file.read()
        
        # Process the file directly instead of in background
        try:
            if file_ext == '.xlsx':
                # Process the file synchronously
                content = process_excel(io.BytesIO(file_data), file_name, smartnote_id)
                cleaned_data = convert_nan_to_string(content)
                if not index_exists():
                    print("Creating index...")
                    creat_index()
                
                run_index(cleaned_data)
                
                # Return successful response
                return RequirementResponse(
                    status="completed",
                    id=job_id,
                    message=f"The document '{file_name}' has been processed and indexed successfully"
                )
            
            if file_ext == '.pptx':

                slides = process_pptx(file_data)

                if not index_exists_pptx():
                    print("Creating PPTX index...")
                    creat_index_pptx()

                run_index_pptx(slides=slides, smartnote_id=smartnote_id, file_name=file_name)
                return RequirementResponse(
                    status=f"Extracted slides {len(slides)}",
                    id=job_id,
                    message=f"The document '{file_name}' has been processed and indexed successfully"
                )

            
        except Exception as process_error:
            # Handle errors during file processing
            print(f"Error processing file: {process_error}")
            return RequirementResponse(
                status="error",
                id=job_id,
                message=f"Error processing file: {str(process_error)}"
            )
            
    except Exception as e:
        # Handle any other unexpected errors
        print(f"Unexpected error: {e}")
        return RequirementResponse(
            status="error",
            id=job_id,
            message=f"An unexpected error occurred: {str(e)}"
        )







'''
# Background processing function
async def process_file_in_background(job_id: str, file_name: str, file_data: bytes, smartnote_id: str):
    """Process file in background and update status."""
    try:
        # Update status to processing
        status_data = {
            "id": job_id,
            "status": "processing",
            "file_name": file_name,
            "message": f"Processing file {file_name}",
            "created_at": datetime.now().isoformat(),
            "completed_at": None
        }
        save_status(job_id, status_data)

        # Process the file
        content = process_excel(io.BytesIO(file_data), file_name, smartnote_id)
        cleaned_data = convert_nan_to_string(content)
        run_index(cleaned_data)
        
        # Update status to completed
        status_data.update({
            "status": "completed",
            "message": f"The document '{file_name}' has been processed and indexed successfully",
            "completed_at": datetime.now().isoformat()
        })
        save_status(job_id, status_data)
        
    except Exception as e:
        # Update status to failed
        error_message = str(e)
        status_data = {
            "id": job_id,
            "status": "failed",
            "file_name": file_name,
            "message": f"Error processing file: {error_message}",
            "created_at": status_data.get("created_at"),
            "completed_at": datetime.now().isoformat()
        }
        save_status(job_id, status_data)
        print(f"Background task error: {e}")


@hipos_router.post("/file-process", response_model=RequirementResponse)
async def jira_endpoint(
    background_tasks: BackgroundTasks,
    query: str = Form(...), 
    files: List[UploadFile] = File([]), 
    authorization: str = Header(None)
):
    query_data = json.loads(query)
    smartnote_id = query_data.get('smartnote_id', '')
    
    # No files to process
    if not files:
        return RequirementResponse(
            status="error",
            id="none",
            message="No files provided for processing"
        )
    
    # Process only the first file for now (can be modified to handle multiple files)
    file = files[0]
    file_name = file.filename
    file_name_, file_ext = os.path.splitext(file_name.lower())
    
    # Check if it's an Excel file
    if file_ext != '.xlsx':
        return RequirementResponse(
            status="error",
            id="none",
            message=f"Unsupported file format: {file_ext}. Only .xlsx files are supported."
        )
    
    # Generate a unique job ID
    job_id = str(uuid.uuid4())
    
    # Read file data
    file_data = await file.read()
    
    # Create initial status
    initial_status = {
        "id": job_id,
        "status": "pending",
        "file_name": file_name,
        "message": f"File {file_name} queued for processing",
        "created_at": datetime.now().isoformat(),
        "completed_at": None
    }
    save_status(job_id, initial_status)
    
    # Add the task to background tasks
    background_tasks.add_task(
        process_file_in_background,
        job_id,
        file_name,
        file_data,
        smartnote_id
    )
    
    # Return immediately with job ID
    return RequirementResponse(
        status="pending",
        id=job_id,
        message=f"File processing started. You can check status using the job ID."
    )


@hipos_router.get("/file-status/{job_id}", response_model=StatusResponse)
async def check_status(job_id: str):
    """Check the status of a file processing job."""
    status_data = get_status(job_id)
    
    if not status_data or "status" not in status_data:
        raise HTTPException(status_code=404, detail=f"Job with ID {job_id} not found")
    
    return StatusResponse(
        id=job_id,
        status=status_data.get("status", "unknown"),
        message=status_data.get("message"),
        file_name=status_data.get("file_name"),
        created_at=status_data.get("created_at"),
        completed_at=status_data.get("completed_at")
    )

'''

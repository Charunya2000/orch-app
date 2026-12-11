"""
Performance Testing Analysis API Router
Simple placeholder for PTS (Performance Testing System) workflows and analysis
"""
from fastapi import APIRouter, HTTPException, BackgroundTasks, Body, Depends, Query
from pydantic import BaseModel
from typing import List, Dict, Any, Optional
import logging
import uuid
from datetime import datetime
from app.pts.pts_progress_manager import get_progress
from app.pts.pts_data_manager import list_session_files, delete_session_files


import logging
import os
import re

logger = logging.getLogger(__name__)




# Initialize router
pts_router = APIRouter()



# Basic models for PTS
class PTSAnalysisRequest(BaseModel):
    test_name: str
    data_sources: List[str] = []  # LoadRunner, Dynatrace, Azure Insights, etc.
    test_type: str = "load_test"
    description: Optional[str] = None

class PTSAnalysisResponse(BaseModel):
    success: bool
    message: str
    session_id: str
    test_name: str
    status: str
    error: Optional[str] = None

class PTSSessionInfo(BaseModel):
    session_id: str
    test_name: str
    status: str
    created_at: datetime
    updated_at: Optional[datetime] = None
    createdByNUID: Optional[str] = None

# Workflow State Model (mirrors LangGraph PTSState for API responses)
class PTSWorkflowStateResponse(BaseModel):
    """API response model for workflow state"""
    session_id: str
    status: str
    found_files: List[str] = []
    missing_files: List[str] = []
    analysis_result: Dict[str, Any] = {}
    summary: Optional[str] = None
    recommendation: Optional[List[str]] = None
    report: Optional[str] = None
    chat_history: List[Dict[str, str]] = []
    chat_response: Optional[str] = None


class SessionDeleteRequest(BaseModel):
    # which sources to delete; if omitted or empty, delete all
    sources: Optional[List[str]] = None  # e.g. ["loadrunner", "dynatrace", "azure"]

    # whether to delete SLA blobs for this session
    delete_sla: bool = True

    # optionally: just delete analysis artifacts, etc.
    delete_analysis: bool = True


@pts_router.post("/analyze")
async def start_analysis(request: PTSAnalysisRequest) -> PTSAnalysisResponse:
    """
    Start performance testing analysis
    """
    try:
        session_id = str(uuid.uuid4())
        
        logger.info(f"Starting PTS analysis for test: {request.test_name}")
        
        # Placeholder logic - will be implemented later
        return PTSAnalysisResponse(
            success=True,
            message=f"Analysis started for test: {request.test_name}",
            session_id=session_id,
            test_name=request.test_name,
            status="initialized"
        )
        
    except Exception as e:
        logger.error(f"Error starting PTS analysis: {e}")
        return PTSAnalysisResponse(
            success=False,
            message="Failed to start analysis",
            session_id="",
            test_name=request.test_name,
            status="error",
            error=str(e)
        )

@pts_router.get("/sessions")
async def get_active_sessions() -> List[PTSSessionInfo]:
    """
    Get list of active PTS analysis sessions
    """
    try:
        from app.pts.pts_memory import get_mongo_db, _SESSION_STORE
        
        sessions = []
        db = get_mongo_db()
        
        logger.info(f"MongoDB connection status: {'Connected' if db is not None else 'Not connected'}")
        
        if db is not None:
            try:
                collection = db["pts_sessions"]
                # Get count first to debug
                total_count = collection.count_documents({})
                logger.info(f"Total sessions in MongoDB: {total_count}")
                
                # Get sessions without sorting by excluded field - fetch latest 100
                session_docs = collection.find({}, {"_id": 1, "state": 1, "updated_at": 1}).limit(100)
                
                for doc in session_docs:
                    try:
                        session_id = doc.get("_id")
                        state = doc.get("state", {})
                        
                        logger.debug(f"Processing session {session_id}, state keys: {list(state.keys()) if state else 'None'}")
                        
                        if session_id and state:
                            # Extract session info from state
                            session_info = PTSSessionInfo(
                                session_id=session_id,
                                test_name=state.get("test_name", session_id),  # Use session_id as fallback
                                status=state.get("status", "unknown"),
                                created_at=datetime.fromisoformat(state.get("createdAt")) if state.get("createdAt") else datetime.utcnow(),
                                updated_at=datetime.fromisoformat(doc.get("updated_at")) if doc.get("updated_at") else None,
                                createdByNUID=state.get("createdByNUID")
                            )
                            sessions.append(session_info)
                            
                    except Exception as e:
                        logger.warning(f"Error processing session {doc.get('_id', 'unknown')}: {e}")
                        continue
                        
            except Exception as mongo_error:
                logger.error(f"MongoDB query error: {mongo_error}")
        
        # Also check in-memory sessions as fallback
        logger.info(f"In-memory sessions count: {len(_SESSION_STORE)}")
        for session_id, session_data in _SESSION_STORE.items():
            # Skip if already added from MongoDB
            if any(s.session_id == session_id for s in sessions):
                continue
                
            try:
                state = session_data.get("state", {})
                if state:
                    session_info = PTSSessionInfo(
                        session_id=session_id,
                        test_name=state.get("test_name", session_id),
                        status=state.get("status", "unknown"),
                        created_at=datetime.fromisoformat(state.get("createdAt")) if state.get("createdAt") else datetime.utcnow(),
                        updated_at=datetime.fromisoformat(session_data.get("updated_at")) if session_data.get("updated_at") else None,
                        createdByNUID=state.get("createdByNUID")
                    )
                    sessions.append(session_info)
            except Exception as e:
                logger.warning(f"Error processing in-memory session {session_id}: {e}")
        
        logger.info(f"Retrieved {len(sessions)} total sessions")
        return sessions
        
    except Exception as e:
        logger.error(f"Error getting PTS sessions: {e}")
        return []

@pts_router.get("/session/{session_id}")
async def get_session_status(session_id: str, createdByNUID: Optional[str] = None) -> Dict[str, Any]:
    """
    Get status and results of a specific PTS analysis session including summary and report.
    First checks memory, then checks MongoDB, then creates new session if NUID provided.
    Returns 200 with empty data if session doesn't exist yet (not an error - analysis may not have run).
    """
    try:
        from app.pts.pts_memory import get_session_state, store_session_state, get_mongo_db
        
        # First try memory cache
        session_state = get_session_state(session_id)
        
        # If not in memory, try MongoDB
        if not session_state:
            logger.info(f"Session {session_id} not found in memory, checking MongoDB...")
            try:
                db = get_mongo_db()
                if db is not None:
                    collection = db["pts_sessions"]
                    doc = collection.find_one({"_id": session_id})
                    if doc:
                        session_state = doc.get("state", {})
                        if session_state:
                            logger.info(f"Found session {session_id} in MongoDB")
                            # Store in memory cache for future access (preserve existing data)
                            store_session_state(session_id, session_state)
                        else:
                            logger.warning(f"Session {session_id} found in MongoDB but has no state data")
            except Exception as mongo_error:
                logger.warning(f"Error checking MongoDB for session {session_id}: {mongo_error}")
        
        # If still not found and NUID provided, create new session
        if not session_state:
            if createdByNUID:
                # Create new session with NUID
                session_state = {
                    "session_id": session_id,
                    "status": "initialized",
                    "sla_confirmed": False,
                    "createdByNUID": createdByNUID,
                    "createdAt": datetime.utcnow().isoformat(),
                    "found_files": [],
                    "missing_files": [],
                    "analysis_result": {},
                    "recommendation": []
                }
                
                # Store the new session in MongoDB and memory
                logger.info(f"Creating new session {session_id} with NUID {createdByNUID}")
                store_session_state(session_id, session_state)
                
                # Verify storage by attempting to retrieve
                verified_state = get_session_state(session_id)
                if verified_state:
                    logger.info(f"✓ New session {session_id} successfully stored and verified")
                else:
                    logger.error(f"✗ Failed to verify storage of new session {session_id}")
                    
            else:
                # Return empty response (existing behavior)
                logger.info(f"Session {session_id} not found in memory - may not have been analyzed yet")
                return {
                    "session_id": session_id,
                    "status": "not_started",
                    "summary": None,
                    "report": None,
                    "recommendation": [],
                    "analysis_result": {},
                    "sla_confirmed": False,
                    "found_files": [],
                    "missing_files": []
                }
        
        # Return session data including summary, report, and recommendations
        response_data = {
            "session_id": session_id,
            "status": session_state.get("status", "unknown"),
            "summary": session_state.get("summary"),
            "condensed_summary": session_state.get("condensed_summary"),  # Add condensed summary
            "report": session_state.get("report"),
            "recommendation": session_state.get("recommendation", []),
            "structured_recommendations": session_state.get("structured_recommendations", []),  # Add structured recommendations
            "analysis_result": session_state.get("analysis_result", {}),
            "sla_confirmed": session_state.get("sla_confirmed", False),
            "found_files": session_state.get("found_files", []),
            "missing_files": session_state.get("missing_files", []),
            "report_url": session_state.get("report_url"),  # PDF report URL in blob
            "error_message": session_state.get("error_message"),
            "createdByNUID": session_state.get("createdByNUID"),
            "createdAt": session_state.get("createdAt"),
        }
        
        logger.info(f"Returning session data for {session_id}: has_summary={bool(response_data['summary'])}, has_report={bool(response_data['report'])}, has_report_url={bool(response_data['report_url'])}")
        
        return response_data
        
    except Exception as e:
        logger.error(f"Error getting PTS session {session_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    

@pts_router.delete("/session/{session_id}")
async def delete_session(
    session_id: str,
    payload: SessionDeleteRequest = Body(...),
) -> Dict[str, Any]:
    """
    Delete parts of a PTS analysis session:
    - sources: loadrunner / dynatrace / azure / ALL (default: all)
    - delete_sla: whether to delete SLA blobs
    - delete_analysis: whether to delete analysis artifacts
    
    When deleting ALL (all sources + SLA + analysis), also removes session from MongoDB.
    """
    try:
        from app.pts.pts_memory import get_mongo_db, _SESSION_STORE
        
        # Default sources if client sends null
        requested_sources = payload.sources or ["loadrunner", "dynatrace", "azure"]
        normalized_sources = [s.lower() for s in requested_sources if isinstance(s, str)]

        # Treat ALL as complete session cleanup request
        requested_all = "all" in normalized_sources
        source_types = ["loadrunner", "dynatrace", "azure"] if requested_all else normalized_sources
        source_types = list(dict.fromkeys(source_types))

        effective_delete_sla = payload.delete_sla or requested_all
        effective_delete_analysis = payload.delete_analysis or requested_all

        # Delete data files
        deleted_main = delete_session_files(
            run_id=session_id,
            source_types=source_types,
        )

        total_deleted = deleted_main["total_deleted"]
        deleted_blob_names = deleted_main["deleted_blobs"]

        # Optionally delete SLA
        if effective_delete_sla:
            deleted_sla = delete_session_files(
                run_id=session_id,
                source_types=["sla"],
            )
            total_deleted += deleted_sla["total_deleted"]
            deleted_blob_names.extend(deleted_sla["deleted_blobs"])

        # Optionally delete analysis
        if effective_delete_analysis:
            deleted_analysis = delete_session_files(
                run_id=session_id,
                source_types=["analysis"],
            )
            total_deleted += deleted_analysis["total_deleted"]
            deleted_blob_names.extend(deleted_analysis["deleted_blobs"])

        # If deleting everything (all sources + SLA + analysis), also delete from MongoDB
        is_deleting_all = (
            set(source_types) == {"loadrunner", "dynatrace", "azure"} and
            effective_delete_sla and
            effective_delete_analysis
        )

        deleted_checkpoints_count = 0
        
        if is_deleting_all:
            logger.info(f"Deleting session {session_id} from MongoDB (complete session removal)")
            
            # Delete from in-memory cache
            if session_id in _SESSION_STORE:
                del _SESSION_STORE[session_id]
                logger.info(f"✓ Deleted session {session_id} from in-memory cache")
            
            # Delete from MongoDB
            try:
                db = get_mongo_db()
                if db is not None:
                    session_collection = db["pts_sessions"]
                    checkpoint_collection = db["pts_checkpoints"]

                    session_result = session_collection.delete_one({"_id": session_id})
                    checkpoint_result = checkpoint_collection.delete_many({"thread_id": session_id})
                    deleted_checkpoints_count = checkpoint_result.deleted_count
                    
                    if session_result.deleted_count > 0:
                        logger.info(f"✓ Deleted session {session_id} from MongoDB collection pts_sessions")
                    else:
                        logger.warning(f"Session {session_id} not found in MongoDB (may have already been deleted)")

                    logger.info(
                        f"✓ Deleted {deleted_checkpoints_count} checkpoint document(s) for session {session_id} "
                        f"from MongoDB collection pts_checkpoints"
                    )
                else:
                    logger.warning("MongoDB connection not available - session not deleted from database")
                    
            except Exception as mongo_error:
                logger.error(f"Error deleting session {session_id} from MongoDB: {mongo_error}")
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to delete session from database: {mongo_error}",
                )

        return {
            "success": True,
            "message": f"Session {session_id} cleared, {total_deleted} file(s) removed" + (" and removed from database" if is_deleting_all else ""),
            "session_id": session_id,
            "total_deleted": total_deleted,
            "deleted_blobs": deleted_blob_names,
            "deleted_from_database": is_deleting_all,
            "deleted_checkpoints": deleted_checkpoints_count,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting PTS session {session_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete session {session_id}: {e}",
        )
    

@pts_router.get("/health")
async def health_check():
    """
    PTS module health check
    """
    return {
        "status": "healthy",
        "module": "Performance Testing Analysis",
        "version": "1.0.0-placeholder"
    }



from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, generate_blob_sas, BlobSasPermissions
from fastapi import APIRouter, Form, HTTPException
from typing import Literal, List, Optional
from pydantic import BaseModel
from datetime import datetime, timedelta
from urllib.parse import quote

from app.config import Config
global_config = Config()

LOADRUNNER_FILES = [
    "AverageTransactionResponseTime.csv",
    "ConnectionsPerSecond.csv",
    "ControllerandLoadGeneratorsResources.csv",
    "HTTPResponsesperSecond.csv",
    "RunningVusers.csv",
    "TotalTransactionsperSecond.csv",
    "FullDurationSummary.xlsx",
    "SteadyStateSummary.xlsx",
    "ErrorsPerSecond.csv",
]
DYNATRACE_FILES = [
    "combined_spans.csv",
    "trace_calls.csv",
    "trace_exceptions.csv",
    "trace_http_errors.csv",
    "trace_summary.csv",
    "RunInfo.txt",
    "ResourceUtilization.json",
    "service_problems.json",
    "HostName_to_ServerName_Mapping.txt",
    "Host_CPUUsed_In_Percentage.txt",
    "Host_MemoryTotal_In_Bytes.txt",
    "Host_MemoryUsed_In_Bytes.txt",
    "Services_Response_Times_In_Microseconds.txt",
    "Service_Errors.txt",
    "Service_ID_to_Service_Name_Mapping.txt",
]


@pts_router.delete("/session/{session_id}/files/{source_type}")
def delete_session_file(
    session_id: str,
    source_type: str,
    filename: str = Query(..., min_length=1),
) -> Dict[str, Any]:
    """Delete one uploaded data file without deleting the session or analysis."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
        raise HTTPException(status_code=400, detail="Invalid session_id")
    if not re.fullmatch(r"[a-z0-9_-]+", source_type) or source_type in {"sla", "analysis"}:
        raise HTTPException(status_code=400, detail="Invalid data source")
    if filename in {".", ".."} or any(
        char in filename for char in ("/", "\\")
    ) or any(ord(char) < 32 or ord(char) == 127 for char in filename):
        raise HTTPException(status_code=400, detail="Invalid filename")

    blob_name = f"pts/{session_id}/{source_type}/{filename}"
    try:
        service = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        blob = service.get_container_client("hptsapis").get_blob_client(blob_name)
        blob.delete_blob()
    except ResourceNotFoundError:
        raise HTTPException(status_code=404, detail="File not found")
    except Exception:
        logger.exception("Failed to delete PTS file for session %s", session_id)
        raise HTTPException(status_code=500, detail="Failed to delete file")

    return {
        "success": True,
        "session_id": session_id,
        "source_type": source_type,
        "filename": filename,
    }


class UploadUrlsRequest(BaseModel):
    run_id: str
    source_type: Literal["loadrunner","dynatrace","azure","sla"]
    azure_filenames: Optional[List[str]] = None
    sla_filename: Optional[str] = None  # For SLA file with extension


@pts_router.post('/get-upload-urls', summary="Generate SAS upload URLs")
async def get_upload_urls(req: UploadUrlsRequest):
    SLA_FILE_DEFAULT = "SLA_Limits.xlsx"  # Default for backward compatibility

    # Get connection details from config/environment
    connection_string = global_config.AZURE_BLOB_STRING
    parts = dict(s.split('=', 1) for s in connection_string.split(';') if '=' in s)
    account_name = parts.get("AccountName")
    account_key = parts.get("AccountKey")
    container_name = "hptsapis"  # Adjust as needed

    # Validate and construct filenames list by source_type
    if req.source_type == "loadrunner":
        filenames = LOADRUNNER_FILES
    elif req.source_type == "dynatrace":
        filenames = DYNATRACE_FILES
    elif req.source_type == "sla":
        # Use provided filename or default
        sla_filename = req.sla_filename if req.sla_filename else SLA_FILE_DEFAULT
        filenames = [sla_filename]
    elif req.source_type == "azure":
        if not req.azure_filenames:
            raise HTTPException(status_code=400, detail="azure_filenames required for azure")
        # Accept CSV and Excel files
        for f in req.azure_filenames:
            if not (f.endswith(".csv") or f.endswith(".xlsx") or f.endswith(".xls")):
                raise HTTPException(status_code=400, detail=f"Azure files must be CSV or Excel: {f}")
        filenames = req.azure_filenames
    else:
        raise HTTPException(status_code=400, detail="Invalid source_type")

    # Generate SAS URLs for each file
    expiry = datetime.utcnow() + timedelta(hours=1)
    sas_urls = []
    for filename in filenames:
        safe_filename = quote(filename)
        blob_name = f"pts/{req.run_id}/{req.source_type}/{safe_filename}"
        sas_token = generate_blob_sas(
            account_name=account_name,
            container_name=container_name,
            blob_name=blob_name,
            account_key=account_key,
            permission=BlobSasPermissions(write=True),
            expiry=expiry
        )
        sas_url = f"https://{account_name}.blob.core.windows.net/{container_name}/{blob_name}?{sas_token}"
        sas_urls.append({
            "filename": filename,
            "sas_url": sas_url,
            "expires_at": expiry.isoformat() + "Z"
        })
    return {
        "run_id": req.run_id,
        "source_type": req.source_type,
        "sas_urls": sas_urls
    }

# Request models for SLA adjustment
class SLAAdjustmentRequest(BaseModel):
    """Request model for natural language SLA adjustments"""
    adjustment_text: str

from app.pts.pts_workflow import run_pts_workflow
from app.pts.pts_chat import chat_with_analysis_context
from app.pts.pts_memory import get_session_state, store_session_state
from app.pts.pts_data_manager import list_session_files
from app.pts.pts_chat import handle_sla_adjustment_chat

@pts_router.post("/adjust-sla/{session_id}")
async def adjust_sla_natural_language(session_id: str, req: SLAAdjustmentRequest):
    """
    Adjust SLA values using natural language input via LLM.
    Uses intelligent LLM-based parsing for flexible natural language requests.
    
    Example adjustment_text:
    - "Set Expected TPS for VVE_01 to 10"
    - "Change Response Time SLA for VVE_03_Config_API to 3 seconds"
    - "Update all Clinical transactions to 5 TPS"
    """
    try:
        # Get current session state
        session_state = get_session_state(session_id)
        if not session_state:
            raise HTTPException(status_code=404, detail="Session not found")
        
        # Get current SLA data
        current_sla_data = session_state.get("sla_data", {})
        if not current_sla_data:
            raise HTTPException(status_code=400, detail="No SLA data found for this session. Please upload SLA file first.")
        
        logger.info(f"Processing SLA adjustment for session {session_id}: {req.adjustment_text}")
        
        # Process adjustments using LLM-based chat function
        llm_message, updated_sla_data = handle_sla_adjustment_chat(req.adjustment_text, current_sla_data)
        
        # Check if any changes were made
        changes_made = (
            updated_sla_data.get("response_time_sla") != current_sla_data.get("response_time_sla") or
            updated_sla_data.get("success_rate_sla") != current_sla_data.get("success_rate_sla") or
            updated_sla_data.get("tps") != current_sla_data.get("tps") or
            updated_sla_data.get("url") != current_sla_data.get("url")
        )
        
        if not changes_made:
            return {
                "success": False,
                "message": llm_message,  # Use LLM's message instead of generic one
                "sla_data": current_sla_data,
                "sla_updated": False
            }
        
        # Update session state with new SLA data
        session_state["sla_data"] = updated_sla_data
        session_state["sla_confirmed"] = True
        
        # Clear analysis results to force re-analysis
        if "analysis_result" in session_state:
            logger.info(f"Clearing old analysis results for session {session_id} due to SLA adjustment")
            session_state["analysis_result"] = {}
            session_state["summary"] = None
            session_state["recommendation"] = None
            session_state["report"] = None
        
        # Store back to memory
        store_session_state(session_id, session_state)
        
        logger.info(f"SLA data adjusted successfully for session {session_id}")
        
        return {
            "success": True,
            "message": llm_message,  # Use LLM's confirmation message
            "sla_data": updated_sla_data,
            "sla_updated": True,
            "analysis_cleared": True
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error adjusting SLA data: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@pts_router.get("/check-session-files/{session_id}")
async def check_session_files(session_id: str, source_type: str = "loadrunner"):
    """
    Check which files already exist in blob storage for a session.
    Returns stored files and expected upload slots separately.
    """
    connection_string = global_config.AZURE_BLOB_STRING
    container_name = "hptsapis"
    
    # Determine expected files based on source type
    if source_type == "loadrunner":
        expected_files = LOADRUNNER_FILES
    elif source_type == "dynatrace":
        expected_files = DYNATRACE_FILES
    else:
        expected_files = []
    
    # Check for data files
    file_status = list_session_files(
        connection_string=connection_string,
        container_name=container_name,
        run_id=session_id,
        source_type=source_type,
        expected_files=expected_files
    )
    file_status["expected"] = expected_files
    
    # Check for SLA file
    sla_status = list_session_files(
        connection_string=connection_string,
        container_name=container_name,
        run_id=session_id,
        source_type="sla",
        expected_files=["SLA_Limits.xlsx", "SLA_Limits.csv"]  # Check for both extensions
    )
    
    sla_exists = len(sla_status["found"]) > 0
    files_count = len(file_status["found"])
    
    # Get session state to retrieve createdByNUID and createdAt
    session_state = get_session_state(session_id)
    created_by = session_state.get("createdByNUID") if session_state else None
    created_at = session_state.get("createdAt") if session_state else None
    
    return {
        "session_id": session_id,
        "source_type": source_type,
        "data_files": file_status,
        "sla_file": {
            "found": sla_status["found"],
            "exists": sla_exists
        },
        "ready_for_analysis": files_count >= 1 and sla_exists,
        "createdByNUID": created_by,
        "createdAt": created_at
    }

@pts_router.post("/run-session-workflow")
async def run_session_workflow(
    session_id: str, 
    user_message: str = None,
    background_tasks: BackgroundTasks = None
):
    

    """
    Start PTS workflow analysis asynchronously.
    Returns immediately with session_id and progress URL.
    Client should poll /progress/{session_id} for status updates.
    """
    # Check if session exists and has required data
    session_state = get_session_state(session_id)
    if not session_state:
        raise HTTPException(status_code=404, detail="Session not found")
    
    # Validate SLA confirmation if SLA data exists
    sla_data = session_state.get("sla_data")
    if sla_data and not session_state.get("sla_confirmed", False):
        return {
            "status": "sla_confirmation_required",
            "message": "SLA values must be confirmed before running analysis",
            "requires_confirmation": True,
            "session_id": session_id
        }
    
    # Run workflow in background
    if background_tasks:
        # Generate unique identifier for progress tracking
        import uuid
        from datetime import datetime
        timestamp = datetime.utcnow().strftime('%Y%m%d%H%M%S')
        progress_id = f"{timestamp}-{str(uuid.uuid4())}"
        logger.info(f"API: Starting workflow for session_id={session_id}, progress_id={progress_id}")


        # Pass progress_id to workflow
        background_tasks.add_task(run_pts_workflow, session_id, user_message, None, 1.0, progress_id)

        return {
            "status": "accepted",
            "session_id": session_id,
            "progress_url": f"/api/pts/progress/{session_id}?progress_id={progress_id}",
            "message": "Analysis started. Poll progress_url for status updates.",
            "progress_id": progress_id
        }
    else:
        # Fallback to synchronous execution if BackgroundTasks not available
        logger.info(f"Starting synchronous workflow execution for session {session_id}")
        try:
            result_ctx = await run_pts_workflow(session_id, user_message=user_message)
            logger.info(f"Workflow completed, result keys: {list(result_ctx.keys()) if result_ctx else 'None'}")
            logger.info(f"About to return result to client")
            return result_ctx
        except Exception as e:
            logger.error(f"Error in workflow execution: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail=str(e))
        

@pts_router.get("/progress/{session_id}")
async def get_progress_status(session_id: str, progress_id: str = None):
    """
    Get progress status for a PTS workflow.
    - While running: minimal real-time progress.
    - When finished: full workflow result + progress metadata.
    """
    try:
        # 1) Load progress document
        progress = get_progress(session_id=session_id, progress_id=progress_id)
        if not progress:
            raise HTTPException(
                status_code=404,
                detail=f"No progress found for session {session_id}",
            )

        status = progress.get("status")

        # 2) If still running, return your existing minimal payload
        if status == "in_progress":
            latest_stage = progress.get("current_stage_name")
            stage_index = progress.get("current_stage_index")
            percent = progress.get("progress_percent")
            updated_at = progress.get("updated_at")
            analysis_result = progress.get("request_metadata", {}).get("analysis_result", {})
            analysis_sources = list(analysis_result.keys()) if analysis_result else []
            analysis_status = {src: "completed" for src in analysis_sources}
            result_blob_url = progress.get("result_blob_url")
            report_blob_url = progress.get("report_blob_url")

            return {
                "session_id": session_id,
                "progress_id": progress.get("progress_id"),
                "current_stage": latest_stage,
                "current_stage_index": stage_index,
                "status": status,
                "analysis_sources": analysis_sources,
                "analysis_status": analysis_status,
                "percent_complete": percent,
                "updated_at": updated_at,
                "result_blob_url": result_blob_url,
                "report_blob_url": report_blob_url,
            }
        if status == "failed":
            # Pull error_message from progress doc; fall back to session state
            from app.pts.pts_memory import get_session_state as _get_ss
            _failed_state = _get_ss(session_id) or {}
            _raw_msg = (
                progress.get("error_message")
                or _failed_state.get("error_message")
                or "Analysis failed"
            )
            error_msg = f"Analysis Failed: {_raw_msg}"
            return {
                "session_id": session_id,
                "status": "failed",
                "error_message": error_msg,
                "progress_id": progress.get("progress_id"),
                "progress": {
                    "current_stage": progress.get("current_stage_name"),
                    "current_stage_index": progress.get("current_stage_index"),
                    "total_stages": progress.get("total_stages"),
                    "percent_complete": progress.get("progress_percent", 0),
                    "elapsed_seconds": progress.get("elapsed_seconds"),
                    "updated_at": progress.get("updated_at"),
                    "stage_history": progress.get("stage_history", []),
                    "error_message": error_msg,
                },
            } 

        # 3) Finished (completed/failed/cancelled): fetch final workflow state
        state = get_session_state(session_id) or {}

        # 4) Build full result payload
        
        result = {
            "session_id": session_id,
            "status": "completed",
            "found_files": state.get("found_files", []),
            "missing_files": state.get("missing_files", []),
            "analysis_result": state.get("analysis_result", {}),
            "summary": state.get("summary"),
            "condensed_summary": state.get("condensed_summary"),
            "recommendation": state.get("recommendation"),
            "report": state.get("report"),
            "report_url": state.get("report_url") or progress.get("report_blob_url"),
            "chat_response": state.get("chat_response"),
            "chat_history": state.get("chat_history", []),
            # Include progress meta so UI can show final bar/history if needed
            "progress": {
                "progress_id": progress.get("progress_id"),
                "current_stage": progress.get("current_stage_name"),
                "current_stage_index": progress.get("current_stage_index"),
                "total_stages": progress.get("total_stages"),
                "percent_complete": progress.get("progress_percent", 100),
                "elapsed_seconds": progress.get("elapsed_seconds"),
                "estimated_remaining_seconds": progress.get("estimated_remaining_seconds", 0),
                "updated_at": progress.get("updated_at"),
                "stage_history": progress.get("stage_history", []),
                "error_message": progress.get("error_message"),
            },
        }

        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching progress for session {session_id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Failed to fetch progress: {str(e)}",
        )

@pts_router.post("/load-sla/{session_id}")
async def load_sla_for_session(session_id: str, createdByNUID: Optional[str] = None):
    """
    Load SLA data from uploaded file and store in session state for review.
    """
    try:
        from app.pts.pts_analyze_lr import load_sla_from_blob
        from app.config import Config
        
        config = Config()
        connection_string = config.AZURE_BLOB_STRING
        container_name = "hptsapis"
        
        # Check for SLA file (xlsx or csv)
        from azure.storage.blob import BlobServiceClient
        blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        
        sla_blob = None
        for ext in ['.xlsx', '.csv']:
            sla_file = f"pts/{session_id}/sla/SLA_Limits{ext}"
            blob_client = blob_service_client.get_blob_client(container=container_name, blob=sla_file)
            
            if blob_client.exists():
                sla_blob = sla_file
                break
        
        if not sla_blob:
            raise HTTPException(status_code=404, detail="SLA file not found")
        
        # Load SLA data
        logger.info(f"Attempting to load SLA data from blob: {sla_blob}")
        sla_data = await load_sla_from_blob(connection_string, container_name, sla_blob)
        logger.info(f"SLA data loaded. Type: {type(sla_data)}, Keys: {list(sla_data.keys()) if isinstance(sla_data, dict) else 'Not a dict'}")
        
        # Calculate total SLA entries loaded
        sla_entry_count = 0
        if isinstance(sla_data, dict):
            response_time_count = len(sla_data.get("response_time_sla", {}))
            success_rate_count = len(sla_data.get("success_rate_sla", {}))
            tps_count = len(sla_data.get("tps", {}))
            url_count = len(sla_data.get("url", {}))
            sla_entry_count = max(response_time_count, success_rate_count, tps_count, url_count)  # Count unique transactions
            logger.info(
                f"SLA entry counts - Response Time: {response_time_count}, "
                f"Success Rate: {success_rate_count}, TPS: {tps_count}, URLs: {url_count}"
            )
        else:
            logger.warning(f"SLA data is not a dictionary: {sla_data}")
        
        # Store in session state
        session_state = get_session_state(session_id)
        
        # If session doesn't exist, create it with createdByNUID and createdAt
        if not session_state:
            logger.info(f"Creating new session {session_id} via SLA load with NUID {createdByNUID}")
            session_state = {
                "session_id": session_id,
                "status": "sla_loaded",
                "sla_confirmed": False,
                "createdByNUID": createdByNUID,
                "createdAt": datetime.utcnow().isoformat()
            }
        else:
            # Session exists - preserve existing createdByNUID and createdAt
            # Only set createdAt if it doesn't exist (preserve original creation time)
            if not session_state.get("createdAt"):
                session_state["createdAt"] = datetime.utcnow().isoformat()
        
        session_state["sla_data"] = sla_data
        session_state["sla_blob"] = sla_blob
        session_state["sla_confirmed"] = False
        
        logger.info(f"Storing session {session_id} with SLA data to MongoDB")
        store_session_state(session_id, session_state)
        
        # Verify storage
        verified_state = get_session_state(session_id)
        if verified_state:
            logger.info(f"✓ Session {session_id} with SLA data successfully stored and verified")
        else:
            logger.error(f"✗ Failed to verify storage of session {session_id} with SLA data")
        
        return {
            "success": True,
            "message": f"Loaded {sla_entry_count} SLA entries - CONFIRMATION REQUIRED",
            "session_id": session_id,
            "sla_data": sla_data,
            "sla_blob": sla_blob,
            "requires_confirmation": True,
            "sla_confirmed": False
        }
        
    except Exception as e:
        logger.error(f"Error loading SLA data: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class ChatRequest(BaseModel):
    question: str
    source_type: Optional[str] = None


class SLAUpdateRequest(BaseModel):
    """
    Request model for updating SLA data.
    
    sla_data structure:
    {
        "response_time_sla": {"TransactionName": float, ...},  # Response time SLAs in seconds
        "success_rate_sla": {"TransactionName": float, ...},  # Success-rate SLAs as percentages (0-100)
        "tps": {"TransactionName": float, ...},  # Transactions per second
        "url": {"TransactionName": str, ...}  # URLs for each transaction
    }
    
    Legacy flat format (TransactionName -> SLA) is also supported for backward compatibility.
    """
    sla_data: Dict[str, Any]
    confirmed: bool = True


@pts_router.get("/get-sla-data/{session_id}")
async def get_sla_data(session_id: str):
    """
    Get the current SLA data for a session after upload.
    """
    try:
        session_state = get_session_state(session_id)
        if not session_state:
            raise HTTPException(status_code=404, detail="Session not found")
        
        sla_data = session_state.get("sla_data", {})
        sla_blob = session_state.get("sla_blob")
        
        return {
            "success": True,
            "session_id": session_id,
            "sla_data": sla_data,
            "sla_blob": sla_blob,
            "sla_confirmed": session_state.get("sla_confirmed", False)
        }
    except Exception as e:
        logger.error(f"Error getting SLA data: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@pts_router.post("/update-sla-data/{session_id}")
async def update_sla_data(session_id: str, req: SLAUpdateRequest):
    """
    Update SLA data for a session (manual corrections from user).
    
    Expected sla_data structure:
    {
        "response_time_sla": {"TransactionName": sla_value, ...},
        "success_rate_sla": {"TransactionName": percentage, ...},
        "tps": {"TransactionName": tps_value, ...}
    }
    """
    try:
        session_state = get_session_state(session_id)
        if not session_state:
            raise HTTPException(status_code=404, detail="Session not found")
        
        # Validate SLA data structure
        if isinstance(req.sla_data, dict):
            # Check if it has the expected nested structure
            if "response_time_sla" in req.sla_data or "success_rate_sla" in req.sla_data or "tps" in req.sla_data:
                # Correct structure
                session_state["sla_data"] = req.sla_data
            else:
                # Legacy flat structure - convert to nested
                logger.warning("Received flat SLA data structure, converting to nested format")
                session_state["sla_data"] = {
                    "response_time_sla": req.sla_data.copy(),
                    "success_rate_sla": {},
                    "tps": {},
                    "url": {}
                }
        else:
            raise HTTPException(status_code=400, detail="Invalid SLA data format")
        
        session_state["sla_confirmed"] = req.confirmed
        
        # Clear analysis results to force re-analysis with new SLA values
        if "analysis_result" in session_state:
            logger.info(f"Clearing old analysis results for session {session_id} due to SLA update")
            session_state["analysis_result"] = {}
            session_state["summary"] = None
            session_state["recommendation"] = None
            session_state["report"] = None
        
        # Store back to memory
        store_session_state(session_id, session_state)
        
        logger.info(f"Updated SLA data for session {session_id}: "
                   f"{len(session_state['sla_data'].get('response_time_sla', {}))} response time SLAs, "
                   f"{len(session_state['sla_data'].get('tps', {}))} TPS values")
        
        return {
            "success": True,
            "message": "SLA data updated successfully. Please re-run analysis to see results with new SLA values.",
            "session_id": session_id,
            "sla_data": session_state["sla_data"],
            "sla_confirmed": req.confirmed,
            "analysis_cleared": True
        }
    except Exception as e:
        logger.error(f"Error updating SLA data: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@pts_router.post("/chat")
async def chat_endpoint(session_id: str, req: ChatRequest):
    """
    Chat with the analysis context for a given session.
    Can also handle SLA adjustments when source_type is 'sla'.
    
    If source_type='sla':
    - Passes SLA data to LLM for natural language adjustments
    - Returns updated SLA data structure along with chat response
    
    Otherwise:
    - Regular chat with analysis context
    """
    try:
        # Try to get session state from memory
        session_state = get_session_state(session_id)
        
        # Check if this is an SLA adjustment request
        if req.source_type == "sla" and session_state and session_state.get("sla_data"):
            # Add SLA data to context for LLM
            sla_data = session_state.get("sla_data", {})
            
            context = {
                "sla_data": sla_data,
                "sla_adjustment_mode": True
            }
            
            # Get LLM response and updated SLA data from backend
            result = chat_with_analysis_context(req.question, context)
            
            # Result is a tuple: (answer, updated_sla_data)
            if isinstance(result, tuple):
                answer, updated_sla_data = result
                
                # Check if any changes were made
                changes_made = updated_sla_data != sla_data
                
                if changes_made:
                    # Update session state with new SLA data
                    session_state["sla_data"] = updated_sla_data
                    store_session_state(session_id, session_state)
                    
                    return {
                        "success": True,
                        "answer": answer,
                        "session_id": session_id,
                        "sla_data": updated_sla_data,
                        "sla_updated": True
                    }
                else:
                    return {
                        "success": True,
                        "answer": answer,
                        "session_id": session_id,
                        "sla_updated": False
                    }
            else:
                # Fallback if not a tuple
                return {
                    "success": True,
                    "answer": result,
                    "session_id": session_id,
                    "sla_updated": False
                }
        
        # Regular chat mode
        context = {
            "summary": session_state.get("summary") if session_state else None,
            "recommendation": session_state.get("recommendation") if session_state else None,
            "report": session_state.get("report") if session_state else None,
            "analysis_result": session_state.get("analysis_result", {}) if session_state else {}
        }
        
        # Get chat response (works with or without analysis context)
        answer = chat_with_analysis_context(req.question, context)
        
        return {
            "success": True,
            "answer": answer,
            "session_id": session_id
        }
        
    except Exception as e:
        logger.error(f"Error in chat endpoint: {e}")
        return {
            "success": False,
            "answer": f"Error processing chat: {str(e)}",
            "session_id": session_id
        }

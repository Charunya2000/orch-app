import json
import uuid
import logging
from datetime import datetime
from typing import Optional, List
from fastapi import APIRouter, HTTPException, BackgroundTasks, File, UploadFile, Form
from pydantic import BaseModel, Field

# Import our ROM modules
from .schema import (
    ROMInputData, ProcessedInput, ProcessingStatus, 
    ProcessResponse, WorkflowState
)
from app.ROM.workflow import rom_workflow
from app.ROM._utils_update import process_file_uploads_aggregated, prescreen_extracted_details, prescreen_input

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
logger = logging.getLogger(__name__)


def _is_error_state(state) -> bool:
    """Return True ONLY when the workflow is in a fatal error state.

    Checks status == ProcessingStatus.ERROR (or the plain string "error").
    Does NOT treat error_message alone as fatal — that field is also used
    for non-fatal warnings (e.g. LLM extraction fallback).  Those cases
    keep status = DETAILS_EXTRACTED and use warning_message instead.
    """
    if state is None:
        return True
    status = state.status
    if status == ProcessingStatus.ERROR:
        return True
    status_str = getattr(status, "value", str(status)).lower() if status else ""
    if status_str == "error":
        return True
    return False


def _parse_selected_string_list(raw_value: Optional[str], max_items: int = 3) -> Optional[List[str]]:
    """Parse selected values from form input (JSON array or CSV)."""
    if not raw_value:
        return None

    value = raw_value.strip()
    if not value:
        return None

    parsed_values: List[str] = []

    try:
        # Preferred format from UI: JSON array string
        maybe_json = json.loads(value)
        if isinstance(maybe_json, list):
            parsed_values = [str(item).strip() for item in maybe_json if str(item).strip()]
        elif isinstance(maybe_json, str) and maybe_json.strip():
            parsed_values = [maybe_json.strip()]
    except Exception:
        # Backward-compatible fallback: comma-separated values
        parsed_values = [item.strip() for item in value.split(",") if item.strip()]

    if not parsed_values:
        return None

    # Keep behavior predictable and aligned with UI max selection
    deduped: List[str] = []
    seen = set()
    for item in parsed_values:
        if item not in seen:
            seen.add(item)
            deduped.append(item)

    return deduped[:max_items] if deduped else None


def _parse_selected_project_ids(raw_value: Optional[str]) -> Optional[List[str]]:
    return _parse_selected_string_list(raw_value, max_items=3)


def _parse_selected_project_titles(raw_value: Optional[str]) -> Optional[List[str]]:
    return _parse_selected_string_list(raw_value, max_items=3)


# Create router
rom_router = APIRouter()


# Request model for process_input endpoint
class ProcessInputRequest(BaseModel):
    """Request model for processing input step"""
    project_title: str = Field(..., description="Project title")
    project_description: str = Field(..., description="Project description") 
    confidence_level: int = Field(default=10, ge=1, le=100, description="Confidence level % (10, 25, 50, or 75)")
    constraints: Optional[str] = Field(None, description="Project constraints")
    additional: Optional[str] = Field(None, description="Additional information")
    in_scope: Optional[str] = Field(None, description="Items in scope")
    out_scope: Optional[str] = Field(None, description="Items out of scope")
    risks: Optional[str] = Field(None, description="Project risks")
    markets: Optional[str] = Field(None, description="Target markets (comma-separated)")
    files_content: Optional[str] = Field(None, description="Content from uploaded files")
    selected_project_ids: Optional[List[str]] = Field(None, description="Optional explicit ROM project IDs (max 3)")
    selected_project_titles: Optional[List[str]] = Field(None, description="Optional explicit ROM project titles (max 3)")


class ProcessInputResponse(BaseModel):
    """Response model for process_input step"""
    success: bool
    message: str
    session_id: str
    project_id: str
    status: ProcessingStatus
    processed_input: Optional[dict] = None
    error: Optional[str] = None
    error_message: Optional[str] = None


@rom_router.post("/process-input-test", response_model=ProcessInputResponse)
async def process_input_step(request: ProcessInputRequest) -> ProcessInputResponse:
    """
    Process and structure input data (Text only version)
    This is the first step of the ROM workflow
    """
    try:
        # Generate IDs for this workflow instance
        project_id = uuid.uuid4()
        session_id = str(uuid.uuid4())
        
        logger.info(f"Starting process_input for project {project_id}, session {session_id}")
        
        # Create ROMInputData from request
        rom_input_data = ROMInputData(
            project_id=project_id,
            project_title=request.project_title,
            project_description=request.project_description,
            confidence_level=request.confidence_level,
            constraints=request.constraints,
            additional=request.additional,
            in_scope=request.in_scope,
            out_scope=request.out_scope,
            risks=request.risks,
            markets=request.markets,
            files_content=request.files_content,
            selected_project_ids=request.selected_project_ids[:3] if request.selected_project_ids else None,
            selected_project_titles=request.selected_project_titles[:3] if request.selected_project_titles else None,
        )
        
        # Create initial workflow state
        initial_state = WorkflowState(
            project_id=project_id,
            session_id=session_id,
            input_data=rom_input_data,
            status=ProcessingStatus.INITIATED,
            created_at=datetime.now(),
            updated_at=datetime.now()
        )
        
        # Print initial state before processing
        print(f"\n=== WORKFLOW STATE TRACKING (TEXT-ONLY) ===")
        print(f"Session ID: {session_id}")
        print(f"Project ID: {project_id}")
        print(f"Initial State Status: {initial_state.status}")
        print(f"Initial State Created At: {initial_state.created_at}")
        print(f"Processing input (text-only mode)...")
        
        # ── Prescreen RAW input before any LLM processing ──
        raw_input_dict = rom_input_data.dict()
        raw_input_dict["project_id"] = str(raw_input_dict["project_id"])
        prescreen_result = prescreen_input(raw_input_dict, files_uploaded_count=0)  # text-only endpoint, no file uploads
        if not prescreen_result.get("is_sufficient", True):
            logger.warning(f"[API][process-input-test] Input insufficient session={session_id}")
            # Save ERROR state to DB so /status and /session also reflect the error
            initial_state.status = ProcessingStatus.ERROR
            initial_state.error_message = prescreen_result.get("error_message")
            initial_state.updated_at = datetime.now()
            try:
                await rom_workflow.save_checkpoint(session_id, initial_state)
            except Exception as save_err:
                logger.error(f"[API][process-input-test] Failed to save error state: {save_err}")
            return ProcessInputResponse(
                success=False,
                message="Insufficient input to proceed with ROM estimation",
                session_id=session_id,
                project_id=str(project_id),
                status=ProcessingStatus.ERROR,
                error_message=prescreen_result.get("error_message"),
            )
        
        # Call the process_input_node directly for testing
        processed_state = await rom_workflow.process_input_node(initial_state)
        
        # Check if the state was saved to database
        try:
            # Try to retrieve the state from database to verify it was saved
            saved_state = await rom_workflow.get_state(session_id)
            print(f"Retrieved from DB - Status: {saved_state.status}")
        except Exception as db_error:
            print(f"Database Save: FAILED ✗ - {str(db_error)}")
        
        # ── Determine success from the ACTUAL state after processing ──
        node_errored = _is_error_state(processed_state)
        if node_errored:
            logger.warning(f"[API][process-input-test] process_input_node returned error state session={session_id}")
        
        # Prepare response
        response_data = {
            "success": not node_errored,
            "message": (processed_state.error_message or "Processing failed")
                       if node_errored
                       else "Input processed successfully",
            "session_id": session_id,
            "project_id": str(project_id),
            "status": processed_state.status,
            "processed_input": processed_state.processed_input.dict() if processed_state.processed_input else None,
            "error_message": processed_state.error_message if node_errored else None,
        }
        
        logger.info(f"Process input completed for project {project_id}, success={not node_errored}")
        return ProcessInputResponse(**response_data)
        
    except Exception as e:
        logger.error(f"Error in process_input_step: {str(e)}")
        return ProcessInputResponse(
            success=False,
            message="Failed to process input",
            session_id="",
            project_id="",
            status=ProcessingStatus.ERROR,
            error=str(e)
        )


@rom_router.post("/process-input", response_model=ProcessInputResponse)
async def process_input_with_files(
    project_title: str = Form(..., description="Project title"),
    project_description: str = Form(..., description="Project description"),
    confidence_level: int = Form(default=10, ge=1, le=100, description="Confidence level % (10, 25, 50, or 75)"),
    constraints: Optional[str] = Form(None, description="Project constraints"),
    additional: Optional[str] = Form(None, description="Additional information"),
    in_scope: Optional[str] = Form(None, description="Items in scope"),
    out_scope: Optional[str] = Form(None, description="Items out of scope"),
    risks: Optional[str] = Form(None, description="Project risks"),
    markets: Optional[str] = Form(None, description="Target markets (comma-separated)"),
    selected_project_ids: Optional[str] = Form(None, description="Optional JSON array of explicit ROM project IDs"),
    selected_project_titles: Optional[str] = Form(None, description="Optional JSON array of explicit ROM project titles"),
    files: Optional[List[UploadFile]] = File(None, description="Upload PPTX or PNG files (optional)")
) -> ProcessInputResponse:
    """
    Process and structure input data with file upload support
    Supports PPTX and PNG file uploads
    """
    try:
        # Generate IDs for this workflow instance
        project_id = uuid.uuid4()
        session_id = str(uuid.uuid4())
        parsed_selected_ids = _parse_selected_project_ids(selected_project_ids)
        parsed_selected_titles = _parse_selected_project_titles(selected_project_titles)
        
        logger.info(
            f"[API][process-input] START project_title={project_title!r} session={session_id} "
            f"files={len(files) if files else 0} selected_ids={len(parsed_selected_ids) if parsed_selected_ids else 0} "
            f"selected_titles={len(parsed_selected_titles) if parsed_selected_titles else 0}"
        )
        
        # Process uploaded files using existing utility function
        files_content = await process_file_uploads_aggregated(files, "Extract project requirements and details") if files else ""
        logger.info(f"[API][process-input] Files processed content_len={len(files_content)} session={session_id}")
        
        # Create ROMInputData from form data and processed files
        rom_input_data = ROMInputData(
            project_id=project_id,
            project_title=project_title,
            project_description=project_description,
            confidence_level=confidence_level,
            constraints=constraints,
            additional=additional,
            in_scope=in_scope,
            out_scope=out_scope,
            risks=risks,
            markets=markets,
            files_content=files_content,  # Processed file content or empty string
            selected_project_ids=parsed_selected_ids,
            selected_project_titles=parsed_selected_titles,
        )
        
        # Create initial workflow state
        initial_state = WorkflowState(
            project_id=project_id,
            session_id=session_id,
            input_data=rom_input_data,
            status=ProcessingStatus.INITIATED,
            created_at=datetime.now(),
            updated_at=datetime.now()
        )
        

        # ── Prescreen RAW input before any LLM processing ──
        raw_input_dict = rom_input_data.dict()
        raw_input_dict["project_id"] = str(raw_input_dict["project_id"])
        prescreen_result = prescreen_input(raw_input_dict, files_uploaded_count=len(files) if files else 0)
        if not prescreen_result.get("is_sufficient", True):
            logger.warning(f"[API][process-input] Input insufficient session={session_id}")
            # Save ERROR state to DB so /status and /session also reflect the error
            initial_state.status = ProcessingStatus.ERROR
            initial_state.error_message = prescreen_result.get("error_message")
            initial_state.updated_at = datetime.now()
            try:
                await rom_workflow.save_checkpoint(session_id, initial_state)
            except Exception as save_err:
                logger.error(f"[API][process-input] Failed to save error state: {save_err}")
            return ProcessInputResponse(
                success=False,
                message="Insufficient input to proceed with ROM estimation",
                session_id=session_id,
                project_id=str(project_id),
                status=ProcessingStatus.ERROR,
                error_message=prescreen_result.get("error_message"),
            )
        
        # Call the process_input_node directly
        processed_state = await rom_workflow.process_input_node(initial_state)
        logger.info(f"[API][process-input] process_input_node done status={processed_state.status} session={session_id}")
        
        # Print processed state
        print(f"Processed State Status: {processed_state.status}")
        
        # Check if the state was saved to database
        print(f"\n=== CHECKING DATABASE SAVE ===")
        try:
            # Try to retrieve the state from database to verify it was saved
            saved_state = await rom_workflow.get_state(session_id)
            print(f"Retrieved from DB - Status: {saved_state.status}")
        except Exception as db_error:
            print(f"Database Save: FAILED ✗ - {str(db_error)}")
        
        # ── Determine success from the ACTUAL state after processing ──
        node_errored = _is_error_state(processed_state)
        if node_errored:
            logger.warning(f"[API][process-input] process_input_node returned error state session={session_id}")
        
        # Prepare response
        response_data = {
            "success": not node_errored,
            "message": (processed_state.error_message or "Processing failed")
                       if node_errored
                       else f"Input processed successfully with {len(files) if files else 0} files",
            "session_id": session_id,
            "project_id": str(project_id),
            "status": processed_state.status,
            "processed_input": processed_state.processed_input.dict() if processed_state.processed_input else None,
            "error_message": processed_state.error_message if node_errored else None,
        }
        
        logger.info(f"[API][process-input] DONE status={processed_state.status} success={not node_errored} session={session_id}")
        return ProcessInputResponse(**response_data)
        
    except Exception as e:
        logger.error(f"[API][process-input] EXCEPTION: {str(e)} session={session_id}", exc_info=True)
        return ProcessInputResponse(
            success=False,
            message="Failed to process input with files",
            session_id="",
            project_id="",
            status=ProcessingStatus.ERROR,
            error=str(e)
        )


@rom_router.post("/search-similar-rom/{session_id}")
async def search_similar_rom_step(session_id: str):
    """
    Search for similar ROMs for an existing session.
    Idempotent: if already at SIMILAR_ROM_FOUND, returns success immediately.
    """
    try:
        print(f"[API][search-similar-rom] START session={session_id}")

        current_state = await rom_workflow.get_state(session_id)
        print(f"[API][search-similar-rom] DB state={current_state.status if current_state else 'NOT_FOUND'} session={session_id}")

        if _is_error_state(current_state):
            print(f"[API][search-similar-rom] ERROR: Session not found or in error state session={session_id}")
            return {"success": False, "session_id": session_id, "error": "Session not found or in error state"}

        # Idempotent: already done
        if current_state.status == ProcessingStatus.SIMILAR_ROM_FOUND:
            print(f"[API][search-similar-rom] Already SIMILAR_ROM_FOUND — skipping session={session_id}")
            count = len(current_state.similar_roms_content) if current_state.similar_roms_content else 0
            if count == 0:
                return {
                    "success": True, "session_id": session_id, "status": current_state.status,
                    "similar_roms_content_count": 0,
                    "warning_message": "No similar projects were found in the library. The estimate will be generated using domain knowledge and the project details you provided. For a more calibrated estimate, consider adding more project context or uploading supporting documents.",
                    "message": "Search completed — no similar ROMs found, proceeding with domain knowledge"
                }
            return {
                "success": True, "session_id": session_id, "status": current_state.status,
                "similar_roms_content_count": count,
                "message": "Already in SIMILAR_ROM_FOUND state"
            }

        if current_state.status != ProcessingStatus.INPUT_PROCESSED:
            print(f"[API][search-similar-rom] ERROR: Invalid state {current_state.status} session={session_id}")
            return {
                "success": False, "session_id": session_id,
                "error": f"Invalid state for search_similar_rom. Expected INPUT_PROCESSED, got {current_state.status}"
            }

        print(f"[API][search-similar-rom] Running search_similar_rom_node session={session_id}")
        updated_state = await rom_workflow.search_similar_rom_node(current_state)
        count = len(updated_state.similar_roms_content) if updated_state.similar_roms_content else 0
        print(f"[API][search-similar-rom] Node complete status={updated_state.status} similar_roms={count} session={session_id}")

        # Guaranteed save — always persist regardless of what the node did internally
        try:
            await rom_workflow.save_checkpoint(session_id, updated_state)
            print(f"[API][search-similar-rom] Checkpoint saved status={updated_state.status} session={session_id}")
        except Exception as save_err:
            print(f"[API][search-similar-rom] CRITICAL: save_checkpoint failed: {save_err} session={session_id}")
            logger.error(f"[API][search-similar-rom] save_checkpoint failed: {save_err}", exc_info=True)

        print(f"[API][search-similar-rom] DONE status={updated_state.status} count={count} session={session_id}")
        if count == 0:
            return {
                "success": True, "session_id": session_id, "status": updated_state.status,
                "similar_roms_content_count": 0,
                "warning_message": "No similar projects were found in the library. The estimate will be generated using domain knowledge and the project details you provided. For a more calibrated estimate, consider adding more project context or uploading supporting documents.",
                "message": "Search completed — no similar ROMs found, proceeding with domain knowledge"
            }
        return {
            "success": True, "session_id": session_id, "status": updated_state.status,
            "similar_roms_content_count": count,
            "message": f"Found {count} similar ROM contents"
        }

    except Exception as e:
        print(f"[API][search-similar-rom] EXCEPTION: {str(e)} session={session_id}")
        logger.error(f"[API][search-similar-rom] EXCEPTION", exc_info=True)
        return {"success": False, "session_id": session_id, "error": str(e)}


@rom_router.post("/extract-details/{session_id}")
async def extract_details_step(session_id: str, background_tasks: BackgroundTasks):
    """
    Step 3: Start extraction in background and return immediately.
    Self-healing: if state is INPUT_PROCESSED (search step not yet persisted),
    runs search_similar_rom inline before launching background extraction.
    UI should poll GET /review/{session_id} for completion.
    """
    try:
        print(f"[API][extract-details] START session={session_id}")

        current_state = await rom_workflow.get_state(session_id)
        print(f"[API][extract-details] DB state={current_state.status if current_state else 'NOT_FOUND'} session={session_id}")

        if _is_error_state(current_state):
            print(f"[API][extract-details] ERROR: Session not found or in error state session={session_id}")
            return {"success": False, "session_id": session_id, "error": "Session not found or in error state"}

        # Idempotent: already extracted
        if current_state.status == ProcessingStatus.DETAILS_EXTRACTED:
            print(f"[API][extract-details] Already DETAILS_EXTRACTED — skipping session={session_id}")
            return {"success": True, "session_id": session_id, "status": current_state.status,
                    "message": "Details already extracted"}

        # SELF-HEALING: if search step result wasn’t persisted yet, run it inline now
        if current_state.status == ProcessingStatus.INPUT_PROCESSED:
            print(f"[API][extract-details] SELF-HEAL: state is INPUT_PROCESSED — running search_similar_rom inline session={session_id}")
            try:
                current_state = await rom_workflow.search_similar_rom_node(current_state)
                await rom_workflow.save_checkpoint(session_id, current_state)
                print(f"[API][extract-details] SELF-HEAL done new state={current_state.status} session={session_id}")
            except Exception as heal_err:
                print(f"[API][extract-details] SELF-HEAL search FAILED: {heal_err} — forcing SIMILAR_ROM_FOUND session={session_id}")
                logger.error(f"[API][extract-details] Self-heal failed", exc_info=True)
                # Force-advance so extraction can still run without similar ROMs
                current_state.status = ProcessingStatus.SIMILAR_ROM_FOUND
                current_state.similar_roms_content = current_state.similar_roms_content or []
                current_state.updated_at = datetime.now()
                try:
                    await rom_workflow.save_checkpoint(session_id, current_state)
                    print(f"[API][extract-details] SELF-HEAL force-saved SIMILAR_ROM_FOUND session={session_id}")
                except Exception as fe:
                    print(f"[API][extract-details] SELF-HEAL force-save also failed: {fe} session={session_id}")

        if current_state.status != ProcessingStatus.SIMILAR_ROM_FOUND:
            print(f"[API][extract-details] ERROR: unexpected state {current_state.status} after self-heal session={session_id}")
            return {"success": False, "session_id": session_id,
                    "error": f"Invalid state for extract_details. Expected SIMILAR_ROM_FOUND, got {current_state.status}"}

        print(f"[API][extract-details] Launching background extraction session={session_id}")
        state_snapshot = current_state

        async def _bg_extract(sid: str, state):
            try:
                print(f"[BG_EXTRACT] START session={sid} status={state.status}")
                updated = await rom_workflow.extract_details_node(state)
                print(f"[BG_EXTRACT] DONE session={sid} status={updated.status}")
            except Exception as e:
                print(f"[BG_EXTRACT] EXCEPTION session={sid}: {e}")
                logger.error(f"[BG_EXTRACT] EXCEPTION session={sid}", exc_info=True)
                try:
                    state.status = ProcessingStatus.ERROR
                    state.updated_at = datetime.now()
                    await rom_workflow.save_checkpoint(sid, state)
                    print(f"[BG_EXTRACT] Saved ERROR state session={sid}")
                except Exception as save_err:
                    print(f"[BG_EXTRACT] Failed to save ERROR state session={sid}: {save_err}")

        background_tasks.add_task(_bg_extract, session_id, state_snapshot)
        print(f"[API][extract-details] Background task queued session={session_id}")
        return {
            "success": True, "session_id": session_id, "status": current_state.status,
            "message": "Extraction started in background — poll GET /review/{session_id} for progress"
        }

    except Exception as e:
        print(f"[API][extract-details] EXCEPTION: {str(e)} session={session_id}")
        logger.error(f"[API][extract-details] EXCEPTION", exc_info=True)
        return {"success": False, "session_id": session_id, "error": str(e)}


# Review-related models
class UserFeedbackRequest(BaseModel):
    """Request model for user feedback/review"""
    approved: bool = Field(..., description="True to approve, False to request changes")
    feedback: Optional[str] = Field(None, description="Text feedback explaining the decision")
    changes: Optional[dict] = Field(None, description="Structured changes to apply (optional)")


class ReviewDataResponse(BaseModel):
    """Response model for review data endpoint"""
    success: bool
    session_id: str
    status: ProcessingStatus
    project_title: str
    extracted_details: Optional[dict] = None
    detailed_rom: Optional[dict] = None  # Add detailed ROM data for detailed ROM reviews
    awaiting_review: bool = False
    review_iteration: int = 0
    review_type: str = "details"  # "details" or "detailed_rom"
    error: Optional[str] = None
    extraction_quality: Optional[dict] = None  # Pre-screen result: {is_sufficient, message, guidance}
    warning_message: Optional[str] = None  # Non-fatal warning (e.g. fallback extraction)


class SubmitReviewResponse(BaseModel):
    """Response model for submit review endpoint"""
    success: bool
    session_id: str
    status: ProcessingStatus
    action_taken: str 
    next_step: str    
    message: str
    error: Optional[str] = None



@rom_router.get("/review/{session_id}", response_model=ReviewDataResponse)
async def get_review_data(session_id: str):
    """
    Get data that needs user review - handles both extracted details and detailed ROM reviews
    Returns the appropriate data based on current workflow state.
    
    Auto-progresses workflow if stuck at intermediate states (INPUT_PROCESSED, SIMILAR_ROM_FOUND).
    """
    try:
        logger.info(f"[API][review] START session={session_id}")
        
        # Get current state
        current_state = await rom_workflow.get_state(session_id)
        logger.info(f"[API][review] DB state={current_state.status if current_state else 'NOT_FOUND'} session={session_id}")
        
        if _is_error_state(current_state):
            return ReviewDataResponse(
                success=False,
                session_id=session_id,
                status=ProcessingStatus.ERROR,
                project_title="Unknown",
                error="Session not found or in error state"
            )
        
        # AUTO-PROGRESS: Only advance through fast non-LLM steps (INITIATED → INPUT_PROCESSED → SIMILAR_ROM_FOUND)
        # SIMILAR_ROM_FOUND → DETAILS_EXTRACTED is handled by /extract-details (background task)
        fast_intermediate_states = [
            ProcessingStatus.INITIATED,
            ProcessingStatus.INPUT_PROCESSED,
        ]
        
        max_auto_progress = 3
        progress_count = 0
        
        while current_state.status in fast_intermediate_states and progress_count < max_auto_progress:
            progress_count += 1
            print(f"[REVIEW_AUTO_PROGRESS] Progressing from {current_state.status} (step {progress_count})")
            try:
                if current_state.status == ProcessingStatus.INITIATED:
                    print(f"[REVIEW_AUTO_PROGRESS] Calling process_input_node...")
                    current_state = await rom_workflow.process_input_node(current_state)
                    await rom_workflow.save_checkpoint(session_id, current_state)
                elif current_state.status == ProcessingStatus.INPUT_PROCESSED:
                    print(f"[REVIEW_AUTO_PROGRESS] Calling search_similar_rom_node...")
                    current_state = await rom_workflow.search_similar_rom_node(current_state)
                    await rom_workflow.save_checkpoint(session_id, current_state)
                print(f"[REVIEW_AUTO_PROGRESS] New status: {current_state.status}")
            except Exception as progress_error:
                logger.error(f"Error auto-progressing workflow: {progress_error}")
                print(f"[REVIEW_AUTO_PROGRESS] Error: {progress_error}")
                import traceback
                traceback.print_exc()
                break
        
        # If still in SIMILAR_ROM_FOUND, background extraction hasn't completed yet
        if current_state.status == ProcessingStatus.SIMILAR_ROM_FOUND:
            return ReviewDataResponse(
                success=False,
                session_id=session_id,
                status=current_state.status,
                project_title=current_state.input_data.project_title,
                error="Extraction in progress — please poll again shortly"
            )
        
        # Check if session is now in a reviewable state
        reviewable_states = [
            ProcessingStatus.DETAILS_EXTRACTED,      # First review: extracted details
            ProcessingStatus.USER_REVIEW_PENDING,    # Waiting for details review
            ProcessingStatus.DETAILED_ROM_GENERATED, # Second review: detailed ROM
            ProcessingStatus.DETAILED_ROM_REVIEW_PENDING  # Waiting for detailed ROM review
        ]
        
        if current_state.status not in reviewable_states:
            return ReviewDataResponse(
                success=False,
                session_id=session_id,
                status=current_state.status,
                project_title=current_state.input_data.project_title,
                error=f"Session not ready for review. Current status: {current_state.status}"
            )
        
        # Determine review type and data to return
        review_type = "details"
        extracted_details = None
        detailed_rom = None
        awaiting_review = False
        
        if current_state.status in [ProcessingStatus.DETAILS_EXTRACTED, ProcessingStatus.USER_REVIEW_PENDING]:
            # First review: extracted details
            review_type = "details"
            extracted_details = current_state.extracted_details.dict() if current_state.extracted_details else None
            awaiting_review = current_state.status == ProcessingStatus.USER_REVIEW_PENDING
            
        elif current_state.status in [ProcessingStatus.DETAILED_ROM_GENERATED, ProcessingStatus.DETAILED_ROM_REVIEW_PENDING]:
            # Second review: detailed ROM
            review_type = "detailed_rom"
            detailed_rom = current_state.detailed_rom.dict() if current_state.detailed_rom else None
            awaiting_review = current_state.status == ProcessingStatus.DETAILED_ROM_REVIEW_PENDING
            # Also include extracted details for context
            extracted_details = current_state.extracted_details.dict() if current_state.extracted_details else None
        
        print(f"\n=== REVIEW DATA REQUEST ===")
        print(f"Session ID: {session_id}")
        print(f"=== END REVIEW DATA REQUEST ===\n")

        # Pre-screen extracted details quality when in a details review state
        extraction_quality = None
        if review_type == "details" and extracted_details:
            try:
                extraction_quality = prescreen_extracted_details(extracted_details)
            except Exception as pse:
                logger.warning(f"[PRESCREEN] Failed to pre-screen extracted details: {pse}")

        # Determine success.
        # A warning_message that mentions "fallback" or "no usable data" means the
        # extraction failed and only generic placeholders were returned.  Treat
        # this the same as a fatal error so the UI shows the error view, not the
        # review-and-approve view (approving generic details would produce a
        # meaningless ROM).
        has_extraction_error = bool(current_state.error_message)
        has_fallback_warning = bool(
            current_state.warning_message
            and ("fallback" in current_state.warning_message.lower()
                 or "no usable data" in current_state.warning_message.lower())
        )
        has_reviewable_data = extracted_details is not None or detailed_rom is not None
        review_success = has_reviewable_data and not has_extraction_error and not has_fallback_warning

        # Build error string for UI
        review_error = None
        if has_extraction_error:
            review_error = current_state.error_message
        elif has_fallback_warning:
            review_error = current_state.warning_message

        # warning_message is only surfaced when it is NOT a fallback error
        warning_msg = None
        if current_state.warning_message and not has_fallback_warning:
            warning_msg = current_state.warning_message

        # Return review data
        return ReviewDataResponse(
            success=review_success,
            session_id=session_id,
            status=current_state.status,
            project_title=current_state.input_data.project_title,
            extracted_details=extracted_details,
            detailed_rom=detailed_rom,
            awaiting_review=awaiting_review,
            review_iteration=current_state.review_iteration,
            review_type=review_type,
            extraction_quality=extraction_quality,
            warning_message=warning_msg,
            error=review_error
        )
        
    except Exception as e:
        logger.error(f"Error getting review data: {str(e)}")
        return ReviewDataResponse(
            success=False,
            session_id=session_id,
            status=ProcessingStatus.ERROR,
            project_title="Unknown",
            error=str(e)
        )



@rom_router.post("/review/{session_id}", response_model=SubmitReviewResponse)
async def submit_review(session_id: str, feedback: UserFeedbackRequest):
    """
    Submit user review/feedback for extracted details or detailed ROM
    ONLY saves the feedback, doesn't apply changes yet
    """
    try:
        logger.info(f"Submitting review for session: {session_id}")
        
        # Get current state
        current_state = await rom_workflow.get_state(session_id)
        
        if _is_error_state(current_state):
            return SubmitReviewResponse(
                success=False,
                session_id=session_id,
                status=ProcessingStatus.ERROR,
                action_taken="error",
                next_step="none",
                message="Session not found or in error state"
            )
        
        # Import UserFeedback from schema
        from .schema import UserFeedback
        
        # Determine review type based on current status
        review_type = None
        if current_state.status in [ProcessingStatus.DETAILS_EXTRACTED, ProcessingStatus.USER_REVIEW_PENDING]:
            review_type = "details"
        elif current_state.status in [ProcessingStatus.DETAILED_ROM_GENERATED, ProcessingStatus.DETAILED_ROM_REVIEW_PENDING]:
            review_type = "detailed_rom"
        else:
            return SubmitReviewResponse(
                success=False,
                session_id=session_id,
                status=current_state.status,
                action_taken="error",
                next_step="none",
                message=f"Invalid state for review submission: {current_state.status}",
                error=f"Cannot review in status: {current_state.status}"
            )

        # Create UserFeedback object with appropriate review type
        user_feedback = UserFeedback(
            approved=feedback.approved,
            feedback=feedback.feedback,
            changes=feedback.changes,
            timestamp=datetime.now(),
            review_type=review_type
        )
        
        print(f"\n=== USER REVIEW SUBMISSION ===")
        print(f"Session ID: {session_id}")
        print(f"Current Status: {current_state.status}")
        print(f"Review Type: {review_type}")
        print(f"User Decision: {'APPROVED' if feedback.approved else 'REJECTED'}")
        print(f"Feedback: {feedback.feedback}")
        
        # Update state with user feedback - ONLY SAVE THE FEEDBACK, DON'T APPLY CHANGES
        current_state.user_feedback = user_feedback
        current_state.updated_at = datetime.now()
        
        # Update state status based on approval or rejection
        if feedback.approved:
            if review_type == "details":
                current_state.status = ProcessingStatus.DETAILS_EXTRACTED #ProcessingStatus.USER_REVIEW_APPROVED
                action_taken = "approved"
                next_step = "generate_detailed_rom"
                message = "Details review approved, proceeding to detailed ROM generation"
            else:  # "detailed_rom"
                current_state.status = ProcessingStatus.DETAILED_ROM_GENERATED #ProcessingStatus.DETAILED_ROM_APPROVED
                action_taken = "approved"
                next_step = "generate_summary"
                message = "Detailed ROM approved, proceeding to final summary"
        else:
            # For rejection, increment the review iteration
            current_state.review_iteration += 1
            
            if review_type == "details":
                current_state.status = ProcessingStatus.USER_REVIEW_PENDING
                action_taken = "revision_requested"
                next_step = "extract_details"
                message = f"Details revision requested (iteration {current_state.review_iteration})"
            else:  # "detailed_rom"
                current_state.status = ProcessingStatus.DETAILED_ROM_REVIEW_PENDING
                action_taken = "revision_requested"
                next_step = "generate_detailed_rom"
                message = f"Detailed ROM revision requested (iteration {current_state.review_iteration})"
        
        # CRITICAL: Save updated state with feedback
        save_success = await rom_workflow.save_checkpoint(session_id, current_state)
        if not save_success:
            logger.error(f"Failed to save user feedback for session {session_id}")
            message += " (Warning: State save failed)"
        
        print(f"Action Taken: {action_taken}")
        print(f"Next Step: {next_step}")
        print(f"New Status: {current_state.status}")
        print(f"Review Iteration: {current_state.review_iteration}")
        print(f"=== END REVIEW SUBMISSION ===\n")
        
        return SubmitReviewResponse(
            success=True,
            session_id=session_id,
            status=current_state.status,
            action_taken=action_taken,
            next_step=next_step,
            message=message
        )
        
    except Exception as e:
        logger.error(f"Error submitting review: {str(e)}")
        return SubmitReviewResponse(
            success=False,
            session_id=session_id,
            status=ProcessingStatus.ERROR,
            action_taken="error",
            next_step="none",
            message=f"Failed to submit review: {str(e)}",
            error=str(e)
        )



@rom_router.post("/continue-workflow/{session_id}")
async def continue_workflow_step(session_id: str, background_tasks: BackgroundTasks):
    """
    Continue workflow to next step in background. Returns immediately.
    UI should poll GET /review/{session_id} or GET /status/{session_id}.
    """
    try:
        logger.info(f"Continuing workflow for session: {session_id}")
        
        # Get current state
        current_state = await rom_workflow.get_state(session_id)
        
        if _is_error_state(current_state):
            return {
                "success": False,
                "session_id": session_id,
                "error": "Session not found or in error state"
            }
        
        print(f"\n=== CONTINUE WORKFLOW (BACKGROUND) ===")
        print(f"Session ID: {session_id}")
        print(f"Current Status: {current_state.status}")
        
        # Completed — nothing to do
        if current_state.status == ProcessingStatus.COMPLETED:
            return {"success": True, "session_id": session_id, "current_status": current_state.status,
                    "message": "Workflow already completed"}
        
        # Snapshot state for background task (avoid mutation issues)
        state_for_bg = current_state

        async def _bg_continue(sid: str, state):
            """Run the next workflow step in background."""
            try:
                print(f"[BG_CONTINUE] Starting from status={state.status}")
                updated = state

                if state.status in [ProcessingStatus.DETAILS_EXTRACTED, ProcessingStatus.USER_REVIEW_PENDING]:
                    if state.user_feedback and state.user_feedback.approved:
                        print("[BG_CONTINUE] Approved details → generating detailed ROM")
                        # Signal ROM generation immediately so the UI shows a meaningful status
                        state.status = ProcessingStatus.GENERATING_ROM
                        state.updated_at = datetime.now()
                        await rom_workflow.save_checkpoint(sid, state)
                        updated = await rom_workflow.generate_detailed_rom_node(state)
                    elif state.user_feedback and not state.user_feedback.approved:
                        print("[BG_CONTINUE] Feedback requested → re-extracting details")
                        if state.extracted_details and state.user_feedback.feedback:
                            from ._utils_update import incorporate_user_feedback
                            from .schema import ExtractedDetails
                            updated_dict = incorporate_user_feedback(
                                state.extracted_details.dict(), state.user_feedback.feedback
                            )
                            updated.extracted_details = ExtractedDetails(**updated_dict)
                            updated.status = ProcessingStatus.DETAILS_EXTRACTED
                        else:
                            updated = await rom_workflow.extract_details_node(state)
                    else:
                        updated = await rom_workflow.wait_user_review_node(state)

                elif state.status in [ProcessingStatus.DETAILED_ROM_GENERATED, ProcessingStatus.DETAILED_ROM_REVIEW_PENDING]:
                    if state.user_feedback and state.user_feedback.approved:
                        print("[BG_CONTINUE] Approved ROM → generating summary")
                        state.status = ProcessingStatus.GENERATING_ROM
                        state.updated_at = datetime.now()
                        await rom_workflow.save_checkpoint(sid, state)
                        updated = await rom_workflow.generate_summary_node(state)
                    elif state.user_feedback and not state.user_feedback.approved:
                        print("[BG_CONTINUE] ROM feedback → re-generating ROM")
                        # Signal ROM regeneration immediately
                        state.status = ProcessingStatus.GENERATING_ROM
                        state.updated_at = datetime.now()
                        await rom_workflow.save_checkpoint(sid, state)
                        if state.detailed_rom and state.user_feedback.feedback:
                            from ._utils_update import incorporate_user_feedback
                            from .schema import DetailedROM
                            updated_dict = incorporate_user_feedback(
                                state.detailed_rom.dict(), state.user_feedback.feedback
                            )
                            updated.detailed_rom = DetailedROM(**updated_dict)
                            updated.status = ProcessingStatus.DETAILED_ROM_GENERATED
                        else:
                            updated = await rom_workflow.generate_detailed_rom_node(state)
                    else:
                        updated = await rom_workflow.wait_detailed_review_node(state)

                elif state.status == ProcessingStatus.SIMILAR_ROM_FOUND:
                    updated = await rom_workflow.extract_details_node(state)
                elif state.status == ProcessingStatus.INPUT_PROCESSED:
                    updated = await rom_workflow.search_similar_rom_node(state)
                elif state.status == ProcessingStatus.INITIATED:
                    updated = await rom_workflow.process_input_node(state)
                
                await rom_workflow.save_checkpoint(sid, updated)
                print(f"[BG_CONTINUE] Done — new status={updated.status}")
            except Exception as e:
                logger.error(f"[BG_CONTINUE] Failed for {sid}: {e}")
                import traceback
                traceback.print_exc()
                # CRITICAL: Save error state so the UI stops polling
                try:
                    state.status = ProcessingStatus.ERROR
                    state.updated_at = datetime.now()
                    await rom_workflow.save_checkpoint(sid, state)
                    print(f"[BG_CONTINUE] Saved ERROR state for {sid}")
                except Exception as save_err:
                    logger.error(f"[BG_CONTINUE] Failed to save error state: {save_err}")

        background_tasks.add_task(_bg_continue, session_id, state_for_bg)
        
        return {
            "success": True,
            "session_id": session_id,
            "previous_status": current_state.status,
            "current_status": current_state.status,
            "message": "Workflow step started in background — poll /status/{session_id} for progress"
        }
        
    except Exception as e:
        import traceback
        logger.error(f"Error continuing workflow: {str(e)}")
        print(f"[WORKFLOW] ERROR: {e}")
        print(traceback.format_exc())
        return {
            "success": False,
            "session_id": session_id,
            "error": str(e)
        }


@rom_router.get("/status/{session_id}")
async def get_session_status(session_id: str):
    """
    Lightweight status endpoint for polling during background tasks.
    Returns only status + project title, no LLM calls, no auto-progress.
    Use this instead of /review during background processing.
    """
    try:
        state = await rom_workflow.get_state(session_id)
        if not state:
            return {"success": False, "session_id": session_id, "status": None, "error": "Session not found"}
        
        is_error = _is_error_state(state)
        
        is_processing = state.status in [
            ProcessingStatus.INITIATED,
            ProcessingStatus.INPUT_PROCESSED,
            ProcessingStatus.SIMILAR_ROM_FOUND,
            ProcessingStatus.GENERATING_ROM,
        ]
        is_reviewable = state.status in [
            ProcessingStatus.DETAILS_EXTRACTED,
            ProcessingStatus.USER_REVIEW_PENDING,
            ProcessingStatus.DETAILED_ROM_GENERATED,
            ProcessingStatus.DETAILED_ROM_REVIEW_PENDING,
            ProcessingStatus.COMPLETED,
            ProcessingStatus.FINAL_SUMMARY_GENERATED,
        ]
        
        return {
            "success": not is_error,
            "session_id": session_id,
            "status": state.status,
            "project_title": state.input_data.project_title,
            "is_processing": is_processing,
            "is_reviewable": is_reviewable,
            "is_error": is_error,
            "has_extracted_details": state.extracted_details is not None,
            "has_detailed_rom": state.detailed_rom is not None,
            "has_summary_rom": state.summary_rom is not None,
            "review_iteration": state.review_iteration,
            "updated_at": str(state.updated_at),
            "error_message": state.error_message if is_error and state.error_message else None,
            "error": state.error_message if is_error and state.error_message else ("Background processing failed — please retry" if is_error else None),
        }
    except Exception as e:
        return {"success": False, "session_id": session_id, "status": None, "error": str(e)}



@rom_router.post("/debug-fix-state/{session_id}")
async def debug_fix_state(session_id: str):
    """
    Debug endpoint to fix stuck workflow states
    Use with caution - this bypasses normal workflow logic
    """
    try:
        logger.info(f"Debug fixing state for session: {session_id}")
        
        # Get current state
        current_state = await rom_workflow.get_state(session_id)
        
        if not current_state:
            return {
                "success": False,
                "session_id": session_id,
                "error": "Session not found"
            }
        
        print(f"\n=== DEBUG STATE FIX ===")
        print(f"Session ID: {session_id}")
        print(f"Current Status: {current_state.status}")
        print(f"Has Extracted Details: {'YES' if current_state.extracted_details else 'NO'}")
        print(f"Has Detailed ROM: {'YES' if current_state.detailed_rom else 'NO'}")
        print(f"User Feedback: {current_state.user_feedback}")
        
        fixed_state = None
        fix_action = ""
        
        # Fix logic based on current state
        if current_state.status == ProcessingStatus.USER_REVIEW_PENDING:
            if current_state.extracted_details and not current_state.detailed_rom:
                # Should generate detailed ROM
                fixed_state = await rom_workflow.generate_detailed_rom_node(current_state)
                fix_action = "Generated detailed ROM from extracted details"
                
        elif current_state.status == ProcessingStatus.DETAILS_EXTRACTED:
            # Move to review state
            fixed_state = await rom_workflow.wait_user_review_node(current_state)
            fix_action = "Moved to user review state"
            
        elif current_state.status == ProcessingStatus.DETAILED_ROM_GENERATED:
            # Move to detailed review
            fixed_state = await rom_workflow.wait_detailed_review_node(current_state)
            fix_action = "Moved to detailed ROM review state"
        
        else:
            return {
                "success": False,
                "session_id": session_id,
                "error": f"No fix available for state: {current_state.status}"
            }
        
        if fixed_state:
            # Save the fixed state
            save_success = await rom_workflow.save_checkpoint(session_id, fixed_state)
            
            print(f"Fix Action: {fix_action}")
            print(f"New Status: {fixed_state.status}")
            print(f"State Saved: {'YES' if save_success else 'NO'}")
            print(f"=== END DEBUG FIX ===\n")
            
            return {
                "success": True,
                "session_id": session_id,
                "fix_action": fix_action,
                "previous_status": current_state.status,
                "new_status": fixed_state.status,
                "state_saved": save_success
            }
        
        return {
            "success": False,
            "session_id": session_id,
            "error": "Could not determine appropriate fix"
        }
        
    except Exception as e:
        logger.error(f"Error in debug fix state: {str(e)}")
        return {
            "success": False,
            "session_id": session_id,
            "error": str(e)
        }



@rom_router.get("/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "service": "ROM API",
        "timestamp": datetime.now().isoformat()
    }


# Response models for new APIs
class DeleteSessionResponse(BaseModel):
    """Response model for delete session endpoint"""
    success: bool
    message: str
    session_id: str
    error: Optional[str] = None


class ModifyROMRequest(BaseModel):
    """Request model for ROM modification"""
    modifications: dict = Field(..., description="JSON dictionary containing modification requests")
    apply_changes: bool = Field(default=True, description="Whether to apply changes or just validate")


class ModifyROMResponse(BaseModel):
    """Response model for ROM modification"""
    success: bool
    message: str
    session_id: str
    modifications_applied: Optional[dict] = None
    updated_status: Optional[ProcessingStatus] = None
    changes_summary: Optional[str] = None
    error: Optional[str] = None


@rom_router.delete("/session/{session_id}", response_model=DeleteSessionResponse)
async def delete_session(session_id: str):
    """
    Delete a workflow session and all associated data
    """
    try:
        logger.info(f"Attempting to delete session: {session_id}")
        
        # Check if session exists
        workflow_state = await rom_workflow.get_state(session_id)
        
        if not workflow_state:
            logger.warning(f"Session {session_id} not found for deletion")
            return DeleteSessionResponse(
                success=False,
                message="Session not found",
                session_id=session_id,
                error="The specified session does not exist or has already been deleted"
            )
        
        print(f"\n=== DELETE SESSION ===")
        print(f"Session ID: {session_id}")
        print(f"Project Title: {workflow_state.input_data.project_title}")
        print(f"Current Status: {workflow_state.status}")
        print(f"Created At: {workflow_state.created_at}")
        
        # Delete the session from database
        try:
            # Use the workflow's delete method
            delete_success = await rom_workflow.delete_state(session_id)
            
            if delete_success:
                logger.info(f"Successfully deleted session {session_id}")
                print(f"Session deleted successfully")
                print(f"=== END DELETE SESSION ===\n")
                
                return DeleteSessionResponse(
                    success=True,
                    message=f"Session '{session_id}' has been successfully deleted",
                    session_id=session_id
                )
            else:
                logger.error(f"Failed to delete session {session_id} from database")
                return DeleteSessionResponse(
                    success=False,
                    message="Failed to delete session from database",
                    session_id=session_id,
                    error="Database deletion operation failed"
                )
                
        except Exception as db_error:
            logger.error(f"Database error while deleting session {session_id}: {str(db_error)}")
            return DeleteSessionResponse(
                success=False,
                message="Database error occurred during deletion",
                session_id=session_id,
                error=f"Database error: {str(db_error)}"
            )
        
    except Exception as e:
        logger.error(f"Error deleting session {session_id}: {str(e)}")
        return DeleteSessionResponse(
            success=False,
            message="Failed to delete session",
            session_id=session_id,
            error=str(e)
        )


def _make_serializable(obj):
    """Convert Pydantic models and other non-serializable objects to dict"""
    if hasattr(obj, 'dict'):
        return obj.dict()
    elif isinstance(obj, dict):
        return {k: _make_serializable(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_make_serializable(item) for item in obj]
    else:
        return obj


@rom_router.post("/modify-rom/{session_id}", response_model=ModifyROMResponse)
async def modify_rom_estimates(session_id: str, request: ModifyROMRequest):
    """
    Modify ROM estimates based on user requests
    Supports both local and global modifications with intelligent interpretation
    """
    try:
        logger.info(f"Modifying ROM estimates for session: {session_id}")
        
        # Get current state
        current_state = await rom_workflow.get_state(session_id)
        
        if not current_state:
            return ModifyROMResponse(
                success=False,
                message="Session not found",
                session_id=session_id,
                error="The specified session does not exist"
            )
        
        # Check if session has data to modify - ROM must be completed
        valid_states = [
            ProcessingStatus.FINAL_SUMMARY_GENERATED,
            ProcessingStatus.COMPLETED
        ]
        
        if current_state.status not in valid_states:
            return ModifyROMResponse(
                success=False,
                message="ROM must be completed before modifications",
                session_id=session_id,
                error=f"Cannot modify ROM in current state: {current_state.status}. ROM must be completed (FINAL_SUMMARY_GENERATED) before modifications can be applied."
            )
        
        print(f"\n=== MODIFY ROM ESTIMATES ===")
        print(f"Session ID: {session_id}")
        print(f"Project: {current_state.input_data.project_title}")
        print(f"Current Status: {current_state.status}")
        print(f"Modifications Request: {request.modifications}")
        print(f"Apply Changes: {request.apply_changes}")
        
        # Import the modification utilities
        from ._utils_update import (
            create_comprehensive_modifications,
            apply_comprehensive_modifications,
            generate_modification_summary,
            interpret_modification_request,
            apply_modifications_to_state
        )
        
        # Create comprehensive modifications (simpler approach)
        try:
            comprehensive_mods = create_comprehensive_modifications(
                request.modifications,
                current_state
            )
            
            print(f"Comprehensive modifications: {comprehensive_mods}")
            
        except Exception as interpret_error:
            logger.error(f"Error creating comprehensive modifications: {interpret_error}")
            return ModifyROMResponse(
                success=False,
                message="Failed to process modification request",
                session_id=session_id,
                error=f"Processing error: {str(interpret_error)}"
            )
        
        # Apply modifications if requested
        if request.apply_changes:
            try:
                # Apply the comprehensive modifications to the workflow state
                modified_state = apply_comprehensive_modifications(
                    current_state,
                    comprehensive_mods
                )
                
                # Generate summary of changes
                changes_summary = generate_modification_summary(
                    current_state,
                    modified_state,
                    comprehensive_mods
                )
                
                # Update state metadata
                modified_state.updated_at = datetime.now()
                modified_state.review_iteration += 1
                
                # Save the modified state
                save_success = await rom_workflow.save_checkpoint(session_id, modified_state)
                
                if save_success:
                    print(f"Modifications applied successfully")
                    print(f"Changes Summary: {changes_summary}")
                    print(f"New Status: {modified_state.status}")
                    print(f"=== END MODIFY ROM ESTIMATES ===\n")
                    
                    # Ensure modifications_applied is JSON serializable
                    serializable_mods = _make_serializable(comprehensive_mods)
                    
                    return ModifyROMResponse(
                        success=True,
                        message="ROM estimates modified successfully",
                        session_id=session_id,
                        modifications_applied=serializable_mods,
                        updated_status=modified_state.status,
                        changes_summary=changes_summary
                    )
                else:
                    logger.error(f"Failed to save modified state for session {session_id}")
                    return ModifyROMResponse(
                        success=False,
                        message="Failed to save modifications",
                        session_id=session_id,
                        error="Database save operation failed"
                    )
                    
            except Exception as apply_error:
                logger.error(f"Error applying modifications: {apply_error}")
                return ModifyROMResponse(
                    success=False,
                    message="Failed to apply modifications",
                    session_id=session_id,
                    error=f"Application error: {str(apply_error)}"
                )
        else:
            # Just validate and return comprehensive mods without applying
            changes_summary = f"Validation successful. Modifications identified for {len(comprehensive_mods.get('modifications_to_apply', {}))} components."
            
            print(f"Validation completed without applying changes")
            print(f"Changes Summary: {changes_summary}")
            print(f"=== END MODIFY ROM ESTIMATES ===\n")
            
            # Ensure modifications_applied is JSON serializable
            serializable_mods = _make_serializable(comprehensive_mods)
            
            return ModifyROMResponse(
                success=True,
                message="Modification request validated successfully (not applied)",
                session_id=session_id,
                modifications_applied=serializable_mods,
                updated_status=current_state.status,
                changes_summary=changes_summary
            )
        
    except Exception as e:
        logger.error(f"Error modifying ROM estimates: {str(e)}")
        return ModifyROMResponse(
            success=False,
            message="Failed to modify ROM estimates",
            session_id=session_id,
            error=str(e)
        )


@rom_router.get("/sessions")
async def get_completed_sessions():
    """
    Get top 100 most recent completed ROM sessions (status == 'final_summary_generated')
    Returns a list of dicts: session_id, updated_at, created_at, project_title
    """
    try:
        # Access MongoDB collection directly through the ROM workflow's checkpoint saver
        checkpoint_saver = rom_workflow.checkpointer
        
        if not hasattr(checkpoint_saver, 'collection'):
            logger.error("Checkpoint saver does not have MongoDB collection access")
            return []
        
        # Query MongoDB collection directly for completed sessions
        collection = checkpoint_saver.collection
        
        # Simple find query - sort by created_at instead of nested updated_at
        documents = collection.find(
            {"checkpoint_data.state.status": "final_summary_generated"}
        ).sort("created_at", -1).limit(100)
        
        result = []
        
        for doc in documents:
            try:
                state = doc.get("checkpoint_data", {}).get("state", {})
                if state:
                    result.append({
                        "session_id": state.get("session_id"),
                        "updated_at": state.get("updated_at"),
                        "created_at": state.get("created_at"),
                        "project_title": state.get("input_data", {}).get("project_title") if state.get("input_data") else None
                    })
            except Exception as doc_error:
                logger.warning(f"Error processing document: {doc_error}")
                continue
        
        logger.info(f"Found {len(result)} completed sessions")
        return result
        
    except Exception as e:
        logger.error(f"Error getting completed sessions: {e}")
        import traceback
        traceback.print_exc()
        return []
@rom_router.get("/session/{session_id}")
async def get_session_state(session_id: str):
    """
    Get the current state of a workflow session - simple view.
    UPDATED 2026-04-10: robust error detection with full trace logging.
    """
    print(f"\n{'='*60}")
    print(f"[SESSION_ENDPOINT] ENTERED for session={session_id}")
    print(f"[SESSION_ENDPOINT] _is_error_state function id: {id(_is_error_state)}")
    print(f"[SESSION_ENDPOINT] File: {__file__}")
    print(f"{'='*60}")
    try:
        # Get workflow state from ROM workflow
        workflow_state = await rom_workflow.get_state(session_id)
        
        # ── DETAILED TRACE LOGGING ──
        print(f"[SESSION_TRACE] workflow_state is None? {workflow_state is None}")
        if workflow_state:
            print(f"[SESSION_TRACE] workflow_state.status = {workflow_state.status!r}")
            print(f"[SESSION_TRACE] type(workflow_state.status) = {type(workflow_state.status)}")
            print(f"[SESSION_TRACE] workflow_state.status == ProcessingStatus.ERROR => {workflow_state.status == ProcessingStatus.ERROR}")
            print(f"[SESSION_TRACE] str(workflow_state.status) = {str(workflow_state.status)!r}")
            print(f"[SESSION_TRACE] getattr(status, 'value', None) = {getattr(workflow_state.status, 'value', None)!r}")
            print(f"[SESSION_TRACE] workflow_state.error_message is truthy? {bool(workflow_state.error_message)}")
            if workflow_state.error_message:
                print(f"[SESSION_TRACE] error_message (first 100 chars): {str(workflow_state.error_message)[:100]!r}")
            print(f"[SESSION_TRACE] _is_error_state(workflow_state) = {_is_error_state(workflow_state)}")
        
        if not workflow_state:
            return {
                "success": False,
                "session_id": session_id,
                "error": "Session not found"
            }
        
        # Return the entire workflow state as it appears in the database
        try:
            # Convert the workflow state to dict
            workflow_dict = workflow_state.dict()
            
            # Convert UUIDs and datetime objects to strings for JSON serialization
            def convert_for_json(obj):
                from enum import Enum as _Enum
                if isinstance(obj, dict):
                    for key, value in list(obj.items()):
                        if isinstance(value, uuid.UUID):
                            obj[key] = str(value)
                        elif isinstance(value, datetime):
                            obj[key] = value.isoformat()
                        elif isinstance(value, _Enum):
                            obj[key] = value.value
                        elif isinstance(value, dict):
                            convert_for_json(value)
                        elif isinstance(value, list):
                            for i, item in enumerate(value):
                                if isinstance(item, dict):
                                    convert_for_json(item)
                                elif isinstance(item, uuid.UUID):
                                    value[i] = str(item)
                                elif isinstance(item, datetime):
                                    value[i] = item.isoformat()
                                elif isinstance(item, _Enum):
                                    value[i] = item.value
                return obj
            
            workflow_dict = convert_for_json(workflow_dict)
            
            # Pre-screen extracted details when available
            extraction_quality = None
            extracted = workflow_dict.get("extracted_details")
            if extracted and isinstance(extracted, dict):
                try:
                    extraction_quality = prescreen_extracted_details(extracted)
                except Exception as pse:
                    logger.warning(f"[PRESCREEN] Failed: {pse}")

            # ════════════════════════════════════════════════════════
            # Error detection: ONLY based on status.
            # error_message = fatal error  (status == ERROR)
            # warning_message = non-fatal advisory (status = DETAILS_EXTRACTED etc.)
            # ════════════════════════════════════════════════════════
            dict_status = str(workflow_dict.get("status", "")).strip().lower()
            is_error = (dict_status == "error") or _is_error_state(workflow_state)
            final_success = not is_error

            fatal_err_msg   = workflow_dict.get("error_message") or (workflow_state.error_message if workflow_state.error_message else None)
            warning_msg     = workflow_dict.get("warning_message") or (getattr(workflow_state, "warning_message", None))

            # If status is error but error_message is missing, synthesise one
            if is_error and not fatal_err_msg:
                fatal_err_msg = "Workflow is in error state."

            print(f"[SESSION_FINAL] dict_status={dict_status!r} is_error={is_error} final_success={final_success}")

            response = {
                "success": final_success,
                "session_id": session_id,
                "workflow_state": workflow_dict,
                "extraction_quality": extraction_quality,
                "error_message": str(fatal_err_msg) if (is_error and fatal_err_msg) else None,
                "warning_message": str(warning_msg) if (not is_error and warning_msg) else None,
            }

            # Hard safeguard: if the dict we're returning says status=error, force success=False
            resp_status = str((response.get("workflow_state") or {}).get("status", "")).strip().lower()
            if resp_status == "error" and response["success"] is True:
                response["success"] = False
                print(f"[SESSION_SAFEGUARD] Forced success=False — workflow_state.status is 'error'")

            print(f"[SESSION_RETURN] success={response['success']} warning={bool(warning_msg)}")
            return response
            
        except Exception as convert_error:
            logger.error(f"Error converting workflow state to JSON: {convert_error}")
            import traceback
            traceback.print_exc()
            return {
                "success": False,
                "session_id": session_id,
                "error": f"Error converting workflow state: {str(convert_error)}"
            }
        
    except Exception as e:
        logger.error(f"Error getting session state: {str(e)}")
        import traceback
        traceback.print_exc()
        return {
            "success": False,
            "session_id": session_id,
            "error": str(e)
        }


# ==================== ROM EDIT API ====================
# Request/Response models for ROM editing

class ExtractedDetailsEdit(BaseModel):
    """Model for editing extracted details"""
    overview: Optional[str] = None
    overview_details: Optional[dict] = None
    scope: Optional[dict] = None
    assumptions: Optional[List[str]] = None
    issues_and_risks: Optional[List[str]] = None
    vendors: Optional[List[str]] = None
    markets: Optional[List[str]] = None
    it_teams: Optional[List[str]] = None
    application_teams: Optional[List[str]] = None
    deployment_model: Optional[str] = None
    confidence_level: Optional[str] = None


class DetailedROMItemEdit(BaseModel):
    """Model for a detailed ROM item"""
    s_no: str
    application_team: str
    high_level_rom_k: str  # Format: "$200"
    estimating_assumptions: str


class DetailedROMEdit(BaseModel):
    """Model for editing detailed ROM - items only, total_cost is auto-calculated"""
    items: List[DetailedROMItemEdit]


class SummaryROMEdit(BaseModel):
    """Model for editing summary ROM - rom_confidence_level is auto-calculated from detailed ROM"""
    name: Optional[str] = None
    executive_summary: Optional[str] = None


class ROMEditRequest(BaseModel):
    """Request model for editing ROM data"""
    extracted_details: Optional[ExtractedDetailsEdit] = Field(None, description="Updates to extracted details")
    detailed_rom: Optional[DetailedROMEdit] = Field(None, description="Updates to detailed ROM items (total_cost auto-calculated)")
    summary_rom: Optional[SummaryROMEdit] = Field(None, description="Updates to summary ROM (rom_confidence_level auto-calculated)")


class ROMEditResponse(BaseModel):
    """Response model for ROM edit"""
    success: bool
    message: str
    session_id: str
    updated_status: Optional[ProcessingStatus] = None
    recalculated_total_cost: Optional[str] = None
    changes_applied: Optional[dict] = None
    error: Optional[str] = None


def _parse_cost_string(cost_str: str) -> float:
    """
    Parse cost string to float
    Examples: "$200" -> 200.0, "$1,100,000" -> 1100000.0
    """
    if not cost_str:
        return 0.0
    
    # Remove $, commas, and 'K'/'k' suffix
    clean_str = cost_str.replace("$", "").replace(",", "").strip()
    
    # Handle K suffix (thousands)
    if clean_str.upper().endswith('K'):
        clean_str = clean_str[:-1].strip()
        return float(clean_str) * 1000
    
    return float(clean_str)


def _format_cost_string(cost_value: float) -> str:
    """
    Format float to cost string with commas
    Example: 1100000.0 -> "$1,100,000"
    """
    return f"${int(cost_value):,}"


def _recalculate_total_cost(items: List[dict]) -> str:
    """
    Recalculate total cost from detailed ROM items
    """
    total = 0.0
    for item in items:
        cost_str = item.get("high_level_rom_k", "$0")
        total += _parse_cost_string(cost_str)
    
    return _format_cost_string(total)


@rom_router.put("/rom-edit/{session_id}", response_model=ROMEditResponse)
async def edit_rom(session_id: str, edit_request: ROMEditRequest):
    """
    Edit ROM data: extracted_details, detailed_rom, and summary_rom
    
    Features:
    - Update any field in extracted_details
    - Add/remove/modify items in detailed_rom
    - Auto-calculate total_cost when detailed_rom items change
    - Auto-sync rom_confidence_level in summary_rom with detailed_rom total_cost
    - Update summary_rom text fields (name, executive_summary)
    
    Important:
    - User CANNOT directly edit total_cost or rom_confidence_level
    - These are automatically calculated from detailed_rom items
    """
    try:
        logger.info(f"Editing ROM for session: {session_id}")
        
        # Get current state
        current_state = await rom_workflow.get_state(session_id)
        
        if not current_state:
            return ROMEditResponse(
                success=False,
                message="Session not found",
                session_id=session_id,
                error="The specified session does not exist"
            )
        
        # Check if session has completed ROM (must be in final state)
        valid_states = [
            ProcessingStatus.FINAL_SUMMARY_GENERATED,
            ProcessingStatus.COMPLETED
        ]
        
        if current_state.status not in valid_states:
            return ROMEditResponse(
                success=False,
                message="ROM must be completed before editing",
                session_id=session_id,
                error=f"Cannot edit ROM in current state: {current_state.status}. ROM must be completed first."
            )
        
        print(f"\n=== ROM EDIT ===")
        print(f"Session ID: {session_id}")
        print(f"Project: {current_state.input_data.project_title}")
        print(f"Current Status: {current_state.status}")
        
        changes_applied = {}
        recalculated_total_cost = None
        
        # Import schema models
        from .schema import ExtractedDetails, DetailedROM, DetailedROMItem, SummaryROM
        
        # 1. Update Extracted Details
        if edit_request.extracted_details:
            print(f"Updating extracted_details...")
            
            if not current_state.extracted_details:
                return ROMEditResponse(
                    success=False,
                    message="No extracted details found to edit",
                    session_id=session_id,
                    error="Current state does not have extracted_details"
                )
            
            # Get current details as dict
            current_details_dict = current_state.extracted_details.dict()
            
            # Apply updates (only update fields that are provided)
            updates = edit_request.extracted_details.dict(exclude_none=True)
            current_details_dict.update(updates)
            
            # Update state with new extracted details
            current_state.extracted_details = ExtractedDetails(**current_details_dict)
            changes_applied["extracted_details"] = list(updates.keys())
            print(f"Updated fields: {list(updates.keys())}")
        
        # 2. Update Detailed ROM (with auto-calculation of total_cost)
        if edit_request.detailed_rom:
            print(f"Updating detailed_rom...")
            
            # Convert items to dict list
            new_items = [item.dict() for item in edit_request.detailed_rom.items]
            
            print(f"New item count: {len(new_items)}")
            
            # IMPORTANT: Recalculate total_cost from items
            recalculated_total_cost = _recalculate_total_cost(new_items)
            print(f"Recalculated total_cost: {recalculated_total_cost}")
            
            # Create new DetailedROM with recalculated total
            detailed_rom_dict = {
                "items": new_items,
                "total_cost": recalculated_total_cost
            }
            
            current_state.detailed_rom = DetailedROM(**detailed_rom_dict)
            changes_applied["detailed_rom"] = {
                "items_count": len(new_items),
                "total_cost": recalculated_total_cost
            }
            
            # CRITICAL: Auto-sync summary_rom.rom_confidence_level with detailed_rom.total_cost
            if current_state.summary_rom:
                print(f"Auto-syncing summary_rom.rom_confidence_level with total_cost...")
                summary_dict = current_state.summary_rom.dict()
                summary_dict["rom_confidence_level"] = recalculated_total_cost
                current_state.summary_rom = SummaryROM(**summary_dict)
                print(f"Synced rom_confidence_level: {recalculated_total_cost}")
        
        # 3. Update Summary ROM (text fields only, rom_confidence_level is auto-synced)
        if edit_request.summary_rom:
            print(f"Updating summary_rom text fields...")
            
            if not current_state.summary_rom:
                return ROMEditResponse(
                    success=False,
                    message="No summary ROM found to edit",
                    session_id=session_id,
                    error="Current state does not have summary_rom"
                )
            
            # Get current summary as dict
            current_summary_dict = current_state.summary_rom.dict()
            
            # Apply updates (only update provided text fields)
            updates = edit_request.summary_rom.dict(exclude_none=True)
            current_summary_dict.update(updates)
            
            # Update state with new summary ROM
            current_state.summary_rom = SummaryROM(**current_summary_dict)
            changes_applied["summary_rom"] = list(updates.keys())
            print(f"Updated fields: {list(updates.keys())}")
        
        # Update metadata
        current_state.updated_at = datetime.now()
        current_state.review_iteration += 1
        
        # Save the updated state
        save_success = await rom_workflow.save_checkpoint(session_id, current_state)
        
        if not save_success:
            logger.error(f"Failed to save edited state for session {session_id}")
            return ROMEditResponse(
                success=False,
                message="Failed to save changes",
                session_id=session_id,
                error="Database save operation failed"
            )
        
        print(f"Changes applied: {changes_applied}")
        print(f"State saved successfully")
        print(f"=== END ROM EDIT ===\n")
        
        return ROMEditResponse(
            success=True,
            message="ROM edited successfully",
            session_id=session_id,
            updated_status=current_state.status,
            recalculated_total_cost=recalculated_total_cost,
            changes_applied=changes_applied
        )
        
    except Exception as e:
        logger.error(f"Error editing ROM: {str(e)}")
        import traceback
        traceback.print_exc()
        return ROMEditResponse(
            success=False,
            message="Failed to edit ROM",
            session_id=session_id,
            error=str(e)
        )

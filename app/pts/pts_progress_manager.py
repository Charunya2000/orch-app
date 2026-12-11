"""
PTS Progress Manager - MongoDB-based progress tracking system
Provides real-time progress updates for long-running analysis workflows
"""

import logging
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional
from pymongo import MongoClient, ASCENDING, DESCENDING
from pymongo.errors import PyMongoError
from app.config import Config

logger = logging.getLogger(__name__)
global_config = Config()

# MongoDB connection
_mongo_client: Optional[MongoClient] = None
_progress_collection = None

# Stage definitions - centralized list of all workflow stages
WORKFLOW_STAGES = [
    "Initializing",
    "Loading SLA Configuration", 
    "Validating Uploaded Files",
    "Analyzing LoadRunner Data",
    "Generating LoadRunner Summary",
    "Analyzing Dynatrace Data",
    "Generating Dynatrace Summary",
    "Analyzing Azure Insights",
    "Generating Azure Summary",
    "Analyzing HTTP Errors",
    "Generating HTTP Error Summary",
    "Generating Recommendations",
    "Creating HTML Report",
    "Uploading Report to Blob Storage",
    "Finalizing"
]

# Average duration for each stage (in seconds) - will be updated with actual data
DEFAULT_STAGE_DURATIONS = {
    "Initializing": 10,
    "Loading SLA Configuration": 10,
    "Validating Uploaded Files": 30,
    "Analyzing LoadRunner Data": 10,
    "Generating LoadRunner Summary": 10,
    "Analyzing Dynatrace Data": 10,
    "Generating Dynatrace Summary": 10,
    "Analyzing Azure Insights": 10,
    "Generating Azure Summary": 10,
    "Analyzing HTTP Errors": 10,
    "Generating HTTP Error Summary": 10,
    "Generating Recommendations": 10,
    "Creating HTML Report": 10,
    "Uploading Report to Blob Storage": 10,
    "Finalizing": 10
}


def get_progress_collection():
    """Get or initialize MongoDB progress collection"""
    global _mongo_client, _progress_collection
    
    if _progress_collection is None:
        try:
            mongo_conn_str = global_config.AZURE_COSMOS_STRING
            if not mongo_conn_str:
                logger.error("MongoDB connection string not configured")
                raise ValueError("MongoDB connection string not found in configuration")
            
            _mongo_client = MongoClient(mongo_conn_str, serverSelectionTimeoutMS=5000)
            db = _mongo_client["pts_database"]
            _progress_collection = db["pts_progress"]
            
            # Create indexes
            _ensure_indexes()
            
            logger.info("Progress collection initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize progress collection: {e}")
            raise
    
    return _progress_collection

def _ensure_indexes():
    """Create necessary indexes for progress collection"""
    try:
        collection = _progress_collection
        # Always drop old unique index on session_id if it exists
        try:
            collection.drop_index("idx_session_id")
            logger.info("Dropped old unique index idx_session_id")
        except Exception:
            logger.info("No old idx_session_id index to drop")
        # Compound unique index on session_id + progress_id
        collection.create_index([
            ("session_id", ASCENDING),
            ("progress_id", ASCENDING)
        ], unique=True, name="idx_session_progress")
        logger.info("Created compound unique index idx_session_progress (session_id + progress_id)")
        # Compound index for status queries and cleanup
        collection.create_index(
            [("status", ASCENDING), ("updated_at", DESCENDING)],
            name="idx_status_updated"
        )
        # TTL index for automatic deletion after 24 hours
        collection.create_index(
            [("ttl_expire_at", ASCENDING)],
            expireAfterSeconds=0,
            name="idx_ttl_expire"
        )
        # Index for analytics queries
        collection.create_index([("started_at", DESCENDING)], name="idx_started_at")
        logger.info("Progress collection indexes created successfully")
    except Exception as e:
        logger.warning(f"Failed to create indexes (may already exist): {e}")



def initialize_progress(session_id: str, metadata: Dict[str, Any] = None, progress_id: Optional[str] = None) -> Dict[str, Any]:
    logger.info(f"PROGRESS_MANAGER: Creating progress doc for session_id={session_id}, progress_id={progress_id}")
    """
    Initialize progress tracking for a new analysis session

    Args:
        session_id: Unique session identifier
        metadata: Optional metadata about the request (files, region, environment, etc.)

    Returns:
        Progress document
    """
    try:
        collection = get_progress_collection()

        # Delete all previous progress docs for this session_id
        collection.delete_many({"session_id": session_id})

        now = datetime.utcnow()
        expire_at = now + timedelta(hours=24)

        progress_doc = {
            "session_id": session_id,
            "progress_id": progress_id,
            "status": "in_progress",

            # Progress tracking
            "current_stage_index": 0,
            "current_stage_name": WORKFLOW_STAGES[0],
            "total_stages": len(WORKFLOW_STAGES),
            "progress_percent": 0,

            # Timing
            "started_at": now,
            "updated_at": now,
            "completed_at": None,
            "elapsed_seconds": 0,
            "estimated_remaining_seconds": sum(DEFAULT_STAGE_DURATIONS.values()),

            # Stage history
            "stage_history": [{
                "stage_name": WORKFLOW_STAGES[0],
                "started_at": now,
                "completed_at": None,
                "duration_seconds": None,
                "status": "in_progress"
            }],

            # Details
            "stage_details": "Initializing workflow",

            # Error handling
            "error_message": None,
            "error_stack": None,
            "retry_count": 0,

            # Metadata
            "request_metadata": metadata or {},

            # Results
            "result_blob_url": None,
            "report_blob_url": None,

            # Housekeeping
            "ttl_expire_at": expire_at
        }

        collection.insert_one(progress_doc)
        logger.info(f"Initialized progress tracking for session {session_id}")

        return progress_doc

    except PyMongoError as e:
        logger.error(f"MongoDB error initializing progress for {session_id}: {e}")
        raise
    except Exception as e:
        logger.error(f"Error initializing progress for {session_id}: {e}")
        raise


def update_progress(session_id: str, stage_name: str, details: Optional[str] = None) -> Dict[str, Any]:
    """
    Update progress to a new stage
    
    Args:
        session_id: Session identifier
        stage_name: Name of the stage being started
        details: Optional details about the stage
        
    Returns:
        Updated progress document
    """
    try:
        collection = get_progress_collection()
        
        # Get current progress
        current = collection.find_one({"session_id": session_id})
        if not current:
            logger.warning(f"Progress document not found for session {session_id}, skipping update_progress")
            return {}
        
        # Find stage index
        try:
            new_stage_index = WORKFLOW_STAGES.index(stage_name)
        except ValueError:
            logger.warning(f"Unknown stage name: {stage_name}, using current index")
            new_stage_index = current["current_stage_index"]
        
        now = datetime.utcnow()
        elapsed_seconds = int((now - current["started_at"]).total_seconds())
        
        # Calculate progress percentage
        progress_percent = int((new_stage_index / len(WORKFLOW_STAGES)) * 100)
        
        # Update stage history - complete previous stage if moving to new one
        stage_history = current["stage_history"]
        if len(stage_history) > 0 and stage_history[-1]["completed_at"] is None:
            last_stage = stage_history[-1]
            last_stage["completed_at"] = now
            last_stage["duration_seconds"] = int((now - last_stage["started_at"]).total_seconds())
            last_stage["status"] = "completed"
        
        # Add new stage if it's different from current
        if new_stage_index > current["current_stage_index"]:
            stage_history.append({
                "stage_name": stage_name,
                "started_at": now,
                "completed_at": None,
                "duration_seconds": None,
                "status": "in_progress"
            })
        
        # Calculate estimated remaining time
        estimated_remaining = _calculate_estimated_remaining(new_stage_index, stage_history)
        
        # Update document
        update_data = {
            "$set": {
                "current_stage_index": new_stage_index,
                "current_stage_name": stage_name,
                "progress_percent": progress_percent,
                "updated_at": now,
                "elapsed_seconds": elapsed_seconds,
                "estimated_remaining_seconds": estimated_remaining,
                "stage_history": stage_history,
                "stage_details": details or f"Processing {stage_name}"
            }
        }
        
        result = collection.find_one_and_update(
            {"session_id": session_id},
            update_data,
            return_document=True
        )
        
        logger.info(f"Updated progress for {session_id}: {stage_name} ({progress_percent}%)")
        
        return result
        
    except PyMongoError as e:
        logger.error(f"MongoDB error updating progress for {session_id}: {e}")
        raise
    except Exception as e:
        logger.error(f"Error updating progress for {session_id}: {e}")
        raise


def complete_progress(session_id: str, result_urls: Dict[str, str] = None) -> Dict[str, Any]:
    """
    Mark progress as completed
    
    Args:
        session_id: Session identifier
        result_urls: Optional dict with result_blob_url and report_blob_url
        
    Returns:
        Final progress document
    """
    try:
        collection = get_progress_collection()
        
        # Get current progress
        logger.info(f"Looking up progress document for session {session_id}")
        current = collection.find_one({"session_id": session_id})
        if not current:
            logger.warning(f"Progress document not found for session {session_id}, skipping completion")
            return {"status": "not_found", "session_id": session_id}
        
        logger.info(f"Found progress document, current status: {current.get('status')}")
        now = datetime.utcnow()
        elapsed_seconds = int((now - current["started_at"]).total_seconds())
        
        # Complete last stage in history
        stage_history = current["stage_history"]
        if len(stage_history) > 0 and stage_history[-1]["completed_at"] is None:
            last_stage = stage_history[-1]
            last_stage["completed_at"] = now
            last_stage["duration_seconds"] = int((now - last_stage["started_at"]).total_seconds())
            last_stage["status"] = "completed"
        
        # Update document
        update_data = {
            "$set": {
                "status": "completed",
                "current_stage_index": len(WORKFLOW_STAGES) - 1,
                "current_stage_name": "Completed",
                "progress_percent": 100,
                "completed_at": now,
                "updated_at": now,
                "elapsed_seconds": elapsed_seconds,
                "estimated_remaining_seconds": 0,
                "stage_history": stage_history,
                "stage_details": "Analysis completed successfully"
            }
        }
        
        # Add result URLs if provided
        if result_urls:
            logger.info(f"Adding result URLs to progress document: {list(result_urls.keys())}")
            if "result_blob_url" in result_urls:
                update_data["$set"]["result_blob_url"] = result_urls["result_blob_url"]
            if "report_blob_url" in result_urls:
                update_data["$set"]["report_blob_url"] = result_urls["report_blob_url"]
        
        logger.info(f"Executing MongoDB update for session {session_id}")
        result = collection.find_one_and_update(
            {"session_id": session_id},
            update_data,
            return_document=True
        )
        logger.info(f"MongoDB update completed for session {session_id}")
        
        logger.info(f"Successfully marked progress as completed for {session_id} (total time: {elapsed_seconds}s)")
        
        # Update stage statistics for future estimations (non-blocking, can fail)
        try:
            _update_stage_statistics(stage_history)
        except Exception as stats_err:
            logger.warning(f"Failed to update stage statistics: {stats_err}")
        
        return result
        
    except Exception as e:
        logger.error(f"Error completing progress for {session_id}: {e}", exc_info=True)
        # Don't raise - just log and return None to avoid blocking workflow
        return None
    except PyMongoError as e:
        logger.error(f"MongoDB error completing progress for {session_id}: {e}")
        raise
    except Exception as e:
        logger.error(f"Error completing progress for {session_id}: {e}")
        raise


def fail_progress(session_id: str, error_message: str, stack_trace: Optional[str] = None) -> Dict[str, Any]:
    """
    Mark progress as failed
    
    Args:
        session_id: Session identifier
        error_message: Error message
        stack_trace: Optional full stack trace
        
    Returns:
        Final progress document
    """
    try:
        collection = get_progress_collection()
        
        # Get current progress
        current = collection.find_one({"session_id": session_id})
        if not current:
            logger.error(f"Progress document not found for session {session_id}")
            # Create a minimal failed document if not found
            now = datetime.utcnow()
            fail_doc = {
                "session_id": session_id,
                "status": "failed",
                "error_message": error_message,
                "error_stack": stack_trace,
                "completed_at": now,
                "updated_at": now
            }
            collection.insert_one(fail_doc)
            return fail_doc
        
        now = datetime.utcnow()
        elapsed_seconds = int((now - current["started_at"]).total_seconds())
        
        # Complete last stage in history as failed
        stage_history = current.get("stage_history", [])
        if len(stage_history) > 0 and stage_history[-1].get("completed_at") is None:
            last_stage = stage_history[-1]
            last_stage["completed_at"] = now
            last_stage["duration_seconds"] = int((now - last_stage["started_at"]).total_seconds())
            last_stage["status"] = "failed"
        
        # Update document
        update_data = {
            "$set": {
                "status": "failed",
                "completed_at": now,
                "updated_at": now,
                "elapsed_seconds": elapsed_seconds,
                "estimated_remaining_seconds": 0,
                "error_message": error_message,
                "error_stack": stack_trace,
                "stage_history": stage_history,
                "stage_details": f"Failed: {error_message}"
            },
            "$inc": {
                "retry_count": 1
            }
        }
        
        result = collection.find_one_and_update(
            {"session_id": session_id},
            update_data,
            return_document=True
        )
        
        logger.error(f"Marked progress as failed for {session_id}: {error_message}")
        
        return result
        
    except PyMongoError as e:
        logger.error(f"MongoDB error failing progress for {session_id}: {e}")
        raise
    except Exception as e:
        logger.error(f"Error failing progress for {session_id}: {e}")
        raise


def get_progress(session_id: str, progress_id: str = None) -> Optional[Dict[str, Any]]:
    """
    Get current progress for a session (optionally by progress_id)
    
    Args:
        session_id: Session identifier
        progress_id: Unique progress identifier (optional)
    Returns:
        Progress document or None if not found
    """
    try:
        collection = get_progress_collection()
        query = {"session_id": session_id}
        if progress_id:
            query["progress_id"] = progress_id
        progress = collection.find_one(query, {"_id": 0})
        
        if progress:
            # Calculate current elapsed time if still in progress
            if progress["status"] == "in_progress":
                now = datetime.utcnow()
                progress["elapsed_seconds"] = int((now - progress["started_at"]).total_seconds())
        
        return progress
        
    except PyMongoError as e:
        logger.error(f"MongoDB error getting progress for {session_id}: {e}")
        return None
    except Exception as e:
        logger.error(f"Error getting progress for {session_id}: {e}")
        return None


def cancel_progress(session_id: str, reason: str = "User cancelled") -> Dict[str, Any]:
    """
    Mark progress as cancelled
    
    Args:
        session_id: Session identifier
        reason: Cancellation reason
        
    Returns:
        Updated progress document
    """
    try:
        collection = get_progress_collection()
        
        now = datetime.utcnow()
        
        update_data = {
            "$set": {
                "status": "cancelled",
                "completed_at": now,
                "updated_at": now,
                "estimated_remaining_seconds": 0,
                "error_message": reason,
                "stage_details": f"Cancelled: {reason}"
            }
        }
        
        result = collection.find_one_and_update(
            {"session_id": session_id},
            update_data,
            return_document=True
        )
        
        logger.info(f"Cancelled progress for {session_id}: {reason}")
        
        return result
        
    except PyMongoError as e:
        logger.error(f"MongoDB error cancelling progress for {session_id}: {e}")
        raise
    except Exception as e:
        logger.error(f"Error cancelling progress for {session_id}: {e}")
        raise


def cleanup_old_progress(hours: int = 24) -> int:
    """
    Clean up old progress documents
    
    Args:
        hours: Delete progress older than this many hours
        
    Returns:
        Number of documents deleted
    """
    try:
        collection = get_progress_collection()
        
        cutoff_time = datetime.utcnow() - timedelta(hours=hours)
        
        result = collection.delete_many({
            "completed_at": {"$lt": cutoff_time},
            "status": {"$in": ["completed", "failed", "cancelled"]}
        })
        
        count = result.deleted_count
        logger.info(f"Cleaned up {count} old progress documents (older than {hours} hours)")
        
        return count
        
    except PyMongoError as e:
        logger.error(f"MongoDB error cleaning up progress: {e}")
        return 0
    except Exception as e:
        logger.error(f"Error cleaning up progress: {e}")
        return 0


def _calculate_estimated_remaining(current_stage_index: int, stage_history: List[Dict]) -> int:
    """
    Calculate estimated remaining time based on stage history and averages
    
    Args:
        current_stage_index: Current stage index
        stage_history: List of completed stages with durations
        
    Returns:
        Estimated remaining seconds
    """
    try:
        # Calculate time for remaining stages using defaults
        remaining_stages = WORKFLOW_STAGES[current_stage_index + 1:]
        estimated_remaining = sum(DEFAULT_STAGE_DURATIONS.get(stage, 30) for stage in remaining_stages)
        
        # Add time remaining for current stage if applicable
        if stage_history and stage_history[-1]["completed_at"] is None:
            current_stage_name = stage_history[-1]["stage_name"]
            current_stage_elapsed = int((datetime.utcnow() - stage_history[-1]["started_at"]).total_seconds())
            stage_expected = DEFAULT_STAGE_DURATIONS.get(current_stage_name, 30)
            stage_remaining = max(0, stage_expected - current_stage_elapsed)
            estimated_remaining += stage_remaining
        
        return max(0, estimated_remaining)
        
    except Exception as e:
        logger.warning(f"Error calculating estimated remaining time: {e}")
        return 60  # Default 1 minute


def _update_stage_statistics(stage_history: List[Dict]) -> None:
    """
    Update stage statistics for better future estimations
    
    Args:
        stage_history: Completed stage history with actual durations
    """
    try:
        # This would update a separate collection with statistics
        # For now, just log the information
        for stage in stage_history:
            if stage.get("duration_seconds") is not None:
                logger.debug(f"Stage {stage['stage_name']} took {stage['duration_seconds']}s")
    except Exception as e:
        logger.warning(f"Error updating stage statistics: {e}")


def get_active_sessions() -> List[Dict[str, Any]]:
    """
    Get all active (in_progress) sessions
    
    Returns:
        List of active session progress documents
    """
    try:
        collection = get_progress_collection()
        return list(collection.find({"status": "in_progress"}, {"_id": 0}))
    except Exception as e:
        logger.error(f"Error getting active sessions: {e}")
        return []


def mark_abandoned_sessions_as_failed() -> int:
    """
    Mark sessions that have been in_progress for too long as failed
    (Useful for server restart recovery)
    
    Returns:
        Number of sessions marked as failed
    """
    try:
        collection = get_progress_collection()
        
        # Mark sessions older than 15 minutes as failed
        cutoff_time = datetime.utcnow() - timedelta(minutes=15)
        
        result = collection.update_many(
            {
                "status": "in_progress",
                "updated_at": {"$lt": cutoff_time}
            },
            {
                "$set": {
                    "status": "failed",
                    "error_message": "Analysis timeout or server restart",
                    "completed_at": datetime.utcnow(),
                    "updated_at": datetime.utcnow()
                }
            }
        )
        
        count = result.modified_count
        if count > 0:
            logger.warning(f"Marked {count} abandoned sessions as failed")
        
        return count
        
    except Exception as e:
        logger.error(f"Error marking abandoned sessions: {e}")
        return 0

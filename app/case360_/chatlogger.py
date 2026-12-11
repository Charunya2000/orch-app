import logging
import sys
import certifi
import re
import io
import pandas as pd  
import uuid
from datetime import datetime
from pytz import timezone, utc
from typing import Optional, List, Dict, Tuple
from pydantic import BaseModel, Field
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pymongo import MongoClient, DESCENDING
from docx import Document as DocxDocument
from docx.shared import Pt, Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
from app.case360_._blob_helpers import save_to_blob, load_from_blob

from app.config import Config

global_config = Config()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr
)

chat_logger_router = APIRouter()


# ── Pydantic Models ──

class PromptResponseEntry(BaseModel):
    prompt_type: str = Field(..., description="Intent/type of the prompt")
    prompt: str = Field(..., description="User query/prompt text")
    response: str = Field(..., description="System-generated response text")


class SessionInitEntry(BaseModel):
    mrn: str = Field(..., description="Member MRN")
    user_id: str = Field(..., description="NUID of the case worker")
    smart_note_id: str = Field(..., description="Smart note identifier")
    smart_note_create_dt: str = Field(..., description="Smart note creation date (YYYY-MM-DD)")
    lookup_response: str = Field("", description="Initial member lookup/eligibility response")


class ChatLogResponse(BaseModel):
    status: str
    message: str


class BackgroundJobMessage(BaseModel):
    content: str
    timestamp: str


class BackgroundJobEntry(BaseModel):
    type: str = "BackgroundJob"
    id: str
    jobType: str
    assistantName: str = ""
    parentId: str = ""
    status: str
    messages: List[BackgroundJobMessage] = Field(default_factory=list)
    createdAt: str
    updatedAt: str
    createdBy: str
    updatedBy: str
    app: str = "SmartNotes"


def _resolve_mrn_region(user_id: str, smart_note_id: str) -> tuple:
    """Resolve MRN and region_code from the blob cache for the current session."""
    try:
        cached = load_from_blob(user_id=user_id, smart_note_id=smart_note_id, blob_prefix="case360_smartnote_memory/member_mrn_region")
        if cached and isinstance(cached, dict):
            return cached.get("rmrn", ""), cached.get("region_code", "")
    except Exception:
        pass
    return "", ""


class RequirementResponse(BaseModel):
    response: Optional[str] = None


# ── MongoDB Connection ──

_client = None
_collection = None
_epds_collection = None
_background_collection = None
_background_collections: Dict[Tuple[str, str], object] = {}

CHAT_LOG_DB_NAME = "case360_chat_logs"
CHAT_LOG_COLLECTION_NAME = "chat_history"
BACKGROUND_JOB_COLLECTION_NAME = "background_jobs"

# Blob prefix for storing the active member_lookup_id
_LOOKUP_ID_BLOB_PREFIX = "case360_smartnote_memory/active_member_lookup_id"


def _reset_collection():
    """Reset the cached collection reference. Call after dropping the collection."""
    global _client, _collection, _epds_collection, _background_collection, _background_collections
    _client = None
    _collection = None
    _epds_collection = None
    _background_collection = None
    _background_collections = {}
    logging.info("[CHAT LOGGER] MongoDB collection cache reset")


def _get_collection():
    global _client, _collection
    if _collection is not None:
        return _collection

    mongodb_uri = global_config.AZURE_COSMOS_STRING
    if not mongodb_uri:
        raise ValueError("MongoDB connection string (AZURE_COSMOS_STRING) not configured")

    is_local = "localhost" in mongodb_uri or "127.0.0.1" in mongodb_uri

    if is_local:
        _client = MongoClient(
            mongodb_uri,
            serverSelectionTimeoutMS=5000,
        )
    else:
        _client = MongoClient(
            mongodb_uri,
            tls=True,
            tlsCAFile=certifi.where(),
            serverSelectionTimeoutMS=20000,
            connectTimeoutMS=20000,
            socketTimeoutMS=20000,
        )

    _client.admin.command("ping")
    logging.info("MongoDB connection successful")

    db = _client[CHAT_LOG_DB_NAME]
    _collection = db[CHAT_LOG_COLLECTION_NAME]

    
    _collection.create_index([("uuid", DESCENDING)])
    _collection.create_index([("user_id", DESCENDING)])
    _collection.create_index([("smart_note_id", DESCENDING)])
    _collection.create_index([("smart_note_create_dt", DESCENDING)])
    _collection.create_index([("members.mrn", DESCENDING)])
    _collection.create_index([("members.member_lookup_id", DESCENDING)])
    _collection.create_index([("record_create_timestamp", DESCENDING)])
    _collection.create_index([("record_create_date", DESCENDING)])
    _collection.create_index([("last_activity_date", DESCENDING)])
    logging.info("[CHAT LOGGER] MongoDB chat_history collection initialized with indexes")
    
    return _collection


def _get_epds_collection():
    global _epds_collection
    if _epds_collection is None:
        _get_collection()
        collection = _client[CHAT_LOG_DB_NAME]["epds_chat_history"]
        collection.create_index(
            [(field, 1) for field in (
                "user_id", "smart_note_id", "exchange_subscriber_id", "policy_id", "exchange"
            )],
            unique=True,
        )
        for field in ("smart_note_id", "exchange_subscriber_id", "record_create_date",
                      "last_activity_date", "interactions.date"):
            collection.create_index([(field, DESCENDING)])
        _epds_collection = collection
    return _epds_collection


def log_epds_chat_entry(
    *, user_id: str, user_name: str, smart_note_id: str, session_id: str,
    smart_note_create_dt: str, exchange_subscriber_id: str, policy_id: str,
    exchange: str, coverage_year: list, intent: str, query_text: str,
    background_id: str, status: str = "COMPLETE",
) -> bool:
    try:
        now = datetime.now(timezone("America/Los_Angeles"))
        today = now.strftime("%Y-%m-%d")
        identity = {
            "user_id": user_id,
            "smart_note_id": smart_note_id,
            "exchange_subscriber_id": exchange_subscriber_id,
            "policy_id": policy_id,
            "exchange": exchange,
        }
        updates = {
            "last_updated": now.isoformat(),
            "last_activity_date": today,
        }
        if user_name:
            updates["user_name"] = user_name.strip()
        _get_epds_collection().update_one(
            identity,
            {
                "$setOnInsert": {
                    "smart_note_create_dt": smart_note_create_dt,
                    "record_create_date": today,
                    "record_create_timestamp": now.isoformat(),
                },
                "$set": updates,
                "$push": {"interactions": {
                    "session_id": session_id,
                    "background_id": background_id,
                    "coverage_year": coverage_year,
                    "intent": intent,
                    "query_text": query_text,
                    "status": status,
                    "date": today,
                    "timestamp": now.isoformat(),
                }},
            },
            upsert=True,
        )
        return True
    except Exception:
        logging.error("[EPDS LOGGER] Failed to log chat interaction", exc_info=True)
        return False


def _sanitize_team_name(team_name: str) -> str:
    """Sanitize teamName so it can be safely used in MongoDB database names."""
    raw = (team_name or "").strip()
    if not raw:
        return ""

    # MongoDB database names cannot include / \\ . " $ * < > : | ? or spaces.
    safe = re.sub(r'[\\/\."\$\*<>:\|\?\s]+', '-', raw)
    safe = re.sub(r'-+', '-', safe).strip('-')
    return safe


def _resolve_background_storage(team_name: str = "") -> Tuple[str, str]:
    """
    Resolve target DB/collection for background status logs.
    - With team_name: team-{teamName}-db / user_collection
    - Without team_name: existing defaults
    """
    safe_team = _sanitize_team_name(team_name)
    if safe_team:
        return f"team-{safe_team}-db", "user_collection"
    return CHAT_LOG_DB_NAME, BACKGROUND_JOB_COLLECTION_NAME


def _get_background_job_collection(team_name: str = ""):
    """Get target background collection using the same Mongo client/cache."""
    global _client, _background_collection, _background_collections

    target_db_name, target_collection_name = _resolve_background_storage(team_name)
    cache_key = (target_db_name, target_collection_name)

    if cache_key in _background_collections:
        return _background_collections[cache_key]

    # Preserve existing fast path for legacy/default background_jobs collection.
    if (
        not team_name
        and _background_collection is not None
        and cache_key == (CHAT_LOG_DB_NAME, BACKGROUND_JOB_COLLECTION_NAME)
    ):
        return _background_collection

    # Ensure client is initialized once via existing collection bootstrap
    _ = _get_collection()

    db = _client[target_db_name]
    collection = db[target_collection_name]

    # Use a regular (non-unique) index since the frontend creates the document.
    collection.create_index([("id", DESCENDING)])

    collection.create_index([("smart_note_id", DESCENDING)])
    collection.create_index([("user_id", DESCENDING)])
    collection.create_index([("updatedAt", DESCENDING)])
    collection.create_index([("type", DESCENDING)])

    _background_collections[cache_key] = collection
    if cache_key == (CHAT_LOG_DB_NAME, BACKGROUND_JOB_COLLECTION_NAME):
        _background_collection = collection

    logging.info(
        "[CHAT LOGGER] Background collection initialized | db=%s | collection=%s",
        target_db_name,
        target_collection_name,
    )
    return collection


def log_background_job_status(
    *,
    background_id: str,
    smart_note_id: str,
    user_id: str,
    created_by: str,
    status: str,
    message: str,
    assistant_name: str = "",
    team_name: str = "",
    parent_id: str = "",
    app: str = "SmartNotes",
) -> bool:
    """
    Update an existing BackgroundJob document with a new status and append a message.
    The document is created by the frontend before calling this endpoint.

    For all statuses (including COMPLETE and ERROR), the message is appended to
    the `messages` array. The frontend reads the final answer from the last entry
    in that array when status == COMPLETE or ERROR.
    """
    _STATUS_MAP = {
        "processing": "PROCESSING",
        "complete":   "COMPLETE",
        "completed":  "COMPLETE",
        "error":      "ERROR",
        "failed":     "ERROR",
        "canceled":   "CANCELED",
        "cancelled":  "CANCELED",
    }

    try:
        collection = _get_background_job_collection(team_name=team_name)
        now = datetime.now(utc)
        now_iso = now.isoformat()

        safe_message = (message or "").strip()
        normalized_status = _STATUS_MAP.get((status or "").strip().lower(), "PROCESSING")

        if not background_id:
            raise ValueError("background_id is required")

        update_doc: dict = {
            "$set": {
                "status": normalized_status,
                "updatedAt": now_iso,
            },
        }

        # Append message to the messages array for every status,
        # including COMPLETE and ERROR so the frontend can read the
        # final response from the last messages entry.
        if safe_message:
            update_doc["$push"] = {
                "messages": {
                    "content": safe_message,
                    "timestamp": now_iso,
                }
            }

        # Try matching on the custom string 'id' field first (frontend-assigned id).
        # Fall back to matching on MongoDB '_id' ObjectId in case the frontend passes
        # the raw ObjectId hex string as background_id.
        result = collection.update_one({"id": background_id}, update_doc)
        if result.matched_count == 0:
            try:
                from bson import ObjectId
                result = collection.update_one({"_id": ObjectId(background_id)}, update_doc)
            except Exception:
                pass  # invalid ObjectId format — fall through to not-found warning

        if result.matched_count == 0:
            logging.warning(
                "[CHAT LOGGER] Background job document not found — skipping update | background_id=%s",
                background_id,
            )
            return False

        logging.info(
            "[CHAT LOGGER] Background job updated | status=%s",
            normalized_status,
        )
        return True
    except Exception as e:
        logging.error(f"[CHAT LOGGER] Failed to log background job status: {e}", exc_info=True)
        return False


def _generate_lookup_id() -> str:
    """Generate a unique member_lookup_id."""
    return f"mlookup-{uuid.uuid4().hex[:12]}"


def _get_active_lookup_id(user_id: str, smart_note_id: str) -> tuple:
    """
    Retrieve the active member_lookup_id and associated MRN from blob.
    Returns (member_lookup_id, mrn) or ("unknown", "") if not found.
    """
    try:
        cached = load_from_blob(
            user_id=user_id,
            smart_note_id=smart_note_id,
            blob_prefix=_LOOKUP_ID_BLOB_PREFIX,
        )
        if cached and isinstance(cached, dict):
            return cached.get("member_lookup_id", "unknown"), cached.get("mrn", "")
    except Exception:
        pass
    return "unknown", ""


def _save_active_lookup_id(user_id: str, smart_note_id: str, member_lookup_id: str, mrn: str) -> bool:
    """Persist active member_lookup_id + MRN to blob for follow-up prompt logging."""
    try:
        payload = {
            "member_lookup_id": (member_lookup_id or "").strip() or "unknown",
            "mrn": (mrn or "").strip(),
        }
        save_to_blob(
            user_id=user_id,
            smart_note_id=smart_note_id,
            memory_content=payload,
            blob_prefix=_LOOKUP_ID_BLOB_PREFIX,
        )
        return True
    except Exception as e:
        logging.warning(
            "[CHAT LOGGER] Failed to persist active lookup id to blob | smart_note_id=%s | error=%s",
            smart_note_id,
            str(e),
        )
        return False


# ── Logging Functions (callable from _router.py) ──

def log_session_init(
    mrn: str,
    user_id: str,
    smart_note_id: str,
    smart_note_create_dt: str,
    lookup_response: str,
    lob: str = "",
    region_code: str = "",
    user_name: str = "",
    subscriber_name: str = "",
) -> bool:
    try:
        collection = _get_collection()
        pacific_tz = timezone("America/Los_Angeles")  # Set Pacific Timezone
        now = datetime.now(pacific_tz)  # Use Pacific Time
        today_str = now.strftime("%Y-%m-%d")

        # Create the new lookup response entry
        lookup_entry = {
            "member_lookup_id": _generate_lookup_id(),
            "lookup": lookup_response,
            "timestamp": now.isoformat(),
        }

        safe_user_name = (user_name or "").strip()
        safe_subscriber_name = (subscriber_name or "").strip()

        # Check if a document already exists for the given MRN, user_id, and smart_note_id
        existing_doc = collection.find_one(
            {"user_id": user_id, "smart_note_id": smart_note_id, "members.mrn": mrn}
        )

        if existing_doc:
            # Add the new lookup response to the existing document
            set_payload = {
                "last_updated": now.isoformat(),
                "last_activity_date": today_str,
            }
            if safe_user_name:
                set_payload["user_name"] = safe_user_name
            if safe_subscriber_name:
                set_payload["members.$.subscriber_name"] = safe_subscriber_name

            collection.update_one(
                {"_id": existing_doc["_id"], "members.mrn": mrn},
                {
                    "$push": {"members.$.lookup_responses": lookup_entry},
                    "$set": set_payload,
                }
            )
            logging.info(
                f"[CHAT LOGGER] Lookup response appended to existing document for smart_note_id={smart_note_id}"
            )
        else:
            # Create a new document if no existing document is found
            doc_uuid = str(uuid.uuid4())
            collection.insert_one({
                "uuid": doc_uuid,
                "user_id": user_id,
                "user_name": safe_user_name,
                "smart_note_id": smart_note_id,
                "smart_note_create_dt": smart_note_create_dt,
                "record_create_date": today_str,
                "record_create_timestamp": now.isoformat(),
                "last_updated": now.isoformat(),
                "last_activity_date": today_str,
                "lob": lob,
                "region_code": region_code,
                "members": [
                    {
                        "mrn": mrn,
                        "subscriber_name": safe_subscriber_name,
                        "member_create_date": today_str,
                        "member_create_timestamp": now.isoformat(),
                        "lookup_responses": [lookup_entry],
                        "prompts_responses": [],
                    },
                ],
            })
            logging.info(
                f"[CHAT LOGGER] New document created for smart_note_id={smart_note_id}"
            )

        _save_active_lookup_id(
            user_id=user_id,
            smart_note_id=smart_note_id,
            member_lookup_id=lookup_entry.get("member_lookup_id", ""),
            mrn=mrn,
        )

        return True
    except Exception as e:
        logging.error(f"[CHAT LOGGER] Failed to log lookup: {e}", exc_info=True)
        return False
    

def log_chat_entry(
    mrn: str,
    user_id: str,
    smart_note_id: str,
    smart_note_create_dt: str,
    prompt_type: str,
    prompt: str,
    response: str,
    lob: str = "",
    region_code: str = "",
    user_name: str = "",
    subscriber_name: str = "",
) -> bool:
    try:
        collection = _get_collection()
        pacific_tz = timezone("America/Los_Angeles")  # Set Pacific Timezone
        now = datetime.now(pacific_tz)  # Use Pacific Time
        today_str = now.strftime("%Y-%m-%d")

        # Create the new prompt response entry
        prompt_response_entry = {
            "member_lookup_id": _get_active_lookup_id(user_id, smart_note_id)[0],
            "prompt_type": prompt_type,
            "prompt": prompt,
            "response": response,
            "date": today_str,
            "timestamp": now.isoformat(),
        }

        safe_user_name = (user_name or "").strip()
        safe_subscriber_name = (subscriber_name or "").strip()

        # Check if a document already exists for the given MRN, user_id, and smart_note_id
        existing_doc = collection.find_one(
            {"user_id": user_id, "smart_note_id": smart_note_id, "members.mrn": mrn}
        )

        if existing_doc:
            # Add the new prompt response to the existing document
            set_payload = {
                "last_updated": now.isoformat(),
                "last_activity_date": today_str,
            }
            if safe_user_name:
                set_payload["user_name"] = safe_user_name
            if safe_subscriber_name:
                set_payload["members.$.subscriber_name"] = safe_subscriber_name

            collection.update_one(
                {"_id": existing_doc["_id"], "members.mrn": mrn},
                {
                    "$push": {"members.$.prompts_responses": prompt_response_entry},
                    "$set": set_payload,
                }
            )
            logging.info(
                f"[CHAT LOGGER] Prompt response appended to existing document for smart_note_id={smart_note_id}"
            )
        else:
            # Create a new document if no existing document is found
            doc_uuid = str(uuid.uuid4())
            collection.insert_one({
                "uuid": doc_uuid,
                "user_id": user_id,
                "user_name": safe_user_name,
                "smart_note_id": smart_note_id,
                "smart_note_create_dt": smart_note_create_dt,
                "record_create_date": today_str,
                "record_create_timestamp": now.isoformat(),
                "last_updated": now.isoformat(),
                "last_activity_date": today_str,
                "lob": lob,
                "region_code": region_code,
                "members": [
                    {
                        "mrn": mrn,
                        "subscriber_name": safe_subscriber_name,
                        "member_create_date": today_str,
                        "member_create_timestamp": now.isoformat(),
                        "lookup_responses": [],
                        "prompts_responses": [prompt_response_entry],
                    },
                ],
            })
            logging.info(
                f"[CHAT LOGGER] New document created for smart_note_id={smart_note_id}"
            )

        return True
    except Exception as e:
        logging.error(f"[CHAT LOGGER] Failed to log chat entry: {e}", exc_info=True)
        return False

# ── API Endpoints ──

@chat_logger_router.post("/chat/session/init", response_model=ChatLogResponse)
async def init_session(entry: SessionInitEntry):
    """Log a member lookup event."""
    try:
        success = log_session_init(
            mrn=entry.mrn,
            user_id=entry.user_id,
            smart_note_id=entry.smart_note_id,
            smart_note_create_dt=entry.smart_note_create_dt,
            lookup_response=entry.lookup_response,
        )
        if success:
            return ChatLogResponse(status="success", message="Lookup logged successfully")
        else:
            return ChatLogResponse(status="error", message="Failed to log lookup")
    except Exception as e:
        logging.error(f"[CHAT LOGGER] Error in init_session endpoint: {e}", exc_info=True)
        return ChatLogResponse(status="error", message=f"An unexpected error occurred: {str(e)}")


@chat_logger_router.post("/chat/log", response_model=ChatLogResponse)
async def save_chat_log(
    mrn: str = Query(..., description="Member MRN"),
    user_id: str = Query(..., description="User NUID"),
    smart_note_id: str = Query(..., description="Smart Note ID"),
    entry: PromptResponseEntry = ...,
):
    """Append a prompt/response interaction."""
    try:
        success = log_chat_entry(
            mrn=mrn,
            user_id=user_id,
            smart_note_id=smart_note_id,
            smart_note_create_dt="",
            prompt_type=entry.prompt_type,
            prompt=entry.prompt,
            response=entry.response,
        )
        if success:
            return ChatLogResponse(status="success", message="Chat entry logged successfully")
        else:
            return ChatLogResponse(status="error", message="Failed to log chat entry")
    except Exception as e:
        logging.error(f"[CHAT LOGGER] Error in save_chat_log endpoint: {e}", exc_info=True)
        return ChatLogResponse(status="error", message=f"An unexpected error occurred: {str(e)}")


@chat_logger_router.get("/chat/background-job")
async def get_background_job(
    background_id: str = Query(..., description="Background job id"),
):
    """Retrieve one background job document by id for portal polling."""
    try:
        collection = _get_background_job_collection()
        doc = collection.find_one({"id": background_id}, {"_id": 0})
        if not doc:
            return {"status": "error", "message": "Background job not found", "result": None}
        return {"status": "success", "result": doc}
    except Exception as e:
        logging.error(f"[CHAT LOGGER] Error retrieving background job: {e}", exc_info=True)
        return {"status": "error", "message": f"Failed: {str(e)}", "result": None}


@chat_logger_router.get("/chat/background-jobs/smartnote")
async def get_background_jobs_for_smartnote(
    smart_note_id: str = Query(..., description="Smart Note ID"),
    limit: int = Query(20, ge=1, le=200, description="Max documents to return"),
):
    """Retrieve recent background jobs for a smart note (newest first)."""
    try:
        collection = _get_background_job_collection()
        cursor = (
            collection.find({"smart_note_id": smart_note_id}, {"_id": 0})
            .sort("updatedAt", DESCENDING)
            .limit(limit)
        )
        return {"status": "success", "results": list(cursor)}
    except Exception as e:
        logging.error(f"[CHAT LOGGER] Error retrieving background jobs by smart note: {e}", exc_info=True)
        return {"status": "error", "message": f"Failed: {str(e)}", "results": []}


@chat_logger_router.get("/chat/history")
async def get_chat_history(
    mrn: Optional[str] = Query(None, description="Filter by MRN"),
    user_id: Optional[str] = Query(None, description="Filter by user NUID"),
    smart_note_id: Optional[str] = Query(None, description="Filter by smart note ID"),
    member_lookup_id: Optional[str] = Query(None, description="Filter by member lookup ID"),
    prompt_type: Optional[str] = Query(None, description="Filter by prompt type"),
    from_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    to_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    limit: int = Query(100, ge=1, le=1000, description="Max documents to return"),
    offset: int = Query(0, ge=0, description="Pagination offset"),
):
    """Retrieve documents for auditing."""
    if not mrn and not user_id and not smart_note_id:
        return {
            "status": "error",
            "message": "At least one filter is required: mrn or user_id",
            "total_count": 0,
            "results": [],
        }

    try:
        collection = _get_collection()

        query_filter = {}
        and_filters = []
        if smart_note_id:
            query_filter["smart_note_id"] = smart_note_id
        if user_id:
            query_filter["user_id"] = user_id
        if mrn:
            query_filter["members.mrn"] = mrn
        if member_lookup_id:
            and_filters.append({"$or": [
                {"members.lookup_responses.member_lookup_id": member_lookup_id},
                {"members.prompts_responses.member_lookup_id": member_lookup_id},
            ]})
        if prompt_type:
            query_filter["members.prompts_responses.prompt_type"] = prompt_type

        if from_date or to_date:
            date_filter = {}
            if from_date:
                date_filter["$gte"] = from_date
            if to_date:
                date_filter["$lte"] = to_date
            and_filters.append({"$or": [
                {"last_activity_date": date_filter},
                {"record_create_date": date_filter},
            ]})

        if and_filters:
            base_filter = query_filter.copy()
            if base_filter:
                query_filter = {"$and": [base_filter] + and_filters}
            elif len(and_filters) == 1:
                query_filter = and_filters[0]
            else:
                query_filter = {"$and": and_filters}

        total_count = collection.count_documents(query_filter)

        cursor = (
            collection.find(query_filter, {"_id": 0})
            .sort("last_activity_date", DESCENDING)
            .skip(offset)
            .limit(limit)
        )
        results = list(cursor)

        return {
            "status": "success",
            "total_count": total_count,
            "limit": limit,
            "offset": offset,
            "results": results,
        }

    except Exception as e:
        logging.error(f"[CHAT LOGGER] Error retrieving chat history: {e}", exc_info=True)
        return {
            "status": "error",
            "message": f"Failed to retrieve chat history: {str(e)}",
            "total_count": 0,
            "results": [],
        }

@chat_logger_router.get("/chat/history/smartnote")
async def get_smartnote_summary(
    smart_note_id: str = Query(..., description="Smart Note ID"),
):
    """Retrieve full document for a smart note."""
    try:
        collection = _get_collection()
        doc = collection.find_one({"smart_note_id": smart_note_id}, {"_id": 0})

        if not doc:
            return {"status": "error", "message": "Smart note not found"}

        return {
            "status": "success",
            "result": doc,
        }

    except Exception as e:
        logging.error(f"[CHAT LOGGER] Error retrieving smart note: {e}", exc_info=True)
        return {"status": "error", "message": f"Failed: {str(e)}"}


# ── Formatted Chat History Retrieval ──

def _format_chat_history(docs: list) -> str:
    """
    Format raw MongoDB documents into a readable chat history string.
    Groups by user_id → smart_note_id → MRN (ordered by member_lookup_id).
    """
    if not docs:
        return "No chat history found for the given filters."

    # Group documents by user_id
    user_groups = {}
    for doc in docs:
        uid = doc.get("user_id", "unknown")
        if uid not in user_groups:
            user_groups[uid] = []
        user_groups[uid].append(doc)

    output_lines = []

    for user_id, user_docs in user_groups.items():
        output_lines.append(f"**NUID:** {user_id}")
        output_lines.append("")

        # Sort smart notes by record_create_timestamp
        user_docs_sorted = sorted(user_docs, key=lambda d: d.get("record_create_timestamp", ""))

        for doc in user_docs_sorted:
            smart_note_id = doc.get("smart_note_id", "unknown")
            smart_note_create_dt = doc.get("smart_note_create_dt", "unknown")
            record_create_date = doc.get("record_create_date", "unknown")
            last_updated = doc.get("last_updated", "unknown")

            output_lines.append(f"  **Smart Note ID:** {smart_note_id}")
            output_lines.append(f"  **Smart Note Create Date:** {smart_note_create_dt}")
            output_lines.append(f"  **Record Create Date:** {record_create_date}")
            output_lines.append(f"  **Last Updated:** {last_updated}")
            output_lines.append("")

            members = doc.get("members", [])

            for member_idx, member in enumerate(members):
                mrn = member.get("mrn", "unknown")
                lookups = member.get("lookup_responses", [])
                prompts = member.get("prompts_responses", [])

                # Combine lookups and prompts, and sort by timestamp
                combined_responses = [
                    {"type": "lookup", **lk} for lk in lookups
                ] + [
                    {"type": "prompt", **pr} for pr in prompts
                ]
                combined_responses_sorted = sorted(combined_responses, key=lambda x: x.get("timestamp", ""))

                # Render combined responses
                for response in combined_responses_sorted:
                    ts = response.get("timestamp", "")
                    if response["type"] == "lookup":
                        lookup_text = response.get("lookup", "")
                        output_lines.append(f"    **[{ts}]** **Lookup Response:**")
                        for line in lookup_text.split("\n"):
                            stripped = line.strip()
                            if stripped:
                                output_lines.append(f"      {stripped}")
                        output_lines.append("")
                    elif response["type"] == "prompt":
                        ptype = response.get("prompt_type", "")
                        prompt_text = response.get("prompt", "")
                        response_text = response.get("response", "")

                        output_lines.append(f"    **[{ts}]** **Prompt ({ptype}):** {prompt_text}")
                        output_lines.append(f"    **[{ts}]** **Response:**")
                        for line in response_text.split("\n"):
                            stripped = line.strip()
                            if stripped:
                                output_lines.append(f"      {stripped}")
                        output_lines.append("")

                # Separator between members in the same smart note
                if member_idx < len(members) - 1:
                    output_lines.append("    _____________________")
                    output_lines.append("")

            # Separator between smart notes
            output_lines.append("")
            output_lines.append("✦ END OF SMART NOTE ✦".center(60))
            output_lines.append("")

    return "\n".join(output_lines)


@chat_logger_router.get("/chat/history/formatted")
async def get_formatted_chat_history(
    mrn: Optional[str] = Query(None, description="Filter by MRN"),
    user_id: Optional[str] = Query(None, description="Filter by user NUID"),
    from_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    to_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """
    Retrieve formatted chat history.
    Filters by MRN and/or user_id, then narrows by date range.
    Returns a human-readable formatted string.
    """
    if not mrn and not user_id:
        return {
            "status": "error",
            "message": "At least one filter is required: mrn or user_id",
            "formatted_history": "",
        }

    try:
        collection = _get_collection()

        query_filter = {}
        if user_id:
            query_filter["user_id"] = user_id
        if mrn:
            query_filter["members.mrn"] = mrn

        

        # Date range filter on document-level last_activity_date
        if from_date or to_date:
            date_filter = {}
            if from_date:
                date_filter["$gte"] = from_date
            if to_date:
                date_filter["$lte"] = to_date
            query_filter["$or"] = [
                {"last_activity_date": date_filter},
                {"record_create_date": date_filter},
            ]
        

        # Test query without sorting
        cursor = collection.find(query_filter)
        docs = list(cursor)

        logging.info(f"[CHAT LOGGER] Retrieved {len(docs)} documents without sorting.")

        # Use last_activity_date for sorting to reflect latest log activity
        cursor = (
            collection.find(query_filter, {"_id": 0})
            .sort("last_activity_date", DESCENDING)
        )
        docs = list(cursor)

        logging.info(f"[CHAT LOGGER] Retrieved {len(docs)} documents with sorting.")

        # If MRN filter is provided, prune members array to only matching MRN
        if mrn:
            for doc in docs:
                doc["members"] = [
                    m for m in doc.get("members", [])
                    if m.get("mrn") == mrn
                ]

        formatted = _format_chat_history(docs)

        logging.info(
            f"[CHAT LOGGER]Formatted chat history: docs={len(docs)}"
        )

        return {
            "status": "success",
            "total_documents": len(docs),
            "filters_applied": {
                "mrn": mrn,
                "user_id": user_id,
                "from_date": from_date,
                "to_date": to_date,
            },
            "formatted_history": formatted,
        }

    except Exception as e:
        logging.error(f"[CHAT LOGGER] Error retrieving formatted chat history: {e}", exc_info=True)
        return {
            "status": "error",
            "message": f"Failed to retrieve chat history: {str(e)}",
            "formatted_history": "",
        }
    

# ── Word Document Export ──

def _add_bold_run(paragraph, text: str, font_size: int = 10, color: RGBColor = None):
    """Add a bold run to a paragraph."""
    run = paragraph.add_run(text)
    run.bold = True
    run.font.size = Pt(font_size)
    if color:
        run.font.color.rgb = color


def _add_normal_run(paragraph, text: str, font_size: int = 10, color: RGBColor = None):
    """Add a normal run to a paragraph."""
    run = paragraph.add_run(text)
    run.font.size = Pt(font_size)
    if color:
        run.font.color.rgb = color

def _strip_markdown_bold(text: str) -> str:
    """Remove markdown bold markers (**) from text for Word doc rendering."""
    return re.sub(r'\*\*(.*?)\*\*', r'\1', text)


# ── Markdown → DOCX Renderer ──

def _add_table_to_doc(doc, header_row: list, data_rows: list, indent: float = 0.75):
    """Add a formatted table to the Word document."""
    num_cols = len(header_row)
    table = doc.add_table(rows=1, cols=num_cols)
    table.style = "Table Grid"

    # Header row
    hdr_cells = table.rows[0].cells
    for i, header in enumerate(header_row):
        hdr_cells[i].text = ""
        p = hdr_cells[i].paragraphs[0]
        run = p.add_run(header.strip())
        run.bold = True
        run.font.size = Pt(8)
        run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        # Dark blue background
        shading = OxmlElement("w:shd")
        shading.set(qn("w:fill"), "2E74B5")
        shading.set(qn("w:val"), "clear")
        hdr_cells[i]._element.get_or_add_tcPr().append(shading)

    # Data rows
    for row_data in data_rows:
        row_cells = table.add_row().cells
        for i, cell_text in enumerate(row_data):
            if i < num_cols:
                row_cells[i].text = ""
                p = row_cells[i].paragraphs[0]
                run = p.add_run(str(cell_text).strip())
                run.font.size = Pt(7)
                run.font.color.rgb = RGBColor(0x33, 0x33, 0x33)

    doc.add_paragraph("")  # spacer after table


def _render_inline_markdown(paragraph, text: str, base_font_size: int = 8, base_color: RGBColor = None):
    """
    Render inline Markdown (bold, italic, bold+italic, inline code) into paragraph runs.
    Handles: **bold**, *italic*, ***bold+italic***, `code`
    """
    if base_color is None:
        base_color = RGBColor(0x33, 0x33, 0x33)

    # Pattern to match inline markdown tokens
    pattern = re.compile(
        r'(\*\*\*(.+?)\*\*\*)'   # ***bold+italic***
        r'|(\*\*(.+?)\*\*)'      # **bold**
        r'|(\*(.+?)\*)'          # *italic*
        r'|(`(.+?)`)'            # `code`
    )

    last_end = 0
    for match in pattern.finditer(text):
        # Add text before this match
        if match.start() > last_end:
            run = paragraph.add_run(text[last_end:match.start()])
            run.font.size = Pt(base_font_size)
            run.font.color.rgb = base_color

        if match.group(2):  # ***bold+italic***
            run = paragraph.add_run(match.group(2))
            run.bold = True
            run.italic = True
            run.font.size = Pt(base_font_size)
            run.font.color.rgb = base_color
        elif match.group(4):  # **bold**
            run = paragraph.add_run(match.group(4))
            run.bold = True
            run.font.size = Pt(base_font_size)
            run.font.color.rgb = base_color
        elif match.group(6):  # *italic*
            run = paragraph.add_run(match.group(6))
            run.italic = True
            run.font.size = Pt(base_font_size)
            run.font.color.rgb = base_color
        elif match.group(8):  # `code`
            run = paragraph.add_run(match.group(8))
            run.font.size = Pt(base_font_size)
            run.font.name = "Courier New"
            run.font.color.rgb = RGBColor(0xC7, 0x25, 0x4E)

        last_end = match.end()

    # Add remaining text
    if last_end < len(text):
        run = paragraph.add_run(text[last_end:])
        run.font.size = Pt(base_font_size)
        run.font.color.rgb = base_color


def _render_markdown_block_to_docx(doc, markdown_text: str, left_indent: float = 0.75, font_size: int = 8):
    """
    Render a block of Markdown text into a Word document with proper formatting.
    Handles: ## headings, **bold**, *italic*, - bullets, | tables |, --- separators.
    """
    if not markdown_text:
        return

    lines = markdown_text.split("\n")
    i = 0
    base_color = RGBColor(0x33, 0x33, 0x33)

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # Skip empty lines
        if not stripped:
            i += 1
            continue

        # --- Markdown table detection ---
        if stripped.startswith("|") and stripped.endswith("|"):
            # Collect all table lines
            table_lines = []
            while i < len(lines) and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                table_lines.append(lines[i].strip())
                i += 1

            if len(table_lines) >= 2:
                # Parse header
                header_row = [c.strip() for c in table_lines[0].strip("|").split("|")]

                # Skip separator row (| --- | --- |)
                data_start = 1
                if len(table_lines) > 1 and all(c.strip().replace("-", "").replace(":", "") == "" for c in table_lines[1].strip("|").split("|")):
                    data_start = 2

                # Parse data rows
                data_rows = []
                for tl in table_lines[data_start:]:
                    cells = [c.strip() for c in tl.strip("|").split("|")]
                    # Strip markdown bold from cell contents
                    cells = [_strip_markdown_bold(c) for c in cells]
                    data_rows.append(cells)

                # Strip markdown bold from headers too
                header_row = [_strip_markdown_bold(h) for h in header_row]

                _add_table_to_doc(doc, header_row, data_rows, indent=left_indent)
            continue

        # --- Heading: ## or ### ---
        heading_match = re.match(r'^(#{1,4})\s+(.*)', stripped)
        if heading_match:
            level = len(heading_match.group(1))
            heading_text = _strip_markdown_bold(heading_match.group(2))
            heading_sizes = {1: 14, 2: 12, 3: 11, 4: 10}
            h_size = heading_sizes.get(level, 10)

            para = doc.add_paragraph()
            para.paragraph_format.left_indent = Inches(left_indent)
            para.paragraph_format.space_before = Pt(6)
            para.paragraph_format.space_after = Pt(2)
            _add_bold_run(para, heading_text, font_size=h_size, color=RGBColor(0x1A, 0x47, 0x8A))
            i += 1
            continue

        # --- Horizontal rule: --- or ___ or *** ---
        if re.match(r'^[-_*]{3,}\s*$', stripped):
            para = doc.add_paragraph()
            para.paragraph_format.left_indent = Inches(left_indent)
            run = para.add_run("─" * 60)
            run.font.size = Pt(6)
            run.font.color.rgb = RGBColor(0xBB, 0xBB, 0xBB)
            i += 1
            continue

        # --- Bullet point: - item or * item or • item ---
        bullet_match = re.match(r'^[-*•]\s+(.*)', stripped)
        if bullet_match:
            bullet_text = bullet_match.group(1)
            para = doc.add_paragraph()
            para.paragraph_format.left_indent = Inches(left_indent + 0.25)
            para.paragraph_format.space_before = Pt(1)
            para.paragraph_format.space_after = Pt(1)

            # Add bullet character
            run = para.add_run("• ")
            run.font.size = Pt(font_size)
            run.font.color.rgb = base_color

            # Render inline markdown in bullet text
            _render_inline_markdown(para, bullet_text, base_font_size=font_size, base_color=base_color)
            i += 1
            continue

        # --- Indented bullet: spaces + - item ---
        indented_bullet_match = re.match(r'^(\s{2,})[-*•]\s+(.*)', line)
        if indented_bullet_match:
            indent_level = len(indented_bullet_match.group(1)) // 2
            bullet_text = indented_bullet_match.group(2)
            para = doc.add_paragraph()
            para.paragraph_format.left_indent = Inches(left_indent + 0.25 + (indent_level * 0.2))
            para.paragraph_format.space_before = Pt(1)
            para.paragraph_format.space_after = Pt(1)

            run = para.add_run("◦ ")
            run.font.size = Pt(font_size)
            run.font.color.rgb = base_color

            _render_inline_markdown(para, bullet_text, base_font_size=font_size, base_color=base_color)
            i += 1
            continue

        # --- Regular paragraph ---
        para = doc.add_paragraph()
        para.paragraph_format.left_indent = Inches(left_indent)
        para.paragraph_format.space_before = Pt(1)
        para.paragraph_format.space_after = Pt(1)
        _render_inline_markdown(para, stripped, base_font_size=font_size, base_color=base_color)
        i += 1


def _build_chat_history_docx(docs: list, filters: dict) -> io.BytesIO:
    """
    Build a Word document from chat history documents.
    Groups by user_id → smart_note_id → MRN (ordered by member_lookup_id).
    Returns a BytesIO buffer containing the .docx file.
    """
    doc = DocxDocument()
    pacific_tz = timezone("America/Los_Angeles")

    # -- Page margins --
    for section in doc.sections:
        section.top_margin = Inches(0.75)
        section.bottom_margin = Inches(0.75)
        section.left_margin = Inches(0.75)
        section.right_margin = Inches(0.75)

    # -- Title --
    title = doc.add_heading("Chat Audit Log Export", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    # -- Filters summary --
    filter_para = doc.add_paragraph()
    _add_bold_run(filter_para, "Filters Applied: ", font_size=9, color=RGBColor(0x55, 0x55, 0x55))
    filter_parts = []
    if filters.get("user_id"):
        filter_parts.append(f"NUID={filters['user_id']}")
    if filters.get("mrn"):
        filter_parts.append(f"MRN={filters['mrn']}")
    if filters.get("from_date"):
        filter_parts.append(f"From={filters['from_date']}")
    if filters.get("to_date"):
        filter_parts.append(f"To={filters['to_date']}")
    _add_normal_run(filter_para, ", ".join(filter_parts) if filter_parts else "None", font_size=9, color=RGBColor(0x55, 0x55, 0x55))

    # -- Export timestamp --
    ts_para = doc.add_paragraph()
    _add_bold_run(ts_para, "Exported: ", font_size=9, color=RGBColor(0x55, 0x55, 0x55))
    _add_normal_run(ts_para, datetime.now(pacific_tz).strftime("%Y-%m-%d %H:%M:%S PST"), font_size=9, color=RGBColor(0x55, 0x55, 0x55))
    doc.add_paragraph("")  # spacer

    if not docs:
        doc.add_paragraph("No chat history found for the given filters.")
        buffer = io.BytesIO()
        doc.save(buffer)
        buffer.seek(0)
        return buffer

    # -- Group documents by user_id --
    user_groups = {}
    for d in docs:
        uid = d.get("user_id", "unknown")
        if uid not in user_groups:
            user_groups[uid] = []
        user_groups[uid].append(d)

    for user_id, user_docs in user_groups.items():
        # NUID header
        nuid_para = doc.add_paragraph()
        _add_bold_run(nuid_para, "NUID: ", font_size=12, color=RGBColor(0x1A, 0x47, 0x8A))
        _add_normal_run(nuid_para, user_id, font_size=12)

        # Sort smart notes by record_create_timestamp
        user_docs_sorted = sorted(user_docs, key=lambda d: d.get("record_create_timestamp", ""))

        for doc_entry in user_docs_sorted:
            smart_note_id = doc_entry.get("smart_note_id", "unknown")
            smart_note_create_dt = doc_entry.get("smart_note_create_dt", "unknown")
            record_create_date = doc_entry.get("record_create_date", "unknown")
            last_updated = doc_entry.get("last_updated", "unknown")

            # Smart note header
            doc.add_paragraph("")
            sn_para = doc.add_paragraph()
            sn_para.paragraph_format.left_indent = Inches(0.25)
            _add_bold_run(sn_para, "Smart Note ID: ", font_size=11, color=RGBColor(0x2E, 0x74, 0xB5))
            _add_normal_run(sn_para, smart_note_id, font_size=11)

            # Combine lookups and prompts, and sort by timestamp
            members = doc_entry.get("members", [])
            for member in members:
                lookups = member.get("lookup_responses", [])
                prompts = member.get("prompts_responses", [])

                combined_responses = [
                    {"type": "lookup", **lk} for lk in lookups
                ] + [
                    {"type": "prompt", **pr} for pr in prompts
                ]
                combined_responses_sorted = sorted(combined_responses, key=lambda x: x.get("timestamp", ""))

                # Render combined responses
                for response in combined_responses_sorted:
                    ts = response.get("timestamp", "")
                    if response["type"] == "lookup":
                        lookup_text = response.get("lookup", "")
                        doc.add_paragraph("")  # Spacer
                        _render_markdown_block_to_docx(
                            doc,
                            f"**[{ts}] Lookup Response:**\n{lookup_text}",
                            left_indent=0.5,
                            font_size=10
                        )
                    elif response["type"] == "prompt":
                        ptype = response.get("prompt_type", "")
                        prompt_text = response.get("prompt", "")
                        response_text = response.get("response", "")

                        doc.add_paragraph("")  # Spacer
                        _render_markdown_block_to_docx(
                            doc,
                            f"**[{ts}] Prompt ({ptype}):** {prompt_text}\n**[{ts}] Response:**\n{response_text}",
                            left_indent=0.5,
                            font_size=10
                        )

    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer


@chat_logger_router.get("/chat/history/export")
async def export_chat_history_docx(
    mrn: Optional[str] = Query(None, description="Filter by MRN"),
    user_id: Optional[str] = Query(None, description="Filter by user NUID"),
    from_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    to_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """
    Export chat history as a downloadable Word document (.docx).
    Filters by MRN and/or user_id, then narrows by date range.
    """
    pacific_tz = timezone("America/Los_Angeles")

    if not mrn and not user_id:
        return {
            "status": "error",
            "message": "At least one filter is required: mrn or user_id",
        }

    try:
        collection = _get_collection()

        query_filter = {}
        if user_id:
            query_filter["user_id"] = user_id
        if mrn:
            query_filter["members.mrn"] = mrn

        # Date range filter on document-level last_activity_date
        if from_date or to_date:
            date_filter = {}
            if from_date:
                date_filter["$gte"] = from_date
            if to_date:
                date_filter["$lte"] = to_date
            query_filter["$or"] = [
                {"last_activity_date": date_filter},
                {"record_create_date": date_filter},
            ]

        cursor = (
            collection.find(query_filter, {"_id": 0})
            .sort("last_activity_date", DESCENDING)
        )
        docs = list(cursor)

        # If MRN filter is provided, prune members array to only matching MRN
        if mrn:
            for d in docs:
                d["members"] = [
                    m for m in d.get("members", [])
                    if m.get("mrn") == mrn
                ]

        filters = {
            "mrn": mrn,
            "user_id": user_id,
            "from_date": from_date,
            "to_date": to_date,
        }

        buffer = _build_chat_history_docx(docs, filters)

        # Generate filename
        parts = ["chat_history"]
        if user_id:
            parts.append(user_id)
        if mrn:
            parts.append(mrn)
        # parts.append(datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S"))
        # parts.append(datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S"))
        parts.append(datetime.now(utc).strftime("%Y%m%d_%H%M%S"))
        filename = "_".join(parts) + ".docx"

        logging.info(
            f"[CHAT LOGGER] Exported chat history DOCX: docs={len(docs)}, filename={filename}"
        )

        return StreamingResponse(
            buffer,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )

    except Exception as e:
        logging.error(f"[CHAT LOGGER] Error exporting chat history to DOCX: {e}", exc_info=True)
        return {
            "status": "error",
            "message": f"Failed to export chat history: {str(e)}",
        }
    


# New Pydantic model with the existing models
class DailyReportEntry(BaseModel):
    nuid: str = Field(..., description="User NUID")
    user_name: str = Field("", description="User Name")
    mrn: str = Field(..., description="Member MRN")
    subscriber_name: str = Field("", description="Subscriber Name")
    lob: str = Field(..., description="Line of Business")
    region: str = Field(..., description="Region")
    category: str = Field(..., description="Category")
    create_date: str = Field(..., description="Create date (YYYY-MM-DD)")


class DailyReportResponse(BaseModel):
    status: str
    message: str
    date: str
    total_records: int
    data: List[DailyReportEntry] = []


class EPDSReportEntry(BaseModel):
    nuid: str
    user_name: str = ""
    exchange_subscriber_id: str = ""
    policy_id: str = ""
    exchange: str = ""
    coverage_year: str = ""
    category: str
    query_count: int
    activity_date: str


class EPDSReportResponse(BaseModel):
    status: str
    message: str
    date: str
    total_records: int
    data: List[EPDSReportEntry] = Field(default_factory=list)


def _epds_report_dates(date: Optional[str], from_date: Optional[str], to_date: Optional[str]):
    if not any((date, from_date, to_date)):
        raise ValueError("Provide either `date` or a date range via `from_date`/`to_date`.")
    if date and (from_date or to_date):
        raise ValueError("Use either `date` OR `from_date`/`to_date`, not both.")
    for value in (date, from_date, to_date):
        if value:
            datetime.strptime(value, "%Y-%m-%d")
    if from_date and to_date and from_date > to_date:
        raise ValueError("`from_date` must be on or before `to_date`.")
    start = date or from_date
    end = date or to_date
    label = date or f"{from_date or '*'} to {to_date or '*'}"
    file_label = date or f"{from_date or 'start'}_to_{to_date or 'end'}"
    return start, end, label, file_label


def _get_epds_report_rows(start: Optional[str], end: Optional[str]) -> list:
    date_filter = {}
    if start:
        date_filter["$gte"] = start
    if end:
        date_filter["$lte"] = end
    documents = _get_epds_collection().find(
        {"interactions": {"$elemMatch": {"date": date_filter}}},
        {"_id": 0, "user_id": 1, "user_name": 1, "exchange_subscriber_id": 1,
         "policy_id": 1, "exchange": 1, "interactions.date": 1,
         "interactions.intent": 1, "interactions.status": 1, "interactions.coverage_year": 1},
    )
    rows = []
    for document in documents:
        groups = {}
        for interaction in document.get("interactions", []):
            activity_date = interaction.get("date", "")
            if not activity_date or (start and activity_date < start) or (end and activity_date > end):
                continue
            years = interaction.get("coverage_year") or []
            coverage_year = ", ".join(str(year) for year in years) if isinstance(years, list) else str(years)
            category = "error" if interaction.get("status") == "ERROR" else interaction.get("intent", "unknown")
            key = (activity_date, category, coverage_year)
            groups[key] = groups.get(key, 0) + 1
        for (activity_date, category, coverage_year), count in groups.items():
            rows.append({
                "nuid": document.get("user_id", ""),
                "user_name": document.get("user_name", ""),
                "exchange_subscriber_id": document.get("exchange_subscriber_id", ""),
                "policy_id": document.get("policy_id", ""),
                "exchange": document.get("exchange", ""),
                "coverage_year": coverage_year,
                "category": category,
                "query_count": count,
                "activity_date": activity_date,
            })
    return sorted(rows, key=lambda row: (
        row["activity_date"], row["nuid"], row["exchange_subscriber_id"],
        row["policy_id"], row["exchange"], row["category"], row["coverage_year"],
    ))


@chat_logger_router.get("/epds/chat/activity")
def get_epds_activity(
    user_id: str = Query(...),
    exchange_subscriber_id: str = Query(""),
    policy_id: str = Query(""),
    exchange: str = Query(""),
    from_date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    to_date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    export: bool = Query(False),
):
    user_id = user_id.strip().upper()
    exchange_subscriber_id = exchange_subscriber_id.strip()
    policy_id = policy_id.strip()
    exchange = exchange.strip()
    if not user_id or not (exchange_subscriber_id or policy_id):
        raise HTTPException(status_code=400, detail="NUID and at least one EPDS identifier are required")
    try:
        if from_date or to_date:
            _epds_report_dates(None, from_date, to_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    query = {"user_id": re.compile(f"^{re.escape(user_id)}$", re.IGNORECASE)}
    for field, value in (("exchange_subscriber_id", exchange_subscriber_id),
                         ("policy_id", policy_id), ("exchange", exchange)):
        if value:
            query[field] = value
    date_filter = {}
    if from_date:
        date_filter["$gte"] = from_date
    if to_date:
        date_filter["$lte"] = to_date
    if date_filter:
        query["interactions"] = {"$elemMatch": {"date": date_filter}}
    try:
        documents = _get_epds_collection().find(query, {
            "_id": 0, "user_id": 1, "user_name": 1, "smart_note_id": 1,
            "exchange_subscriber_id": 1, "policy_id": 1, "exchange": 1,
            "interactions": 1,
        })
        rows = []
        for document in documents:
            for interaction in document.get("interactions", []):
                activity_date = interaction.get("date", "")
                if ((from_date or to_date) and not activity_date) or (from_date and activity_date < from_date) or (to_date and activity_date > to_date):
                    continue
                years = interaction.get("coverage_year") or []
                rows.append({
                    "nuid": document.get("user_id", ""),
                    "user_name": document.get("user_name", ""),
                    "smart_note_id": document.get("smart_note_id", ""),
                    "exchange_subscriber_id": document.get("exchange_subscriber_id", ""),
                    "policy_id": document.get("policy_id", ""),
                    "exchange": document.get("exchange", ""),
                    "timestamp": interaction.get("timestamp", ""),
                    "category": interaction.get("intent", ""),
                    "query_text": interaction.get("query_text", ""),
                    "status": interaction.get("status", ""),
                    "coverage_year": ", ".join(map(str, years)) if isinstance(years, list) else str(years),
                })
        rows.sort(key=lambda row: row["timestamp"], reverse=True)
        if not export:
            return {"status": "success", "total_records": len(rows), "data": rows}
        columns = {
            "nuid": "NUID", "user_name": "User Name", "smart_note_id": "Smart Note ID",
            "exchange_subscriber_id": "Exchange Subscriber ID", "policy_id": "Policy ID",
            "exchange": "Exchange", "timestamp": "Timestamp", "category": "Category",
            "query_text": "Query", "status": "Status", "coverage_year": "Coverage Year",
        }
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="xlsxwriter", engine_kwargs={
            "options": {"strings_to_formulas": False, "strings_to_urls": False},
        }) as writer:
            pd.DataFrame(rows, columns=list(columns)).rename(columns=columns).to_excel(
                writer, index=False, sheet_name="EPDS Activity"
            )
        buffer.seek(0)
        return StreamingResponse(
            buffer, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="epds_activity.xlsx"'},
        )
    except Exception as exc:
        logging.error("[EPDS LOGGER] Failed to retrieve activity", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve EPDS activity") from exc


@chat_logger_router.get("/epds/chat/daily-report/no-export", response_model=EPDSReportResponse)
def get_epds_daily_report(
    date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    from_date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    to_date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    label = date or f"{from_date or '*'} to {to_date or '*'}"
    try:
        start, end, label, _ = _epds_report_dates(date, from_date, to_date)
        rows = _get_epds_report_rows(start, end)
        return EPDSReportResponse(
            status="success", message="Report generated successfully" if rows else "No records found for the specified date filter",
            date=label, total_records=len(rows), data=rows,
        )
    except ValueError as exc:
        return EPDSReportResponse(status="error", message=str(exc), date=label, total_records=0)
    except Exception:
        logging.error("[EPDS LOGGER] Failed to generate daily report", exc_info=True)
        return EPDSReportResponse(status="error", message="Failed to generate EPDS report", date=label, total_records=0)


@chat_logger_router.get("/epds/chat/daily-report")
def export_epds_daily_report_excel(
    date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    from_date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    to_date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    try:
        start, end, _, file_label = _epds_report_dates(date, from_date, to_date)
        rows = _get_epds_report_rows(start, end)
        if not rows:
            return {"status": "error", "message": "No records found for the specified date filter"}
        columns = {
            "nuid": "NUID", "user_name": "User Name",
            "exchange_subscriber_id": "Exchange Subscriber ID", "policy_id": "Policy ID",
            "exchange": "Exchange", "coverage_year": "Coverage Year", "category": "Category",
            "query_count": "Query Count", "activity_date": "Activity Date",
        }
        dataframe = pd.DataFrame(rows, columns=list(columns)).rename(columns=columns)
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="xlsxwriter", engine_kwargs={
            "options": {"strings_to_formulas": False, "strings_to_urls": False},
        }) as writer:
            dataframe.to_excel(writer, index=False, sheet_name="EPDS Daily Report")
            worksheet = writer.sheets["EPDS Daily Report"]
            worksheet.freeze_panes(1, 0)
            worksheet.autofilter(0, 0, len(rows), len(columns) - 1)
            worksheet.set_column(0, len(columns) - 1, 22)
        buffer.seek(0)
        return StreamingResponse(
            buffer,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="epds_daily_report_{file_label}.xlsx"'},
        )
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    except Exception:
        logging.error("[EPDS LOGGER] Failed to export daily report", exc_info=True)
        return {"status": "error", "message": "Failed to export EPDS report"}



@chat_logger_router.get("/chat/daily-report/no-export", response_model=DailyReportResponse)
async def get_daily_report(
    date: Optional[str] = Query(None, description="Single report date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    from_date: Optional[str] = Query(None, description="Range start date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    to_date: Optional[str] = Query(None, description="Range end date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """
    Get a daily report of all NUIDs and MRNs logged for a specific date or date range.
    Each prompt type is a separate line item.
    """
    if not date and not from_date and not to_date:
        return DailyReportResponse(
            status="error",
            message="Provide either `date` or a date range via `from_date`/`to_date`.",
            date="",
            total_records=0,
            data=[]
        )

    if date and (from_date or to_date):
        return DailyReportResponse(
            status="error",
            message="Use either `date` OR `from_date`/`to_date`, not both.",
            date=date,
            total_records=0,
            data=[]
        )

    try:
        collection = _get_collection()
        if date:
            date_expr_last = date
            date_expr_record = date
            report_label = date
        else:
            date_filter = {}
            if from_date:
                date_filter["$gte"] = from_date
            if to_date:
                date_filter["$lte"] = to_date
            date_expr_last = date_filter
            date_expr_record = date_filter
            report_label = f"{from_date or '*'} to {to_date or '*'}"

        query_filter = {
            "$or": [
                {"last_activity_date": date_expr_last},
                {"record_create_date": date_expr_record},
            ]
        }
        cursor = collection.find(query_filter, {"_id": 0})
        docs = list(cursor)

        if not docs:
            return DailyReportResponse(
                status="success",
                message="No records found for the specified date filter",
                date=report_label,
                total_records=0,
                data=[]
            )

        report_data = []
        for doc in docs:
            nuid = doc.get("user_id", "")
            user_name = doc.get("user_name", "")
            lob = doc.get("lob", "")
            region = doc.get("region_code", "")
            create_date = doc.get("last_activity_date", doc.get("record_create_date", report_label))
            members = doc.get("members", [])
            for member in members:
                mrn = member.get("mrn", "")
                subscriber_name = member.get("subscriber_name", "")
                prompt_types = set(["Member Lookup"])
                for prompt_response in member.get("prompts_responses", []):
                    ptype = prompt_response.get("prompt_type", "").strip()
                    if ptype and ptype.lower() != "member lookup":
                        prompt_types.add(ptype)
                for ptype in sorted(prompt_types):
                    report_data.append(DailyReportEntry(
                        nuid=nuid,
                        user_name=user_name,
                        mrn=mrn,
                        subscriber_name=subscriber_name,
                        lob=lob,
                        region=region,
                        category=ptype,
                        create_date=create_date
                    ))

        logging.info(f"[CHAT LOGGER] Daily report generated for {report_label}: {len(report_data)} rows")

        return DailyReportResponse(
            status="success",
            message=f"Report generated successfully for {report_label}",
            date=report_label,
            total_records=len(report_data),
            data=report_data
        )

    except Exception as e:
        logging.error(f"[CHAT LOGGER] Error generating daily report: {e}", exc_info=True)
        return DailyReportResponse(
            status="error",
            message=f"Failed to generate daily report: {str(e)}",
            date=date or f"{from_date or '*'} to {to_date or '*'}",
            total_records=0,
            data=[]
        )
    

@chat_logger_router.get("/chat/daily-report")
async def export_daily_report_excel(
    date: Optional[str] = Query(None, description="Single report date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    from_date: Optional[str] = Query(None, description="Range start date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    to_date: Optional[str] = Query(None, description="Range end date (YYYY-MM-DD)", pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """
    Export daily report as an Excel (.xlsx) document for a single date or date range.
    """
    if not date and not from_date and not to_date:
        return {
            "status": "error",
            "message": "Provide either `date` or a date range via `from_date`/`to_date`.",
        }

    if date and (from_date or to_date):
        return {
            "status": "error",
            "message": "Use either `date` OR `from_date`/`to_date`, not both.",
        }

    try:
        collection = _get_collection()
        if date:
            date_expr_last = date
            date_expr_record = date
            date_label = date
            file_label = date
        else:
            date_filter = {}
            if from_date:
                date_filter["$gte"] = from_date
            if to_date:
                date_filter["$lte"] = to_date
            date_expr_last = date_filter
            date_expr_record = date_filter
            date_label = f"{from_date or '*'} to {to_date or '*'}"
            file_label = f"{from_date or 'start'}_to_{to_date or 'end'}"

        query_filter = {
            "$or": [
                {"last_activity_date": date_expr_last},
                {"record_create_date": date_expr_record},
            ]
        }
        cursor = collection.find(query_filter, {"_id": 0})
        docs = list(cursor)

        report_data = []
        for doc in docs:
            nuid = doc.get("user_id", "")
            user_name = doc.get("user_name", "")
            lob = doc.get("lob", "")
            region = doc.get("region_code", "")
            create_date = doc.get("last_activity_date", doc.get("record_create_date", date_label))
            members = doc.get("members", [])
            for member in members:
                mrn = member.get("mrn", "")
                subscriber_name = member.get("subscriber_name", "")
                prompt_types = set(["Member Lookup"])
                for prompt_response in member.get("prompts_responses", []):
                    ptype = prompt_response.get("prompt_type", "").strip()
                    if ptype and ptype.lower() != "member lookup":
                        prompt_types.add(ptype)
                for ptype in sorted(prompt_types):
                    report_data.append({
                        "NUID": nuid,
                        "User Name": user_name,
                        "MRN": mrn,
                        "Subscriber Name": subscriber_name,
                        "LOB": lob,
                        "Region": region,
                        "Category": ptype,
                        "Create Date": create_date
                    })

        if not report_data:
            return {
                "status": "error",
                "message": "No records found for the specified date filter",
            }

        df = pd.DataFrame(report_data)
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="xlsxwriter") as writer:
            df.to_excel(writer, index=False, sheet_name="Daily Report")
        buffer.seek(0)

        filename = f"daily_report_{file_label}.xlsx"
        return StreamingResponse(
            buffer,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )
    except Exception as e:
        logging.error(f"[CHAT LOGGER] Error exporting daily report to Excel: {e}", exc_info=True)
        return {
            "status": "error",
            "message": f"Failed to export daily report: {str(e)}",
        }
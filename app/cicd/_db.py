"""
MongoDB conversation persistence for CI/CD Assistant.
Database: cicd_assist | Collection: build

Follows the same pattern as app/envstracker for DB auth, connection,
and rolling-window conversation storage (max 3 interactions per session).
"""

import logging
import uuid
from datetime import datetime
from functools import lru_cache
from typing import Any, Dict, List, Optional

from app.envstracker.utils import MongoDBUtils

logger = logging.getLogger(__name__)

# ============================================================================
# Constants
# ============================================================================

DB_NAME = "cicd_assist"
COLLECTION_NAME = "build"
VULN_COLLECTION = "vuln"
MAX_INTERACTIONS = 3          # Keep last 3 user↔assistant exchanges
MAX_MESSAGES = MAX_INTERACTIONS * 2  # 6 messages (3 pairs)


# ============================================================================
# Validation helpers
# ============================================================================

def validate_session_id(session_id: str) -> bool:
    """Validate that session_id is a non-empty string and a valid UUID."""
    if not session_id or not isinstance(session_id, str):
        return False
    try:
        uuid.UUID(session_id, version=4)
        return True
    except (ValueError, AttributeError):
        return False


def validate_nuid(nuid: str) -> bool:
    """Validate that nuid is a non-empty string."""
    return bool(nuid and isinstance(nuid, str) and nuid.strip())


# ============================================================================
# MongoDB connection (lazy singleton, same pattern as envstracker)
# ============================================================================

@lru_cache(maxsize=1)
def _get_mongo() -> MongoDBUtils:
    """Get MongoDB instance for cicd_assist database (singleton)."""
    return MongoDBUtils(db_name=DB_NAME)


def get_build_collection():
    """Get the 'build' collection from cicd_assist database."""
    try:
        mongo = _get_mongo()
        db = mongo.db
        collection = db[COLLECTION_NAME]
        logger.info(f"MongoDB {DB_NAME}.{COLLECTION_NAME} connected")
        return collection
    except Exception as e:
        logger.error(f"Failed to connect to {DB_NAME}.{COLLECTION_NAME}: {e}")
        raise


# ============================================================================
# Conversation CRUD
# ============================================================================

def save_conversation(
    session_id: str,
    nuid: str,
    user_message: str,
    assistant_message: str,
    metadata: Optional[Dict[str, Any]] = None,
    build_context: Optional[str] = None,
) -> bool:
    """
    Save a user/assistant exchange to MongoDB.

    - If session exists: append messages, then trim to last MAX_MESSAGES (rolling window).
    - If new session: create document with first exchange.
    - build_context is stored once on creation (the original failure report)
      so follow-up queries can reference it without re-fetching from GHA.

    Returns True on success, False on failure.
    """
    try:
        collection = get_build_collection()
        now = datetime.utcnow().isoformat()

        new_pair = [
            {"role": "user", "content": user_message, "timestamp": now},
            {"role": "assistant", "content": assistant_message, "timestamp": now},
        ]

        session_doc = collection.find_one({"session_id": session_id})

        if session_doc:
            # --- Update existing session ---
            messages = session_doc.get("messages", [])
            messages.extend(new_pair)

            # Rolling window: keep only the last MAX_MESSAGES
            if len(messages) > MAX_MESSAGES:
                messages = messages[-MAX_MESSAGES:]
                logger.info(f"Rolling window applied — kept last {MAX_MESSAGES} messages")

            update_fields: Dict[str, Any] = {
                "messages": messages,
                "updated_at": now,
            }
            if metadata:
                for k, v in metadata.items():
                    update_fields[f"metadata.{k}"] = v

            collection.update_one(
                {"session_id": session_id},
                {"$set": update_fields},
            )
            logger.info(
                f"Updated conversation for session {session_id}, "
                f"total messages: {len(messages)}"
            )
        else:
            # --- Create new session document ---
            doc = {
                "session_id": session_id,
                "nuid": nuid,
                "created_at": now,
                "updated_at": now,
                "messages": new_pair,
                "metadata": metadata or {},
                "build_context": build_context,  # stored once for follow-ups
            }
            collection.insert_one(doc)
            logger.info(f"Created new conversation for session {session_id}")

        return True

    except Exception as e:
        logger.error(f"Error saving conversation for session {session_id}: {e}", exc_info=True)
        return False


def get_conversation_history(session_id: str) -> List[Dict[str, Any]]:
    """
    Retrieve conversation history for a session.

    Returns list of message dicts [{"role": ..., "content": ..., "timestamp": ...}]
    or empty list if none found.
    """
    try:
        collection = get_build_collection()
        doc = collection.find_one({"session_id": session_id})
        if doc:
            messages = doc.get("messages", [])
            logger.info(f"Retrieved {len(messages)} messages for session {session_id}")
            return messages
        logger.info(f"No history found for session {session_id}")
        return []
    except Exception as e:
        logger.error(f"Error retrieving history for session {session_id}: {e}")
        return []


def get_session_info(session_id: str) -> Optional[Dict[str, Any]]:
    """Get session metadata (without full messages)."""
    try:
        collection = get_build_collection()
        doc = collection.find_one(
            {"session_id": session_id},
            {"messages": 0},  # exclude messages for lightweight lookup
        )
        return doc
    except Exception as e:
        logger.error(f"Error getting session info: {e}")
        return None


def get_build_context(session_id: str) -> Optional[str]:
    """
    Retrieve the stored build_context for a session.
    This is the original build failure report saved on first investigation,
    used by follow-up queries to avoid re-fetching from GHA.
    """
    try:
        collection = get_build_collection()
        doc = collection.find_one(
            {"session_id": session_id},
            {"build_context": 1},
        )
        if doc:
            return doc.get("build_context")
        return None
    except Exception as e:
        logger.error(f"Error getting build context for session {session_id}: {e}")
        return None


def get_session_url(session_id: str) -> Optional[str]:
    """
    Retrieve the original URL from session metadata.
    Used to decide if a follow-up needs re-fetching.
    """
    try:
        collection = get_build_collection()
        doc = collection.find_one(
            {"session_id": session_id},
            {"metadata.url": 1},
        )
        if doc and doc.get("metadata"):
            return doc["metadata"].get("url")
        return None
    except Exception as e:
        logger.error(f"Error getting session URL: {e}")
        return None


# ============================================================================
# Vulnerability Analyzer collection  (cicd_assist.vuln)
# ============================================================================

def get_vuln_collection():
    """Return the MongoDB collection used for vulnerability conversations."""
    mongo = _get_mongo()
    return mongo.db[VULN_COLLECTION]


def save_vuln_conversation(
    session_id: str,
    nuid: str,
    user_message: str,
    assistant_message: str,
    metadata: Optional[Dict[str, Any]] = None,
    issue_context: Optional[str] = None,
) -> bool:
    """
    Persist one user↔assistant exchange for vulnerability conversations.
    Rolling window: keeps most recent MAX_INTERACTIONS exchanges.
    First call stores issue_context; subsequent calls preserve existing one.
    """
    try:
        collection = get_vuln_collection()
        now        = datetime.utcnow().isoformat()

        new_msgs = [
            {"role": "user",      "content": user_message,      "timestamp": now},
            {"role": "assistant", "content": assistant_message,  "timestamp": now},
        ]

        existing = collection.find_one({"session_id": session_id})

        if existing:
            messages = existing.get("messages", [])
            messages.extend(new_msgs)
            # Keep only the last MAX_MESSAGES (rolling window)
            if len(messages) > MAX_MESSAGES:
                messages = messages[-MAX_MESSAGES:]

            update: Dict[str, Any] = {
                "$set": {
                    "messages":   messages,
                    "updated_at": now,
                }
            }
            if metadata:
                update["$set"]["metadata"] = metadata
            collection.update_one({"session_id": session_id}, update)

        else:
            doc: Dict[str, Any] = {
                "session_id":    session_id,
                "nuid":          nuid,
                "messages":      new_msgs,
                "issue_context": issue_context,
                "metadata":      metadata or {},
                "created_at":    now,
                "updated_at":    now,
            }
            collection.insert_one(doc)

        return True

    except Exception as exc:
        logger.error(f"Error saving vuln conversation {session_id}: {exc}")
        return False


def get_vuln_conversation_history(session_id: str) -> List[Dict[str, Any]]:
    """Return the stored messages for a vulnerability session."""
    try:
        collection = get_vuln_collection()
        doc = collection.find_one({"session_id": session_id}, {"messages": 1})
        if doc:
            return doc.get("messages", [])
        return []
    except Exception as exc:
        logger.error(f"Error reading vuln history {session_id}: {exc}")
        return []


def get_vuln_issue_context(session_id: str) -> Optional[str]:
    """Return the original issue context string stored at session creation."""
    try:
        collection = get_vuln_collection()
        doc = collection.find_one({"session_id": session_id}, {"issue_context": 1})
        if doc:
            return doc.get("issue_context")
        return None
    except Exception as exc:
        logger.error(f"Error reading vuln issue_context {session_id}: {exc}")
        return None

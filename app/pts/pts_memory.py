
import json
import uuid
import re
from datetime import datetime
from typing import Dict, Any, List
from langchain_core.messages import SystemMessage, HumanMessage
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.base import BaseCheckpointSaver
from pymongo import MongoClient
from pymongo.errors import PyMongoError
import logging
import pickle
#import certifi
from typing import Optional, Iterator, Tuple

from app.config import Config

logger = logging.getLogger(__name__)
global_config = Config()

# In-memory session store (fallback if MongoDB fails)
_SESSION_STORE: Dict[str, Dict[str, Any]] = {}

# MongoDB client initialization
_mongo_client = None
_mongo_db = None

def get_mongo_db():
    """Get or initialize MongoDB connection"""
    global _mongo_client, _mongo_db
    
    if _mongo_db is None:
        try:
            mongo_conn_str = global_config.AZURE_COSMOS_STRING
            if not mongo_conn_str:
                logger.warning("MongoDB connection string not configured, using in-memory storage")
                return None
            
            _mongo_client = MongoClient(mongo_conn_str)
            _mongo_db = _mongo_client["pts_database"]
            logger.info("MongoDB connection established")
        except Exception as e:
            logger.error(f"Failed to connect to MongoDB: {e}")
            return None
    
    return _mongo_db


def store_session_state(session_id: str, state: Dict[str, Any]) -> None:
    """Store session state in MongoDB (with in-memory fallback)"""
    try:
        # SECURITY FIX: Validate session_id is a string
        if not isinstance(session_id, str) or not session_id.strip():
            logger.error(f"Invalid session_id: {session_id}")
            raise ValueError("session_id must be a non-empty string")
        
        # Try MongoDB first
        db = get_mongo_db()
        if db is not None:
            collection = db["pts_sessions"]
            
            # Prepare document
            session_doc = {
                "_id": session_id,
                "state": state,
                "updated_at": datetime.now().isoformat()
            }
            
            # Upsert to MongoDB
            collection.replace_one(
                {"_id": session_id},
                session_doc,
                upsert=True
            )
            
            logger.info(f"Stored session state for {session_id} in MongoDB")
            logger.info(f"Stored report_url: {state.get('report_url')}")
            
            # Also store in memory as cache
            _SESSION_STORE[session_id] = {
                "state": state,
                "updated_at": datetime.now().isoformat()
            }
        else:
            # Fallback to in-memory only
            _SESSION_STORE[session_id] = {
                "state": state,
                "updated_at": datetime.now().isoformat()
            }
            logger.info(f"Stored session state for {session_id} in memory (MongoDB unavailable)")
            logger.info(f"Stored report_url: {state.get('report_url')}")
            
    except Exception as e:
        logger.error(f"Error storing session to MongoDB: {e}, falling back to in-memory")
        # Fallback to in-memory
        _SESSION_STORE[session_id] = {
            "state": state,
            "updated_at": datetime.now().isoformat()
        }


def get_session_state(session_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve session state from MongoDB (with in-memory fallback)"""
    try:
        # SECURITY FIX: Validate session_id is a string
        if not isinstance(session_id, str):
            logger.warning(f"Invalid session_id type: {type(session_id)}")
            return None
        
        # Additional validation: ensure it matches expected format
        if not session_id.strip():
            logger.warning("Empty session_id provided")
            return None
        
        # Try in-memory cache first for performance
        if session_id in _SESSION_STORE:
            state = _SESSION_STORE[session_id].get("state")
            logger.info(f"Retrieved session state for {session_id} from memory cache")
            logger.info(f"Retrieved report_url: {state.get('report_url') if state else None}")
            return state
        
        # Try MongoDB
        db = get_mongo_db()
        if db is not None:
            collection = db["pts_sessions"]
            session_doc = collection.find_one({"_id": session_id})
            
            if session_doc:
                state = session_doc.get("state")
                logger.info(f"Retrieved session state for {session_id} from MongoDB")
                logger.info(f"Retrieved report_url: {state.get('report_url') if state else None}")
                
                # Cache in memory
                _SESSION_STORE[session_id] = {
                    "state": state,
                    "updated_at": session_doc.get("updated_at")
                }
                
                return state
        
        logger.warning(f"No session state found for {session_id}")
        return None
        
    except Exception as e:
        logger.error(f"Error retrieving session from MongoDB: {e}, checking in-memory fallback")
        # Fallback to in-memory
        session_data = _SESSION_STORE.get(session_id)
        if session_data:
            state = session_data.get("state")
            logger.info(f"Retrieved session state for {session_id} from in-memory fallback")
            logger.info(f"Retrieved report_url: {state.get('report_url') if state else None}")
            return state
        
        logger.warning(f"No session state found for {session_id}")
        return None


def list_sessions() -> List[str]:
    """List all active session IDs from MongoDB and in-memory cache"""
    session_ids = set()
    
    try:
        # Get from MongoDB
        db = get_mongo_db()
        if db is not None:
            collection = db["pts_sessions"]
            mongo_sessions = collection.find({}, {"_id": 1})
            session_ids.update([doc["_id"] for doc in mongo_sessions])
    except Exception as e:
        logger.error(f"Error listing sessions from MongoDB: {e}")
    
    # Add in-memory sessions
    session_ids.update(_SESSION_STORE.keys())
    
    return list(session_ids)


def _convert_uuids_to_str(data):
    """Convert UUID objects to strings in a nested dictionary"""
    if isinstance(data, dict):
        for key, value in list(data.items()):
            if isinstance(value, uuid.UUID):
                data[key] = str(value)
            elif isinstance(value, dict):
                _convert_uuids_to_str(value)
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, dict):
                        _convert_uuids_to_str(item)
                    elif isinstance(item, uuid.UUID):
                        value[i] = str(item)

def _convert_str_to_uuids(data):
    """Convert string UUIDs back to UUID objects in a nested dictionary"""
    uuid_pattern = re.compile(
        r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', 
        re.IGNORECASE
    )
    
    if isinstance(data, dict):
        for key, value in list(data.items()):
            if isinstance(value, str) and uuid_pattern.match(value):
                try:
                    data[key] = uuid.UUID(value)
                except ValueError:
                    # Not a valid UUID, leave as string
                    pass
            elif isinstance(value, dict):
                _convert_str_to_uuids(value)
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, dict):
                        _convert_str_to_uuids(item)
                    elif isinstance(item, str) and uuid_pattern.match(item):
                        try:
                            value[i] = uuid.UUID(item)
                        except ValueError:
                            # Not a valid UUID, leave as string
                            pass


class MongoCheckpointSaver(BaseCheckpointSaver):
    """Custom MongoDB checkpoint saver for LangGraph state persistence"""
    
    def __init__(self, connection_string: str, db_name: str, collection_name: str = "rom_checkpoints"):
        self.client = MongoClient(connection_string)#, tlsCAFile=certifi.where())
        self.db = self.client[db_name]
        self.collection = self.db[collection_name]
        
        # Create indexes for efficient querying
        try:
            self.collection.create_index("thread_id")
            self.collection.create_index("checkpoint_id")
            self.collection.create_index("created_at")
        except PyMongoError as e:
            logger.warning(f"Could not create indexes: {e}")
    
    def put(self, config: dict, checkpoint: dict, metadata: dict = None, new_versions: dict = None) -> None:
        """Save checkpoint to MongoDB"""
        try:
            print(f"[MONGODB_PUT] Starting MongoDB save")
            print(f"[MONGODB_PUT] Config keys: {list(config.keys())}")
            print(f"[MONGODB_PUT] Checkpoint keys: {list(checkpoint.keys())}")
            
            # Get thread_id from config, trying multiple locations
            thread_id = config.get("thread_id")
            if not thread_id:
                thread_id = config.get("configurable", {}).get("thread_id")
            if not thread_id:
                thread_id = config.get("id")
            
            if not thread_id:
                logger.error("No thread_id found in config")
                print(f"[MONGODB_PUT] ERROR: No thread_id found in config")
                return
            
            print(f"[MONGODB_PUT] Using thread_id: {thread_id}")
            
            # Ensure checkpoint_id exists
            checkpoint_id = config.get("id")
            if not checkpoint_id:
                checkpoint_id = thread_id
            
            print(f"[MONGODB_PUT] Using checkpoint_id: {checkpoint_id}")
            
            # Convert UUIDs to strings for MongoDB compatibility
            if "state" in checkpoint:
                state_copy = json.loads(json.dumps(checkpoint["state"]))
                _convert_uuids_to_str(state_copy)
                print(f"[MONGODB_PUT] Processed state with keys: {list(state_copy.keys())}")
                
                checkpoint_doc = {
                    "thread_id": thread_id,
                    "checkpoint_id": checkpoint_id,
                    "checkpoint_data": {
                        "state": state_copy
                    },
                    "created_at": datetime.now(),
                }
                
                # Include metadata if provided
                if metadata:
                    checkpoint_doc["checkpoint_data"]["metadata"] = metadata
                
                # Include new_versions if provided
                if new_versions:
                    checkpoint_doc["checkpoint_data"]["new_versions"] = new_versions
            else:
                print(f"[MONGODB_PUT] No state in checkpoint, using pickle format")
                # Legacy format - use pickle
                checkpoint_doc = {
                    "thread_id": thread_id,
                    "checkpoint_id": checkpoint_id,
                    "checkpoint_data": pickle.dumps(checkpoint),
                    "created_at": datetime.now(),
                }
            
            print(f"[MONGODB_PUT] Final checkpoint_doc keys: {list(checkpoint_doc.keys())}")
            
            # Upsert the checkpoint
            result = self.collection.replace_one(
                {"thread_id": thread_id, "checkpoint_id": checkpoint_id},
                checkpoint_doc,
                upsert=True
            )
            
            print(f"[MONGODB_PUT] MongoDB operation result - Matched: {result.matched_count}, Modified: {result.modified_count}, Upserted: {result.upserted_id is not None}")
            
            logger.debug(f"Saved checkpoint for thread {thread_id}")
            print(f"[MONGODB_PUT] Successfully saved checkpoint for thread {thread_id}")
            
        except Exception as e:
            logger.error(f"Error saving checkpoint: {e}")
            print(f"[MONGODB_PUT] ERROR saving to MongoDB: {e}")
            import traceback
            traceback.print_exc()
            
            # Upsert the checkpoint
            self.collection.replace_one(
                {"thread_id": thread_id, "checkpoint_id": checkpoint_id},
                checkpoint_doc,
                upsert=True
            )
            
            logger.debug(f"Saved checkpoint for thread {thread_id}")
            
        except Exception as e:
            logger.error(f"Error saving checkpoint: {e}")
    
    def get(self, config: dict) -> Optional[dict]:
        """Get latest checkpoint from MongoDB"""
        try:
            # Try to get thread_id from multiple possible locations
            thread_id = config.get("thread_id")
            if not thread_id:
                thread_id = config.get("configurable", {}).get("thread_id")
            if not thread_id:
                thread_id = config.get("id")
                
            if not thread_id:
                logger.warning("No thread_id found in config")
                return None
            
            checkpoint_id = config.get("id")
            if not checkpoint_id:
                checkpoint_id = thread_id
            
            # First try finding by checkpoint_id
            doc = self.collection.find_one({"checkpoint_id": checkpoint_id})
            
            # If not found, try by thread_id
            if not doc:
                doc = self.collection.find_one(
                    {"thread_id": thread_id},
                    sort=[("created_at", -1)]
                )
            
            if not doc:
                logger.warning(f"No checkpoint found for {thread_id}")
                return None
            
            if "checkpoint_data" not in doc:
                logger.warning(f"Invalid checkpoint document for {thread_id} - missing checkpoint_data")
                return None
            
            # Check if checkpoint_data is pickled or JSON
            if isinstance(doc["checkpoint_data"], bytes):
                # Legacy format - pickled data
                try:
                    checkpoint = pickle.loads(doc["checkpoint_data"])
                    logger.debug(f"Retrieved pickled checkpoint for thread {thread_id}")
                    return checkpoint
                except Exception as e:
                    logger.error(f"Failed to unpickle checkpoint: {e}")
                    return None
            else:
                # New format - JSON data with state
                logger.debug(f"Retrieved JSON checkpoint for thread {thread_id}")
                checkpoint_data = doc["checkpoint_data"]
                
                # Convert string UUIDs back to UUID objects
                if "state" in checkpoint_data:
                    _convert_str_to_uuids(checkpoint_data["state"])
                
                return checkpoint_data
                
        except Exception as e:
            logger.error(f"Error retrieving checkpoint: {e}")
            return None
    
    def list(self, config: dict) -> Iterator[Tuple[dict, dict]]:
        """List all checkpoints for a thread"""
        try:
            thread_id = config.get("configurable", {}).get("thread_id")
            if not thread_id:
                return
            
            docs = self.collection.find(
                {"thread_id": thread_id},
                sort=[("created_at", 1)]
            )
            
            for doc in docs:
                if "checkpoint_data" in doc:
                    checkpoint = pickle.loads(doc["checkpoint_data"])
                    yield (doc["config"], checkpoint)
                    
            return None
            
        except Exception as e:
            logger.error(f"Error listing checkpoints: {e}")
            return
    
    async def aput(self, config: dict, checkpoint: dict, metadata: dict = None, new_versions: dict = None) -> None:
        """Async version of put with additional parameters"""
        return self.put(config, checkpoint, metadata, new_versions)
    
    async def aget(self, config: dict) -> Optional[dict]:
        """Async version of get"""
        return self.get(config)
    
    async def alist(self, config: dict) -> Iterator[Tuple[dict, dict]]:
        """Async version of list"""
        return self.list(config)
    
    def get_tuple(self, config: dict) -> Optional[object]:
        """Get checkpoint tuple with metadata (synchronous version)"""
        try:
            checkpoint = self.get(config)
            if checkpoint:
                # Define TupleWrapper class with all required attributes for LangGraph
                class TupleWrapper:
                    def __init__(self, config, checkpoint_id, checkpoint_data):
                        self.config = config
                        self.checkpoint_id = checkpoint_id
                        self.checkpoint_data = checkpoint_data
                        self.values = checkpoint_data  # Add values attribute for compatibility
                        self.checkpoint = checkpoint_data  # Add checkpoint attribute for compatibility
                
                # Get thread_id to use as checkpoint_id
                thread_id = config.get("configurable", {}).get("thread_id")
                if not thread_id:
                    thread_id = config.get("thread_id")
                if not thread_id:
                    thread_id = config.get("id", "")
                    
                checkpoint_id = checkpoint.get("id", thread_id)
                
                logger.debug(f"Creating TupleWrapper with checkpoint_id: {checkpoint_id}")
                return TupleWrapper(config, checkpoint_id, checkpoint)
            return None
        except Exception as e:
            logger.error(f"Error getting checkpoint tuple: {e}")
            return None
            
    async def aget_tuple(self, config: dict) -> Optional[object]:
        """Get checkpoint tuple with metadata (async version)"""
        try:
            # Reuse the synchronous method to ensure consistency
            return self.get_tuple(config)
        except Exception as e:
            logger.error(f"Error getting checkpoint tuple: {e}")
            return None
    
    async def aput_writes(self, config: dict, writes: List[Tuple[str, Any]], task_id: str) -> None:
        """Handle async writes - basic implementation"""
        # For now, just delegate to put method
        checkpoint = {"writes": writes, "task_id": task_id, "id": task_id}
        return await self.aput(config, checkpoint)
    

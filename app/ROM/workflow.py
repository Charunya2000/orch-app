import json
import uuid
import re
import asyncio
from datetime import datetime
from typing import Dict, Any, List
from langchain_core.messages import SystemMessage, HumanMessage
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.base import BaseCheckpointSaver
from pymongo import MongoClient
from pymongo.errors import PyMongoError
import logging
import pickle
# import certifi
from typing import Optional, Iterator, Tuple

from .schema import WorkflowState, ProcessingStatus, ROMInputData, ProcessedInput, SimilarROM, ExtractedDetails, DetailedROM, DetailedROMItem, SummaryROM, UserFeedback
from ._utils_update import (
    llm, search_similar_roms, clean_and_structure_text, 
    extract_structured_details, generate_detailed_rom, 
    generate_summary_rom, save_to_blob, incorporate_user_feedback,
    search_roms_by_project_ids
)
from app.ROM._reference_data import reference_data_manager
from app.config import Config

logger = logging.getLogger(__name__)
global_config = Config()


def get_checkpoint_id(session_id: str) -> str:
    """Generate a consistent checkpoint ID from the session ID"""
    return session_id  # Use session_id directly as checkpoint_id for consistency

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
        # Try to reuse existing client from reference_data_manager
        from app.ROM._reference_data import reference_data_manager
        
        if reference_data_manager.client:
            logger.info("Reusing existing MongoDB client from reference_data_manager")
            self.client = reference_data_manager.client
        else:
            logger.info("Creating new MongoDB client for workflow")
            self.client = MongoClient(connection_string) #, tlsCAFile=certifi.where())
        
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
            try:
                self.collection.replace_one(
                    {"thread_id": thread_id, "checkpoint_id": checkpoint_id},
                    checkpoint_doc,
                    upsert=True
                )
                logger.debug(f"Saved checkpoint for thread {thread_id}")
            except Exception as retry_err:
                logger.error(f"Error saving checkpoint on retry: {retry_err}")
    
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
    

class ROMWorkflow:
    """ROM Processing Workflow using LangGraph"""
    
    def __init__(self):
        # Get checkpoint collection name from config or use default
        checkpoint_collection = getattr(global_config, 'CHECKPOINT_COLLECTION_NAME', 'rom_checkpoints')
        
        # Use MongoDB checkpointer for persistent state storage
        self.checkpointer = MongoCheckpointSaver(
            connection_string=global_config.AZURE_COSMOS_STRING,
            db_name=global_config.COSMOS_DB_NAME,
            collection_name=checkpoint_collection
        )
        self.graph = self._build_graph()
    
    def _build_graph(self) -> StateGraph:
        """Build the LangGraph workflow"""
        
        # Create the state graph
        workflow = StateGraph(WorkflowState)
        
        # Add nodes
        workflow.add_node("process_input", self.process_input_node)
        workflow.add_node("search_similar_rom", self.search_similar_rom_node)
        workflow.add_node("extract_details", self.extract_details_node)
        workflow.add_node("wait_user_review", self.wait_user_review_node)
        workflow.add_node("generate_detailed_rom", self.generate_detailed_rom_node)
        workflow.add_node("wait_detailed_review", self.wait_detailed_review_node)
        workflow.add_node("generate_summary", self.generate_summary_node)
        workflow.add_node("save_final_results", self.save_final_results_node)
        
        # Add edges
        workflow.add_edge("process_input", "search_similar_rom")
        workflow.add_edge("search_similar_rom", "extract_details")
        workflow.add_edge("extract_details", "wait_user_review")
        
        # Conditional edges for user review
        workflow.add_conditional_edges(
            "wait_user_review",
            self.should_continue_after_review,
            {
                "continue": "generate_detailed_rom",
                "wait": "wait_user_review",
                "revise": "extract_details"
            }
        )
        
        workflow.add_edge("generate_detailed_rom", "wait_detailed_review")
        
        # Conditional edges for detailed ROM review
        workflow.add_conditional_edges(
            "wait_detailed_review",
            self.should_continue_after_detailed_review,
            {
                "continue": "generate_summary",
                "wait": "wait_detailed_review",
                "revise": "generate_detailed_rom"
            }
        )
        
        workflow.add_edge("generate_summary", "save_final_results")
        workflow.add_edge("save_final_results", END)
        
        # Set entry point
        workflow.set_entry_point("process_input")
        
        # Compile with MongoDB checkpointer for persistent state
        return workflow.compile(checkpointer=self.checkpointer)

    def _build_estimation_tracker_text(self, state: WorkflowState) -> str:
        """Build markdown lineage tracker (<=200 words) without changing response schema."""
        kb_count = len(state.similar_roms_content or [])
        kb_chars = sum(len(item) for item in (state.similar_roms_content or []))

        processed = state.processed_input
        details = state.extracted_details
        detailed = state.detailed_rom

        confidence = "N/A"
        project_title = "this project"
        input_chars = 0
        if processed:
            confidence = str(processed.confidence_level)
            project_title = processed.project_title or project_title
            input_chars = len(processed.consolidated_text or "")
        elif state.input_data:
            confidence = str(state.input_data.confidence_level)
            project_title = state.input_data.project_title or project_title

        markets = details.markets if details and details.markets else []
        vendors = details.vendors if details and details.vendors else []
        teams = details.application_teams if details and details.application_teams else []

        line_items = len(detailed.items) if detailed and detailed.items else 0
        total_cost = detailed.total_cost if detailed else "TBD"

        fallback_used = bool(state.warning_message and "fallback" in state.warning_message.lower())
        extraction_mode = "Fallback template" if fallback_used else "LLM extraction"
        review_cycles = max(0, int(state.review_iteration or 0))
        review_note = "No rewrite loop needed"
        if review_cycles > 0:
            review_note = f"{review_cycles} review/rewrite cycle(s) applied"

        markets_text = ", ".join(markets[:3]) if markets else "Not explicit"
        vendors_text = ", ".join(vendors[:2]) if vendors else "None explicit"

        if fallback_used:
            influence_text = "Influence split: Input-led estimate (KB calibration limited due to fallback extraction)."
        elif kb_count > 0:
            influence_text = (
                "Influence split: Input scope drove baseline; similar ROM patterns calibrated team mix/risk shape; "
                "KP healthcare prompt rules constrained outputs to realistic internal-team and compliance-aware assumptions."
            )
        else:
            influence_text = (
                "Input scope drove baseline; no KB ROM matches available, so estimate used domain logic "
                "and KP healthcare prompt constraints."
            )

        # Use the new business-focused lineage builder
        from ._utils_update import _build_business_focused_lineage
        tracker = _build_business_focused_lineage(
            input_chars=input_chars,
            kb_rom_count=kb_count,
            teams_count=len(teams),
            total_cost=total_cost,
            line_items=line_items,
            review_note=review_note,
            influence_text=influence_text,
            project_title=project_title,
            confidence_level=confidence,
        )
        return tracker
    

    async def process_input_node(self, state: WorkflowState) -> WorkflowState:
        """Step 1: Process and structure input data"""
        try:
            logger.info(f"Processing input for project {state.project_id}")
            
            # Aggregate input information
            input_data = state.input_data
            final_output = []
            
            #final_output.append(f"Project ID: {input_data.project_id}")
            final_output.append(f"Project Title: {input_data.project_title}")
            final_output.append(f"Project Description: {input_data.project_description}")
            final_output.append(f"Confidence Level: {input_data.confidence_level}%")
            
            if input_data.constraints:
                final_output.append(f"Constraints: {input_data.constraints}")
            
            if input_data.additional:
                final_output.append(f"Additional Information: {input_data.additional}")
            
            if input_data.in_scope:
                final_output.append(f"In Scope: {input_data.in_scope}")
            
            if input_data.out_scope:
                final_output.append(f"Out of Scope: {input_data.out_scope}")
            
            if input_data.risks:
                final_output.append(f"Risks: {input_data.risks}")
            
            if input_data.markets:
                markets_list = [market.strip() for market in input_data.markets.split(',') if market.strip()]
                final_output.append(f"Markets: {', '.join(markets_list)}")
            else:
                markets_list = []
            
            if input_data.files_content:
                final_output.append(f"Uploaded Files Content:\n{input_data.files_content}")
            
            # Combine all information
            consolidated_text = "\n".join(final_output)
            
            # Clean and structure the text using LLM (run in thread to avoid blocking event loop)
            cleaned_text = await asyncio.to_thread(clean_and_structure_text, consolidated_text)
            
            # Create processed input
            processed_input = ProcessedInput(
                project_id=input_data.project_id,
                project_title=input_data.project_title,
                project_description=input_data.project_description,
                confidence_level=input_data.confidence_level,
                constraints=input_data.constraints,
                additional_info=input_data.additional,
                in_scope=input_data.in_scope,
                out_scope=input_data.out_scope,
                risks=input_data.risks,
                markets=markets_list,
                files_content=input_data.files_content,
                consolidated_text=cleaned_text
            )
            
            state.processed_input = processed_input
            state.status = ProcessingStatus.INPUT_PROCESSED
            state.updated_at = datetime.now()
            
            print(f"[WORKFLOW] About to save checkpoint for session: {state.session_id}")
            print(f"[WORKFLOW] State status before save: {state.status}")
            print(f"[WORKFLOW] State has processed_input: {'YES' if state.processed_input else 'NO'}")
            
            # Save checkpoint to persistent storage
            save_result = await self.save_checkpoint(state.session_id, state)
            print(f"[WORKFLOW] Checkpoint save result: {'SUCCESS' if save_result else 'FAILED'}")
            
            logger.info(f"Input processed successfully for project {state.project_id}")
            
        except Exception as e:
            logger.error(f"Error processing input: {e}")
            print(f"[WORKFLOW] ERROR in process_input_node: {e}")
            # Create minimal processed input as fallback
            state.processed_input = ProcessedInput(
                project_id=state.input_data.project_id,
                project_title=state.input_data.project_title,
                project_description=state.input_data.project_description,
                confidence_level=state.input_data.confidence_level,
                constraints=state.input_data.constraints,
                additional_info=state.input_data.additional,
                in_scope=state.input_data.in_scope,
                out_scope=state.input_data.out_scope,
                risks=state.input_data.risks,
                markets=[state.input_data.markets] if state.input_data.markets else [],
                files_content=state.input_data.files_content,
                consolidated_text=f"{state.input_data.project_title}\n{state.input_data.project_description}"
            )
            state.status = ProcessingStatus.INPUT_PROCESSED
            logger.info("Created fallback processed input")
        
        return state
    
    
    async def search_similar_rom_node(self, state: WorkflowState) -> WorkflowState:
        """Step 2: Search for most similar ROM"""
        try:
            logger.info(f"Searching for similar ROM for project {state.project_id}")

            selected_project_ids = state.input_data.selected_project_ids if state.input_data else None
            selected_project_titles = state.input_data.selected_project_titles if state.input_data else None

            # If user selected explicit project IDs, skip semantic search and fetch those ROMs directly
            if selected_project_ids:
                logger.info(
                    f"Using user-selected ROM project IDs (count={len(selected_project_ids)}) and skipping semantic search"
                )
                search_results = await search_roms_by_project_ids(
                    selected_project_ids,
                    selected_project_titles,
                    top_k=min(3, len(selected_project_ids))
                )
            else:
                # Default existing behavior: semantic search by consolidated text
                search_results = await search_similar_roms(
                    state.processed_input.consolidated_text,
                    top_k=3
                )
            
            if search_results:
                # Store the full_text_content strings in the new field
                state.similar_roms_content = search_results
                state.similar_rom = None  # Not using structured SimilarROM anymore
                state.similar_roms_list = []  # Keep empty for backward compatibility
                
                state.status = ProcessingStatus.SIMILAR_ROM_FOUND
                logger.info(f"Found {len(search_results)} similar ROM contents")
                print(f"[SEARCH_ROM] Found {len(search_results)} similar ROM contents")
            else:
                logger.warning(f"No similar ROM found for project {state.project_id}")
                print(f"[SEARCH_ROM] No similar ROMs found - this may affect quality of extraction")
                # Continue without similar ROM - let extract_details handle this gracefully
                state.similar_roms_content = []
                state.similar_rom = None
                state.similar_roms_list = []
                state.status = ProcessingStatus.SIMILAR_ROM_FOUND
            
            state.updated_at = datetime.now()
            
            # Save checkpoint to persistent storage
            await self.save_checkpoint(state.session_id, state)
            
        except Exception as e:
            logger.error(f"Error searching similar ROM: {e}")
            print(f"[SEARCH_ROM] Error searching similar ROMs: {e}")
            # Continue without similar ROM rather than creating dummy data
            state.similar_roms_content = []
            state.similar_rom = None
            state.similar_roms_list = []
            state.status = ProcessingStatus.SIMILAR_ROM_FOUND
            state.updated_at = datetime.now()
            logger.info("Continuing without similar ROM reference")
            # CRITICAL: save checkpoint even on error path so DB reflects new state
            try:
                await self.save_checkpoint(state.session_id, state)
            except Exception as save_err:
                logger.error(f"[SEARCH_ROM] Failed to save checkpoint after error: {save_err}")
        
        return state
    

    async def extract_details_node(self, state: WorkflowState) -> WorkflowState:
        """Extract structured details from input and similar ROM"""
        try:
            logger.info(f"Extracting details for project {state.project_id}")
            print(f"[extract_details_node] Starting extraction for project {state.project_id}")
            
            # Ensure we have processed input
            if not state.processed_input or not state.processed_input.consolidated_text:
                logger.warning("No processed input available, using raw input data")
                print(f"[extract_details_node] No processed_input, building from raw input")
                consolidated_text = f"{state.input_data.project_title}\n{state.input_data.project_description}"
                if state.input_data.constraints:
                    consolidated_text += f"\nConstraints: {state.input_data.constraints}"
                if state.input_data.in_scope:
                    consolidated_text += f"\nIn Scope: {state.input_data.in_scope}"
                if state.input_data.out_scope:
                    consolidated_text += f"\nOut of Scope: {state.input_data.out_scope}"
            else:
                consolidated_text = state.processed_input.consolidated_text
                print(f"[extract_details_node] Using processed_input, len={len(consolidated_text)}")
            
            # Extract structured details
            
            # Use the stored similar_roms_content (List[str]) from search results
            similar_roms_content = state.similar_roms_content if state.similar_roms_content else []
            print(f"[extract_details_node] Calling extract_structured_details with {len(similar_roms_content)} similar ROMs")

            # ── Attempt 1 ──
            details_dict = await asyncio.to_thread(
                extract_structured_details,
                consolidated_text,
                similar_roms_content
            )
            print(f"[extract_details_node] Attempt 1: type={type(details_dict)}, keys={list(details_dict.keys()) if isinstance(details_dict, dict) else 'N/A'}")

            # ── Retry once if LLM returned empty result ──
            if not details_dict:
                logger.warning("[extract_details_node] Attempt 1 returned empty — retrying extraction")
                print(f"[extract_details_node] RETRY: attempt 1 returned empty, retrying...")
                details_dict = await asyncio.to_thread(
                    extract_structured_details,
                    consolidated_text,
                    similar_roms_content
                )
                print(f"[extract_details_node] Attempt 2: type={type(details_dict)}, keys={list(details_dict.keys()) if isinstance(details_dict, dict) else 'N/A'}")
            
            if details_dict:

                # Sanitize the LLM-produced dict so it conforms to ExtractedDetails schema
                sanitized = dict(details_dict) if isinstance(details_dict, dict) else {}

                # Normalize overview_details to a dict[str, str]
                od = sanitized.get('overview_details') or {}
                if not isinstance(od, dict):
                    od = {}
                for k, v in list(od.items()):
                    if v is None:
                        od[k] = ""
                    else:
                        od[k] = str(v)
                sanitized['overview_details'] = od

                # Normalize scope to dict with list values
                scope = sanitized.get('scope') or {}
                if not isinstance(scope, dict):
                    scope = {}
                for key in ['in_scope', 'out_of_scope']:
                    val = scope.get(key, [])
                    if val is None:
                        val = []
                    if not isinstance(val, list):
                        scope[key] = [str(val)] if val != [] else []
                    else:
                        scope[key] = [str(x) for x in val if x is not None]
                sanitized['scope'] = scope

                # Ensure list fields are lists of strings
                list_fields = ['assumptions', 'issues_and_risks', 'vendors', 'markets', 'it_teams', 'application_teams']
                for lf in list_fields:
                    v = sanitized.get(lf, [])
                    if v is None:
                        v = []
                    if not isinstance(v, list):
                        v = [v]
                    sanitized[lf] = [str(x) for x in v if x is not None]

                # Normalize deployment_model and confidence_level
                if 'deployment_model' in sanitized and sanitized['deployment_model'] is not None:
                    sanitized['deployment_model'] = str(sanitized['deployment_model'])
                cl = sanitized.get('confidence_level')
                sanitized['confidence_level'] = "" if cl is None else str(cl)

                # Try to construct the ExtractedDetails model, fall back if validation fails
                try:
                    extracted_details = ExtractedDetails(**sanitized)
                    state.extracted_details = extracted_details
                    state.status = ProcessingStatus.DETAILS_EXTRACTED
                    state.error_message = None   # clear any previous fatal error
                    state.warning_message = None # clear any previous warning
                    logger.info(f"Details extracted successfully for project {state.project_id}")
                    print(f"[EXTRACT_DETAILS] Successfully extracted structured details")
                    print(f"[EXTRACT_DETAILS] Used similar ROM: {'YES' if state.similar_rom else 'NO'}")
                except Exception as ve:
                    logger.error(f"Validation error creating ExtractedDetails: {ve}")
                    print(f"[EXTRACT_DETAILS] Validation failed: {ve}, creating fallback")
                    # Create fallback since validation failed
                    state.extracted_details = ExtractedDetails(
                        overview=f"{state.input_data.project_title}: {state.input_data.project_description}",
                        overview_details={
                            "confidence_level": f"{state.input_data.confidence_level}%",
                            "description": state.input_data.project_description or ""
                        },
                        scope={
                            "in_scope": [state.input_data.in_scope] if state.input_data.in_scope else [],
                            "out_of_scope": [state.input_data.out_scope] if state.input_data.out_scope else []
                        },
                        assumptions=["Project assumptions to be refined during detailed analysis"],
                        issues_and_risks=[state.input_data.risks] if state.input_data.risks else ["Standard project risks to be assessed"],
                        vendors=["To be determined during analysis"],
                        markets=state.input_data.markets.split(',') if state.input_data.markets else ["General"],
                        it_teams=["Development Team", "Infrastructure Team"],
                        application_teams=["Application Development", "Quality Assurance"],
                        deployment_model="To be determined based on requirements",
                        confidence_level=f"{state.input_data.confidence_level}%"
                    )
                    state.status = ProcessingStatus.DETAILS_EXTRACTED
                    state.error_message = None  # not a fatal error
                    state.warning_message = (
                        f"LLM returned details but they failed schema validation: {str(ve)}. "
                        "Fallback placeholder details were generated. Please review and edit manually "
                        "or resubmit with more detailed input."
                    )
                
            else:
                logger.warning("LLM failed to extract details after retry, creating structured fallback from input")
                print(f"[EXTRACT_DETAILS] Both attempts returned empty — using structured fallback")
                # Create structured extracted details from input data (better than minimal)
                state.extracted_details = ExtractedDetails(
                    overview=f"{state.input_data.project_title}: {state.input_data.project_description}",
                    overview_details={
                        "confidence_level": f"{state.input_data.confidence_level}%",
                        "description": state.input_data.project_description or ""
                    },
                    scope={
                        "in_scope": [state.input_data.in_scope] if state.input_data.in_scope else [], 
                        "out_of_scope": [state.input_data.out_scope] if state.input_data.out_scope else []
                    },
                    assumptions=["Project assumptions to be refined during detailed analysis"],
                    issues_and_risks=[state.input_data.risks] if state.input_data.risks else ["Standard project risks to be assessed"],
                    vendors=["To be determined during analysis"],
                    markets=state.input_data.markets.split(',') if state.input_data.markets else ["General"],
                    it_teams=["Development Team", "Infrastructure Team"],
                    application_teams=["Application Development", "Quality Assurance"],
                    deployment_model="To be determined based on requirements",
                    confidence_level=f"{state.input_data.confidence_level}%"
                )
                state.status = ProcessingStatus.DETAILS_EXTRACTED
                state.error_message = None  # not a fatal error
                state.warning_message = (
                    "AI extraction returned no usable data after 2 attempts. "
                    "Fallback placeholder details were generated. "
                    "Please review and edit the details manually or resubmit with a more "
                    "detailed project description and supporting documents."
                )
                print(f"[EXTRACT_DETAILS] Created structured fallback details (warning set)")
            
            state.updated_at = datetime.now()
            
            # Save checkpoint after extraction
            await self.save_checkpoint(state.session_id, state)
            
        except Exception as e:
            print(f"[EXTRACT_DETAILS] EXCEPTION in extract_details_node: {e}")
            logger.error(f"Error extracting details: {e}")
            import traceback
            traceback.print_exc()
            # Create minimal extracted details as fallback even on error
            state.extracted_details = ExtractedDetails(
                overview=f"{state.input_data.project_title}: {state.input_data.project_description}",
                overview_details={},
                scope={"in_scope": [], "out_of_scope": []},
                assumptions=[],
                issues_and_risks=[],
                vendors=[],
                markets=[],
                it_teams=[],
                application_teams=[],
                deployment_model="",
                confidence_level="10%"
            )
            state.status = ProcessingStatus.DETAILS_EXTRACTED
            state.error_message = None  # not a fatal error
            state.warning_message = (
                f"An error occurred during detail extraction: {str(e)}. "
                "Minimal placeholder details were generated. Please review and edit manually "
                "or resubmit with more detailed input."
            )
            logger.info("Created fallback extracted details with warning_message")

        return state
    

    async def wait_user_review_node(self, state: WorkflowState) -> WorkflowState:
        """Step 4: Wait for user review and approval"""
        try:
            logger.info(f"Waiting for user review for project {state.project_id}")
            state.status = ProcessingStatus.USER_REVIEW_PENDING
            state.updated_at = datetime.now()
            
        except Exception as e:
            logger.error(f"Error in user review node: {e}")
            state.status = ProcessingStatus.ERROR
            state.error_message = str(e)
        
        return state
    
    def should_continue_after_review(self, state: WorkflowState) -> str:
        """Conditional logic for user review"""
        # Check if we've exceeded maximum review iterations
        if state.review_iteration >= state.max_review_iterations:
            logger.warning(f"Maximum review iterations ({state.max_review_iterations}) exceeded, auto-approving")
            return "continue"
            
        # Check for timeout (basic implementation - in production, implement proper timeout)
        from datetime import datetime, timedelta
        if state.updated_at and (datetime.now() - state.updated_at) > timedelta(hours=state.review_timeout_hours):
            logger.warning(f"Review timeout ({state.review_timeout_hours}h) exceeded, auto-approving")
            return "continue"
        
        # AUTO-CONTINUE MODE: For testing/automated workflows, auto-approve if no feedback provided
        # This allows the workflow to complete without manual intervention
        if state.user_feedback is None:
            logger.info("No user feedback provided, auto-continuing for workflow completion")
            return "continue"
        elif not isinstance(state.user_feedback, UserFeedback):
            logger.error("Invalid user feedback format, auto-continuing")
            return "continue"
        elif not state.user_feedback.validate_feedback():
            logger.error("Invalid user feedback content, auto-continuing")
            return "continue"
        elif state.user_feedback.approved:
            logger.info("User approved, continuing workflow")
            return "continue"
        else:
            logger.info("User requested revision")
            # Increment review iteration for revision tracking
            state.review_iteration += 1
            return "revise"
    
    async def generate_detailed_rom_node(self, state: WorkflowState) -> WorkflowState:
        """Generate detailed ROM breakdown"""
        try:
            logger.info(f"Generating detailed ROM for project {state.project_id}")
            
            # Ensure we have extracted details
            if not state.extracted_details:
                logger.error("No extracted details available for detailed ROM generation")
                raise ValueError("Extracted details required for detailed ROM generation")
            
            # Search for top 3 similar ROMs for reference - returns List[str] of full_text_content
            try:
                search_results = await search_similar_roms(
                    state.processed_input.consolidated_text if state.processed_input else f"{state.input_data.project_title}\n{state.input_data.project_description}",
                    top_k=3
                )
                # Store as empty list since we pass search_results (strings) directly to generate_detailed_rom
                state.similar_roms_list = []
            except Exception as search_err:
                logger.warning(f"Error searching similar ROMs: {search_err}, using empty list")
                state.similar_roms_list = []
                search_results = []
            
            # Generate detailed ROM - pass search_results (List[str]) directly
            detailed_rom_dict = await asyncio.to_thread(
                generate_detailed_rom,
                state.extracted_details.dict(),
                search_results  # Changed from list of dicts to list of strings
            )
            
            # Treat missing or empty items as a generation failure so the fallback fires
            if detailed_rom_dict and detailed_rom_dict.get("items"):
                detailed_rom = DetailedROM(**detailed_rom_dict)
                state.detailed_rom = detailed_rom
                state.status = ProcessingStatus.DETAILED_ROM_GENERATED
                logger.info(f"Detailed ROM generated with {len(detailed_rom.items)} items for project {state.project_id}")
            else:
                logger.warning(
                    f"generate_detailed_rom returned empty or missing items "
                    f"(dict={bool(detailed_rom_dict)}, items={detailed_rom_dict.get('items') if detailed_rom_dict else 'N/A'}). "
                    "Creating fallback ROM."
                )
                # Create a basic detailed ROM as fallback
                state.detailed_rom = DetailedROM(
                    items=[
                        DetailedROMItem(
                            s_no="1",
                            application_team="Development Team",
                            high_level_rom_k="$24K",
                            estimating_assumptions=f"Standard development practices for {state.input_data.project_title}"
                        ),
                        DetailedROMItem(
                            s_no="2", 
                            application_team="Quality Assurance Team",
                            high_level_rom_k="$5K",
                            estimating_assumptions="Standard testing and quality assurance procedures"
                        )
                    ],
                    total_cost="$29K"
                )
                state.status = ProcessingStatus.DETAILED_ROM_GENERATED
                logger.info(f"Fallback detailed ROM created for project {state.project_id}")
            
            state.updated_at = datetime.now()
            
        except Exception as e:
            logger.error(f"Error generating detailed ROM: {e}")
            # Create minimal detailed ROM as final fallback
            state.detailed_rom = DetailedROM(
                items=[
                    {
                        "category": "Project Work",
                        "description": f"Work for {state.input_data.project_title}",
                        "effort_hours": 100,
                        "hourly_rate": 100.0,
                        "cost": 10000.0,
                        "confidence_level": 5,
                        "assumptions": ["Basic estimate"],
                        "risks": []
                    }
                ],
                total_cost=10000.0,
                confidence_level=5,
                assumptions=["Minimal estimate due to processing error"],
                risks=["High uncertainty due to limited analysis"],
                contingency_percentage=50.0,
                final_cost_with_contingency=15000.0
            )
            state.status = ProcessingStatus.DETAILED_ROM_GENERATED
            logger.info("Created minimal detailed ROM as error fallback")
        
        return state
    
    async def wait_detailed_review_node(self, state: WorkflowState) -> WorkflowState:
        """Step 6: Wait for detailed ROM review"""
        try:
            logger.info(f"Waiting for detailed ROM review for project {state.project_id}")
            state.status = ProcessingStatus.DETAILED_ROM_REVIEW_PENDING
            state.updated_at = datetime.now()
            
        except Exception as e:
            logger.error(f"Error in detailed review node: {e}")
            state.status = ProcessingStatus.ERROR
            state.error_message = str(e)
        
        return state
    
    def should_continue_after_detailed_review(self, state: WorkflowState) -> str:
        """Conditional logic for detailed ROM review"""
        # Check if we've exceeded maximum review iterations
        if state.review_iteration >= state.max_review_iterations:
            logger.warning(f"Maximum detailed review iterations ({state.max_review_iterations}) exceeded, auto-approving")
            return "continue"
            
        # Check for timeout
        from datetime import datetime, timedelta
        if state.updated_at and (datetime.now() - state.updated_at) > timedelta(hours=state.review_timeout_hours):
            logger.warning(f"Detailed review timeout ({state.review_timeout_hours}h) exceeded, auto-approving")
            return "continue"
            
        # AUTO-CONTINUE MODE: For testing/automated workflows, auto-approve if no feedback provided
        # This allows the workflow to complete without manual intervention
        if state.user_feedback is None:
            logger.info("No detailed ROM feedback provided, auto-continuing for workflow completion")
            return "continue"
        elif not isinstance(state.user_feedback, UserFeedback):
            logger.error("Invalid detailed ROM feedback format, auto-continuing")
            return "continue"
        elif not state.user_feedback.validate_feedback():
            logger.error("Invalid detailed ROM feedback content, auto-continuing")
            return "continue"
        elif state.user_feedback.approved:
            logger.info("Detailed ROM approved, continuing to summary")
            return "continue"
        else:
            logger.info("Detailed ROM revision requested")
            # Increment review iteration for revision tracking
            state.review_iteration += 1
            return "revise"
    
    async def generate_summary_node(self, state: WorkflowState) -> WorkflowState:
        """Step 7: Generate final summary ROM"""
        try:
            logger.info(f"Generating summary ROM for project {state.project_id}")
            
            # Ensure we have detailed ROM
            if not state.detailed_rom:
                logger.error("No detailed ROM available for summary generation")
                raise ValueError("Detailed ROM required for summary generation")
            
            # Generate summary ROM
            summary_dict = await asyncio.to_thread(
                generate_summary_rom,
                state.detailed_rom.dict(),
                state.extracted_details.dict() if state.extracted_details else {}
            )
            
            if summary_dict:
                summary_rom = SummaryROM(**summary_dict)
                tracker_text = self._build_estimation_tracker_text(state)
                if tracker_text:
                    # Store lineage in new dedicated field (not in executive_summary)
                    summary_rom.estimate_lineage = tracker_text
                state.summary_rom = summary_rom
                state.status = ProcessingStatus.FINAL_SUMMARY_GENERATED
                logger.info(f"Summary ROM generated for project {state.project_id}")
            else:
                logger.warning("Failed to generate summary ROM via LLM, creating fallback")
                # Create a basic summary ROM as fallback
                state.summary_rom = SummaryROM(
                    name=state.input_data.project_title,
                    description=state.input_data.project_description,
                    rom_confidence_level=state.input_data.confidence_level,
                    total_cost_estimate=state.detailed_rom.final_cost_with_contingency or state.detailed_rom.total_cost,
                    assumptions=state.detailed_rom.assumptions or ["Standard project assumptions"],
                    risks=state.detailed_rom.risks or ["Standard project risks"],
                    summary_breakdown={
                        "development": state.detailed_rom.total_cost * 0.7,
                        "testing": state.detailed_rom.total_cost * 0.2,
                        "management": state.detailed_rom.total_cost * 0.1
                    },
                    next_steps=[
                        "Finalize project requirements",
                        "Begin detailed planning phase",
                        "Confirm resource allocation"
                    ]
                )
                state.status = ProcessingStatus.FINAL_SUMMARY_GENERATED
                logger.info(f"Fallback summary ROM created for project {state.project_id}")
            
            state.updated_at = datetime.now()
            
        except Exception as e:
            logger.error(f"Error generating summary ROM: {e}")
            # Create minimal summary ROM as final fallback
            state.summary_rom = SummaryROM(
                name=state.input_data.project_title,
                description=state.input_data.project_description or "Project summary not available",
                rom_confidence_level=5,
                total_cost_estimate=50000.0,
                assumptions=["Minimal estimate due to processing error"],
                risks=["High uncertainty due to limited analysis"],
                summary_breakdown={"total": 50000.0},
                next_steps=["Review project requirements", "Conduct detailed analysis"]
            )
            state.status = ProcessingStatus.FINAL_SUMMARY_GENERATED
            logger.info("Created minimal summary ROM as error fallback")
        
        return state
    
    async def save_final_results_node(self, state: WorkflowState) -> WorkflowState:
        """Step 8: Save final results to blob storage"""
        try:
            logger.info(f"Saving final results for project {state.project_id}")
            
            # Prepare final JSON output with UUID conversion
            final_output = {
                "project_id": str(state.project_id),
                "project_title": state.input_data.project_title,
                "session_id": state.session_id,
                "created_at": state.created_at.isoformat(),
                "updated_at": state.updated_at.isoformat()
            }
            
            # Handle nested models with UUID conversion
            if state.processed_input:
                processed_input_dict = state.processed_input.dict()
                if processed_input_dict.get("project_id") and isinstance(processed_input_dict["project_id"], uuid.UUID):
                    processed_input_dict["project_id"] = str(processed_input_dict["project_id"])
                final_output["processed_input"] = processed_input_dict
            else:
                final_output["processed_input"] = None
                
            if state.extracted_details:
                final_output["extracted_details"] = state.extracted_details.dict()
            else:
                final_output["extracted_details"] = None
                
            if state.detailed_rom:
                final_output["detailed_rom"] = state.detailed_rom.dict()
            else:
                final_output["detailed_rom"] = None
                
            if state.summary_rom:
                final_output["summary_rom"] = state.summary_rom.dict()
            else:
                final_output["summary_rom"] = None
                
            if state.similar_rom:
                similar_rom_dict = state.similar_rom.dict()
                if similar_rom_dict.get("project_id") and isinstance(similar_rom_dict["project_id"], uuid.UUID):
                    similar_rom_dict["project_id"] = str(similar_rom_dict["project_id"])
                final_output["similar_rom_reference"] = similar_rom_dict
            else:
                final_output["similar_rom_reference"] = None
                
            # Convert any remaining UUIDs to strings
            def convert_uuids_to_str(obj):
                if isinstance(obj, dict):
                    for key, value in list(obj.items()):
                        if isinstance(value, uuid.UUID):
                            obj[key] = str(value)
                        elif isinstance(value, dict):
                            convert_uuids_to_str(value)
                        elif isinstance(value, list):
                            for i, item in enumerate(value):
                                if isinstance(item, uuid.UUID):
                                    value[i] = str(item)
                                elif isinstance(item, dict):
                                    convert_uuids_to_str(item)
            
            # Apply UUID conversion to the entire output
            convert_uuids_to_str(final_output)
            
            # Save to blob storage
            blob_path = f"rom/{str(state.project_id)}.json"
            saved = await save_to_blob(json.dumps(final_output, indent=2), blob_path)
            
            if saved:
                state.status = ProcessingStatus.COMPLETED
                logger.info(f"Results saved successfully for project {state.project_id}")
            else:
                raise ValueError("Failed to save to blob storage")
            
            state.updated_at = datetime.now()
            
        except Exception as e:
            logger.error(f"Error saving final results: {e}")
            # Always mark as completed even if save fails, so workflow completes
            state.status = ProcessingStatus.COMPLETED
            logger.info(f"Workflow marked as completed despite save error for project {state.project_id}")
        
        return state
    
    async def invoke_workflow(self, input_data: ROMInputData, custom_session_id: str = None) -> WorkflowState:
        """Start the ROM processing workflow"""
        try:
            # Use provided session ID or generate new one
            session_id = custom_session_id if custom_session_id else str(uuid.uuid4())
            logger.info(f"Invoking workflow for session: {session_id}, project: {input_data.project_id}")
            
            # Create initial state with all required fields
            initial_state = WorkflowState(
                project_id=input_data.project_id,
                session_id=session_id,
                input_data=input_data,
                status=ProcessingStatus.INITIATED,
                created_at=datetime.now(),
                updated_at=datetime.now()
            )
            
            # Configure the graph with recursion limit and thread ID
            config = {
                "configurable": {"thread_id": session_id},
                "recursion_limit": getattr(global_config, 'WORKFLOW_RECURSION_LIMIT', 50)  # Make configurable
            }
            
            # Save initial state explicitly to ensure it exists in DB
            try:
                await self.save_checkpoint(session_id, initial_state)
                logger.info(f"Initial state saved for session {session_id}")
            except Exception as save_err:
                logger.error(f"Failed to save initial state: {save_err}")
            
            # Invoke the workflow
            result = await self.graph.ainvoke(initial_state, config)
            logger.info(f"Workflow completed for {session_id}, extracting result state")
            logger.info(f"Raw result type: {type(result)}")
            logger.info(f"Raw result keys: {list(result.keys()) if isinstance(result, dict) else 'Not a dict'}")
            
            # Handle potential types of results
            final_state = None
            
            # For LangGraph, the result should be a dict with the final state
            if isinstance(result, dict):
                try:
                    # The result dict should contain all the state fields
                    final_state = WorkflowState(**result)
                    logger.info(f"Successfully converted dict to WorkflowState with status: {final_state.status}")
                except Exception as dict_err:
                    logger.error(f"Error converting dict to WorkflowState: {dict_err}")
                    # Try to get the last checkpoint from MongoDB
                    logger.info("Attempting to retrieve final state from checkpoint...")
                    try:
                        checkpoint = await self.get_checkpoint(session_id)
                        if checkpoint:
                            final_state = checkpoint
                            logger.info(f"Retrieved final state from checkpoint with status: {final_state.status}")
                        else:
                            final_state = initial_state
                            logger.warning("No checkpoint found, using initial state")
                    except Exception as checkpoint_err:
                        logger.error(f"Error retrieving checkpoint: {checkpoint_err}")
                        final_state = initial_state
            
            # Extract the WorkflowState from the result - simplified logic
            elif hasattr(result, 'values') and callable(result.values):
                try:
                    values = result.values()
                    if isinstance(values, WorkflowState):
                        final_state = values
                    elif isinstance(values, dict):
                        final_state = WorkflowState(**values)
                    else:
                        logger.warning(f"Unexpected values type: {type(values)}")
                        final_state = initial_state
                    logger.info(f"Extracted state from callable values with status: {final_state.status}")
                except Exception as values_err:
                    logger.error(f"Error extracting callable values: {values_err}")
                    final_state = initial_state
            
            elif isinstance(result, WorkflowState):
                # If result is already a WorkflowState, use it
                final_state = result
                logger.info(f"Using direct result as state with status: {final_state.status}")
            
            else:
                # If we couldn't determine the type, try to get from checkpoint
                logger.warning(f"Could not extract valid state from result of type {type(result)}, trying checkpoint")
                try:
                    checkpoint = await self.get_checkpoint(session_id)
                    if checkpoint:
                        final_state = checkpoint
                        logger.info(f"Retrieved final state from checkpoint with status: {final_state.status}")
                    else:
                        final_state = initial_state
                        logger.warning("No checkpoint found, using initial state")
                except Exception as checkpoint_err:
                    logger.error(f"Error retrieving checkpoint: {checkpoint_err}")
                    final_state = initial_state
                final_state = initial_state
            
            # Ensure session_id is consistent and exists
            if not hasattr(final_state, 'session_id') or final_state.session_id != session_id:
                logger.warning(f"Session ID missing or mismatched: {getattr(final_state, 'session_id', 'None')} vs {session_id}, using original")
                if hasattr(final_state, '__dict__'):
                    final_state.__dict__['session_id'] = session_id
                elif isinstance(final_state, dict):
                    final_state['session_id'] = session_id
            
            # Final verification - ensure we return a proper WorkflowState object
            if not isinstance(final_state, WorkflowState):
                logger.warning(f"Final state is not a WorkflowState object, creating one with original session_id")
                # Create a minimal WorkflowState with the correct session_id
                return WorkflowState(
                    project_id=input_data.project_id,
                    session_id=session_id,
                    input_data=input_data,
                    status=getattr(final_state, 'status', ProcessingStatus.INITIATED),
                    created_at=datetime.now(),
                    updated_at=datetime.now()
                )
            
            # Final verification
            logger.info(f"Workflow completed successfully for {session_id}")
            return final_state
            
        except Exception as e:
            logger.error(f"Error invoking workflow: {e}")
            # Return a basic error state instead of raising
            return WorkflowState(
                project_id=input_data.project_id,
                session_id=custom_session_id or str(uuid.uuid4()),
                input_data=input_data,
                status=ProcessingStatus.ERROR,
                error_message=f"Workflow execution failed: {str(e)}",
                created_at=datetime.now(),
                updated_at=datetime.now()
            )
    
    async def get_state(self, session_id: str) -> WorkflowState:
        """Get the current state of a workflow session - simple and robust"""
        
        if not session_id:
            logger.error("No session_id provided")
            return self._create_error_state("", "No session_id provided")

        logger.info(f"Getting state for session: {session_id}")
        print(f"[GET_STATE] Starting retrieval for session: {session_id}")

        try:
            # Try to get checkpoint directly from MongoDB
            doc = self.checkpointer.collection.find_one(
                {"thread_id": session_id},
                sort=[("created_at", -1)]
            )
            
            print(f"[GET_STATE] Found document: {'YES' if doc else 'NO'}")
            if doc:
                print(f"[GET_STATE] Document keys: {list(doc.keys())}")

            if not doc:
                logger.warning(f"No checkpoint found for session: {session_id}")
                print(f"[GET_STATE] No checkpoint found, returning error state")
                return self._create_error_state(session_id, "No valid state found")            # Try to extract state from checkpoint_data
            if "checkpoint_data" not in doc:
                logger.warning(f"No checkpoint_data found in document for session: {session_id}")
                print(f"[GET_STATE] No checkpoint_data found, returning error state")
                return self._create_error_state(session_id, "Corrupted checkpoint data")

            checkpoint_data = doc["checkpoint_data"]
            print(f"[GET_STATE] Checkpoint data type: {type(checkpoint_data)}")
            print(f"[GET_STATE] Checkpoint data keys: {list(checkpoint_data.keys()) if isinstance(checkpoint_data, dict) else 'NOT_DICT'}")
            
            # Get the saved state directly from checkpoint_data
            if isinstance(checkpoint_data, dict) and 'state' in checkpoint_data:
                saved_state_dict = checkpoint_data['state']
                print(f"[GET_STATE] Found saved state dict with keys: {list(saved_state_dict.keys())}")
                print(f"[GET_STATE] Raw status from DB: {saved_state_dict.get('status')}")
                
                # Convert the saved state dict back to WorkflowState
                try:
                    # Convert string UUIDs back to UUID objects
                    if 'project_id' in saved_state_dict and isinstance(saved_state_dict['project_id'], str):
                        saved_state_dict['project_id'] = uuid.UUID(saved_state_dict['project_id'])
                    
                    # Convert datetime strings back to datetime objects
                    if 'created_at' in saved_state_dict and isinstance(saved_state_dict['created_at'], str):
                        saved_state_dict['created_at'] = datetime.fromisoformat(saved_state_dict['created_at'])
                    if 'updated_at' in saved_state_dict and isinstance(saved_state_dict['updated_at'], str):
                        saved_state_dict['updated_at'] = datetime.fromisoformat(saved_state_dict['updated_at'])
                    
                    # Convert status string back to enum
                    if 'status' in saved_state_dict and isinstance(saved_state_dict['status'], str):
                        status_str = saved_state_dict['status']
                        print(f"[GET_STATE] Converting status: '{status_str}'")
                        # Find the matching enum value by comparing the value
                        for ps in ProcessingStatus:
                            if ps.value == status_str:
                                saved_state_dict['status'] = ps
                                print(f"[GET_STATE] Matched status: {ps}")
                                break
                        else:
                            print(f"[GET_STATE] Warning: Unknown status '{status_str}', using ERROR")
                            saved_state_dict['status'] = ProcessingStatus.ERROR
                    
                    # Reconstruct nested objects if they exist
                    if 'input_data' in saved_state_dict and saved_state_dict['input_data']:
                        input_data_dict = saved_state_dict['input_data']
                        if 'project_id' in input_data_dict and isinstance(input_data_dict['project_id'], str):
                            input_data_dict['project_id'] = uuid.UUID(input_data_dict['project_id'])
                        saved_state_dict['input_data'] = ROMInputData(**input_data_dict)
                    
                    if 'processed_input' in saved_state_dict and saved_state_dict['processed_input']:
                        saved_state_dict['processed_input'] = ProcessedInput(**saved_state_dict['processed_input'])
                    
                    # Create the WorkflowState object
                    result_state = WorkflowState(**saved_state_dict)
                    print(f"[GET_STATE] Successfully reconstructed state with status: {result_state.status}")
                    return result_state
                    
                except Exception as e:
                    logger.error(f"Error deserializing saved state: {e}")
                    print(f"[GET_STATE] Deserialization error: {e}")
                    return self._create_error_state(session_id, f"Failed to deserialize state: {str(e)}")
            
            else:
                logger.warning(f"Invalid checkpoint data format for session: {session_id}")
                print(f"[GET_STATE] Invalid checkpoint data format")
                return self._create_error_state(session_id, "Invalid checkpoint data format")
            
        except Exception as e:
            logger.error(f"Error retrieving state for session {session_id}: {e}")
            return self._create_error_state(session_id, f"Database error: {str(e)}")
    
    def _extract_state_from_checkpoint(self, checkpoint_data) -> dict:
        """Extract state data from various checkpoint formats"""
        print(f"[EXTRACT_STATE] Checkpoint data type: {type(checkpoint_data)}")
        try:
            # Handle binary/pickled data
            if isinstance(checkpoint_data, bytes):
                print(f"[EXTRACT_STATE] Processing bytes data")
                import pickle
                unpickled_data = pickle.loads(checkpoint_data)
                if isinstance(unpickled_data, dict) and 'channel_values' in unpickled_data:
                    print(f"[EXTRACT_STATE] Found channel_values in unpickled data")
                    return unpickled_data['channel_values']
                print(f"[EXTRACT_STATE] Returning unpickled data as-is")
                return unpickled_data if isinstance(unpickled_data, dict) else None
            
            # Handle dict data
            elif isinstance(checkpoint_data, dict):
                print(f"[EXTRACT_STATE] Processing dict data with keys: {list(checkpoint_data.keys())}")
                if 'channel_values' in checkpoint_data:
                    print(f"[EXTRACT_STATE] Found channel_values in dict")
                    return checkpoint_data['channel_values']
                if 'state' in checkpoint_data:
                    print(f"[EXTRACT_STATE] Found state in dict")
                    return checkpoint_data['state']
                print(f"[EXTRACT_STATE] Returning dict data as-is")
                return checkpoint_data
            
            else:
                logger.warning(f"Unknown checkpoint_data format: {type(checkpoint_data)}")
                print(f"[EXTRACT_STATE] Unknown format, returning None")
                return None
                
        except Exception as e:
            logger.error(f"Error extracting state from checkpoint: {e}")
            return None
    
    def _reconstruct_workflow_state(self, state_data: dict, session_id: str, created_at=None) -> WorkflowState:
        """Reconstruct WorkflowState from parsed state data"""
        try:
            # Extract basic fields with defaults
            project_id = state_data.get("project_id")
            if isinstance(project_id, str):
                project_id = uuid.UUID(project_id)
            elif not isinstance(project_id, uuid.UUID):
                project_id = uuid.uuid4()
            
            # Handle input_data reconstruction
            input_data_dict = state_data.get("input_data", {})
            if input_data_dict:
                if "project_id" not in input_data_dict:
                    input_data_dict["project_id"] = project_id
                elif isinstance(input_data_dict["project_id"], str):
                    input_data_dict["project_id"] = uuid.UUID(input_data_dict["project_id"])
                input_data_obj = ROMInputData(**input_data_dict)
            else:
                # Create minimal input_data
                input_data_obj = ROMInputData(
                    project_id=project_id,
                    project_title="Recovered Project",
                    project_description="State recovered from database",
                    confidence_level=10
                )
            
            # Handle status conversion properly
            status_value = state_data.get("status", ProcessingStatus.PROCESSING)
            print(f"[RECONSTRUCT] Raw status from DB: '{status_value}' (type: {type(status_value)})")
            
            if isinstance(status_value, str):
                # Convert string status back to enum - ProcessingStatus values are lowercase
                try:
                    # Direct enum lookup by value
                    for ps in ProcessingStatus:
                        if ps.value == status_value:
                            status = ps
                            print(f"[RECONSTRUCT] Successfully matched '{status_value}' to {status}")
                            break
                    else:
                        logger.warning(f"Unknown status string: '{status_value}', defaulting to PROCESSING")
                        status = ProcessingStatus.PROCESSING
                        print(f"[RECONSTRUCT] No match found for '{status_value}', using default: {status}")
                except Exception as e:
                    logger.warning(f"Error converting status '{status_value}': {e}")
                    status = ProcessingStatus.PROCESSING
                    print(f"[RECONSTRUCT] Error converting status, using default: {status}")
            elif isinstance(status_value, ProcessingStatus):
                status = status_value
                print(f"[RECONSTRUCT] Status is already enum: {status}")
            else:
                status = ProcessingStatus.PROCESSING
                print(f"[RECONSTRUCT] Unknown status type, using default: {status}")
            
            # Build base WorkflowState
            workflow_state = WorkflowState(
                project_id=project_id,
                session_id=session_id,
                status=status,
                input_data=input_data_obj,
                review_iteration=state_data.get("review_iteration", 0),
                error_message=state_data.get("error_message"),
                created_at=created_at or datetime.now(),
                updated_at=datetime.now()
            )
            
            # Add optional fields if they exist
            optional_fields = [
                ("processed_input", ProcessedInput),
                ("similar_rom", SimilarROM),
                ("extracted_details", ExtractedDetails),
                ("user_feedback", UserFeedback),
                ("detailed_rom", DetailedROM),
                ("summary_rom", SummaryROM)
            ]
            
            for field_name, field_class in optional_fields:
                if field_name in state_data and state_data[field_name]:
                    try:
                        field_data = state_data[field_name]
                        if isinstance(field_data, dict):
                            setattr(workflow_state, field_name, field_class(**field_data))
                    except Exception as field_err:
                        logger.warning(f"Could not reconstruct {field_name}: {field_err}")
            
            # Handle similar_roms_list
            if "similar_roms_list" in state_data and isinstance(state_data["similar_roms_list"], list):
                try:
                    similar_roms = []
                    for rom_data in state_data["similar_roms_list"]:
                        if isinstance(rom_data, dict):
                            similar_roms.append(SimilarROM(**rom_data))
                    workflow_state.similar_roms_list = similar_roms
                except Exception as list_err:
                    logger.warning(f"Could not reconstruct similar_roms_list: {list_err}")
            
            logger.info(f"Successfully reconstructed WorkflowState for session: {session_id}")
            return workflow_state
            
        except Exception as e:
            logger.error(f"Failed to reconstruct WorkflowState: {e}")
            return self._create_error_state(session_id, f"State reconstruction failed: {str(e)}")
    
    def _create_error_state(self, session_id: str, error_message: str) -> WorkflowState:
        """Create a standardized error state"""
        return WorkflowState(
            project_id=uuid.uuid4(),
            session_id=session_id,
            status=ProcessingStatus.ERROR,
            error_message=error_message,
            input_data=ROMInputData(
                project_id=uuid.uuid4(),
                project_title="Error State",
                project_description=f"Error: {error_message}",
                confidence_level=10
            ),
            review_iteration=0,
            created_at=datetime.now(),
            updated_at=datetime.now()
        )
    
    async def save_checkpoint(self, session_id: str, state: WorkflowState) -> bool:
        """Manually save a checkpoint to persistent storage"""
        try:
            print(f"[SAVE_CHECKPOINT] Starting save for session: {session_id}")
            config = {"configurable": {"thread_id": session_id}}
            
            # Get state dict
            state_dict = state.dict()
            print(f"[SAVE_CHECKPOINT] State dict keys: {list(state_dict.keys())}")
            print(f"[SAVE_CHECKPOINT] State status: {state_dict.get('status')}")
            
            # Convert UUIDs and datetimes to strings for JSON serialization using a proper default handler
            def default_handler(obj):
                if isinstance(obj, uuid.UUID):
                    return str(obj)
                elif isinstance(obj, datetime):
                    return obj.isoformat()
                raise TypeError(f"Object of type {type(obj)} is not JSON serializable")
            
            # First convert to JSON string with UUID handler, then back to dict
            state_json = json.dumps(state_dict, default=default_handler)
            state_copy = json.loads(state_json)
            
            # Create checkpoint dict with state copy that has UUID-safe values
            checkpoint = {
                "state": state_copy,
                "id": session_id
            }
            
            print(f"[SAVE_CHECKPOINT] Created checkpoint with keys: {list(checkpoint.keys())}")
            
            # Use the put method directly with all required parameters
            await self.checkpointer.aput(config, checkpoint)
            
            print(f"[SAVE_CHECKPOINT] Successfully saved checkpoint for session {session_id}")
            logger.debug(f"Checkpoint saved for session {session_id}")
            return True
            
        except Exception as e:
            print(f"[SAVE_CHECKPOINT] ERROR saving checkpoint: {e}")
            logger.error(f"Error saving checkpoint: {e}")
            return False
    
    async def delete_state(self, session_id: str) -> bool:
        """Delete a workflow session and all associated data from persistent storage"""
        try:
            print(f"[DELETE_STATE] Starting deletion for session: {session_id}")
            
            # Delete all checkpoints for this session from MongoDB
            result = self.checkpointer.collection.delete_many({"thread_id": session_id})
            
            deleted_count = result.deleted_count if result else 0
            print(f"[DELETE_STATE] Deleted {deleted_count} checkpoint documents for session {session_id}")
            
            if deleted_count > 0:
                logger.info(f"Successfully deleted {deleted_count} checkpoints for session {session_id}")
                return True
            else:
                logger.warning(f"No checkpoints found to delete for session {session_id}")
                return False
                
        except Exception as e:
            print(f"[DELETE_STATE] ERROR deleting session: {e}")
            logger.error(f"Error deleting session {session_id}: {e}")
            return False
    
    async def get_checkpoint(self, session_id: str) -> Optional[WorkflowState]:
        """Get the latest checkpoint from MongoDB"""
        try:
            # Get the latest document from MongoDB by session_id
            doc = self.checkpointer.collection.find_one(
                {"thread_id": session_id},
                sort=[("checkpoint_ns", -1), ("checkpoint_id", -1)]
            )
            
            if not doc:
                logger.warning(f"No checkpoint found for session {session_id}")
                return None
            
            # Extract the state from the checkpoint document
            if 'channel_values' in doc:
                channel_values = doc['channel_values']
                if isinstance(channel_values, dict):
                    # Try to convert to WorkflowState
                    return WorkflowState(**channel_values)
            
            return None
            
        except Exception as e:
            logger.error(f"Error retrieving checkpoint: {e}")
            return None
    
    async def list_session_history(self, session_id: str) -> List[Dict[str, Any]]:
        """Get complete history of checkpoints for a session"""
        try:
            config = {"configurable": {"thread_id": session_id}}
            history = []
            
            for config_item, checkpoint in self.checkpointer.list(config):
                history.append({
                    "checkpoint_id": checkpoint.get("id"),
                    "timestamp": config_item.get("created_at"),
                    "status": checkpoint.get("values", {}).get("status"),
                    "step": checkpoint.get("next", ["unknown"])[0] if checkpoint.get("next") else "completed"
                })
            
            return history
            
        except Exception as e:
            logger.error(f"Error getting session history: {e}")
            return []
    
    async def update_state_with_feedback2(self, session_id: str, user_feedback: Dict[str, Any]) -> WorkflowState:
        """Update workflow state with user feedback"""
        try:
            config = {"configurable": {"thread_id": session_id}}
            current_state = self.graph.get_state(config).values
            
            # Update state with feedback

            current_state.user_feedback = user_feedback
            current_state.review_iteration += 1
            current_state.updated_at = datetime.now()
            
            print("Check 11111\n")
            # If feedback contains changes, incorporate them
            if not user_feedback.get('approved', False) and user_feedback.get('feedback'):
                print("Check 22222", current_state.status, '\n')
                if current_state.status == ProcessingStatus.USER_REVIEW_PENDING:
                    # Update extracted details based on feedback
                    updated_details = incorporate_user_feedback(
                        current_state.extracted_details.dict(),
                        user_feedback['feedback']
                    )
                    current_state.extracted_details = ExtractedDetails(**updated_details)
                elif current_state.status == ProcessingStatus.DETAILED_ROM_APPROVED:
                    # Update detailed ROM based on feedback
                    updated_rom = incorporate_user_feedback(
                        current_state.detailed_rom.dict(),
                        user_feedback['feedback']
                    )
                    current_state.detailed_rom = DetailedROM(**updated_rom)
            
            # Continue workflow
            result = await self.graph.ainvoke(current_state, config)
            return result
            
        except Exception as e:
            logger.error(f"Error updating state with feedback: {e}")
            raise


    async def update_state_with_feedback(self, session_id: str, user_feedback: Dict[str, Any]) -> WorkflowState:
        """Update workflow state with user feedback"""
        try:
            logger.info(f"Updating state with feedback for session: {session_id}")
            print(f"[UPDATE_FEEDBACK] Starting feedback processing for session: {session_id}")
            print(f"[UPDATE_FEEDBACK] User feedback: {user_feedback}")
            
            # Get current state
            current_state = await self.get_state(session_id)
            if not current_state:
                logger.error(f"No current state found for session: {session_id}")
                raise ValueError(f"No current state found for session: {session_id}")
            
            print(f"[UPDATE_FEEDBACK] Current status: {current_state.status}")
            
            # Create user feedback object
            feedback_obj = UserFeedback(**user_feedback)
            current_state.user_feedback = feedback_obj
            current_state.review_iteration += 1
            current_state.updated_at = datetime.now()
            
            # Process feedback based on current status
            if current_state.status == ProcessingStatus.USER_REVIEW_PENDING:
                if current_state.user_feedback and not current_state.user_feedback.approved:
                    print(f"[UPDATE_FEEDBACK] Processing extracted details feedback")
                    print(f"[UPDATE_FEEDBACK] Feedback text: '{current_state.user_feedback.feedback}'")
                    
                    if current_state.extracted_details:
                        try:
                            # Get current extracted details as dict
                            current_details_dict = current_state.extracted_details.dict()
                            print(f"[UPDATE_FEEDBACK] Current details keys: {list(current_details_dict.keys())}")
                            
                            # Apply user feedback to extracted details with status
                            updated_details_dict = incorporate_user_feedback(
                                current_details_dict,
                                current_state.user_feedback.feedback,
                                status="details_extracted"  # Pass the status
                            )
                            
                            print(f"[UPDATE_FEEDBACK] Updated details keys: {list(updated_details_dict.keys())}")
                            
                            # Update the state with modified details
                            current_state.extracted_details = ExtractedDetails(**updated_details_dict)
                            current_state.status = ProcessingStatus.DETAILS_EXTRACTED
                            current_state.updated_at = datetime.now()
                            
                            print(f"[UPDATE_FEEDBACK] Successfully updated extracted details")
                            
                        except Exception as feedback_error:
                            print(f"[UPDATE_FEEDBACK] Error applying extracted details feedback: {feedback_error}")
                            logger.error(f"Error applying extracted details feedback: {feedback_error}")
                            # Keep original state if feedback fails
                    else:
                        print(f"[UPDATE_FEEDBACK] No extracted details found to update")
                else:
                    # User approved, move to next stage
                    current_state.status = ProcessingStatus.DETAILS_EXTRACTED
                    print(f"[UPDATE_FEEDBACK] User approved extracted details")
            
            elif current_state.status == ProcessingStatus.DETAILED_ROM_REVIEW_PENDING:
                if current_state.user_feedback and not current_state.user_feedback.approved:
                    print(f"[UPDATE_FEEDBACK] Processing detailed ROM feedback")
                    print(f"[UPDATE_FEEDBACK] Feedback text: '{current_state.user_feedback.feedback}'")
                    
                    if current_state.detailed_rom:
                        try:
                            # Get current detailed ROM as dict
                            current_rom_dict = current_state.detailed_rom.dict()
                            print(f"[UPDATE_FEEDBACK] Current ROM items: {len(current_rom_dict.get('items', []))}")
                            print(f"[UPDATE_FEEDBACK] Current ROM total: {current_rom_dict.get('total_cost', 'N/A')}")
                            
                            # Apply user feedback to detailed ROM with status
                            updated_rom_dict = incorporate_user_feedback(
                                current_rom_dict,
                                current_state.user_feedback.feedback,
                                status="detailed_rom_generated"  # Pass the status
                            )
                            
                            print(f"[UPDATE_FEEDBACK] Updated ROM items: {len(updated_rom_dict.get('items', []))}")
                            print(f"[UPDATE_FEEDBACK] Updated ROM total: {updated_rom_dict.get('total_cost', 'N/A')}")
                            
                            # Update the state with modified ROM
                            current_state.detailed_rom = DetailedROM(**updated_rom_dict)
                            current_state.status = ProcessingStatus.DETAILED_ROM_GENERATED
                            current_state.updated_at = datetime.now()
                            
                            print(f"[UPDATE_FEEDBACK] Successfully updated detailed ROM")
                            
                        except Exception as feedback_error:
                            print(f"[UPDATE_FEEDBACK] Error applying detailed ROM feedback: {feedback_error}")
                            logger.error(f"Error applying detailed ROM feedback: {feedback_error}")
                            # Keep original state if feedback fails
                    else:
                        print(f"[UPDATE_FEEDBACK] No detailed ROM found to update")
                else:
                    # User approved, move to next stage
                    current_state.status = ProcessingStatus.DETAILED_ROM_GENERATED
                    print(f"[UPDATE_FEEDBACK] User approved detailed ROM")
            
            else:
                print(f"[UPDATE_FEEDBACK] No feedback processing needed for status: {current_state.status}")
                logger.warning(f"Unexpected status for feedback processing: {current_state.status}")
            
            # Save updated state to database
            save_success = await self.save_checkpoint(session_id, current_state)
            if save_success:
                print(f"[UPDATE_FEEDBACK] Successfully saved updated state")
            else:
                print(f"[UPDATE_FEEDBACK] Failed to save updated state")
            
            # Continue workflow from the updated state
            config = {"configurable": {"thread_id": session_id}}
            
            try:
                # Resume workflow execution from current state
                print(f"[UPDATE_FEEDBACK] Resuming workflow from status: {current_state.status}")
                result = await self.graph.ainvoke(current_state, config)
                
                # Extract final state from result
                if isinstance(result, dict):
                    final_state = WorkflowState(**result)
                elif hasattr(result, 'values') and callable(result.values):
                    values = result.values()
                    if isinstance(values, WorkflowState):
                        final_state = values
                    elif isinstance(values, dict):
                        final_state = WorkflowState(**values)
                    else:
                        final_state = current_state
                else:
                    final_state = current_state
                
                print(f"[UPDATE_FEEDBACK] Workflow resumed successfully, final status: {final_state.status}")
                return final_state
                
            except Exception as workflow_error:
                print(f"[UPDATE_FEEDBACK] Error resuming workflow: {workflow_error}")
                logger.error(f"Error resuming workflow: {workflow_error}")
                # Return current state if workflow resume fails
                return current_state
            
        except Exception as e:
            logger.error(f"Error updating state with feedback: {e}")
            print(f"[UPDATE_FEEDBACK] Critical error: {e}")
            import traceback
            traceback.print_exc()
            raise


# Global workflow instance
rom_workflow = ROMWorkflow()

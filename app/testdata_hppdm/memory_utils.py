"""
Memory tracking and cleanup utilities for HPPDM test data generation.

This module provides functions for:
- Logging memory usage with psutil
- Tracking memory changes between checkpoints
- Cleaning up DataFrames, blob clients, and LangChain objects
- Global memory cleanup targeting all problematic objects
- Post-request cleanup for preventing memory leaks
"""

import os
import gc
import sys
import asyncio
import logging
import threading
from typing import Dict, Any, Optional, Callable
import psutil
import pandas as pd

# Setup memory tracking logger — console handler so output is always visible
memory_logger = logging.getLogger('memory_tracker')
memory_logger.setLevel(logging.INFO)
if not memory_logger.handlers:
    _mem_handler = logging.StreamHandler()
    _mem_handler.setLevel(logging.INFO)
    _mem_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    memory_logger.addHandler(_mem_handler)
memory_logger.propagate = False  # don't double-log to root (file) handler

# Thread lock for safe memory cleanup
cleanup_lock = threading.Lock()

# Memory tracking with diff from previous point
last_memory_usage = 0


def log_memory_usage(label: str = "Current memory usage") -> float:
    """
    Log the current memory usage with a descriptive label.
    
    Args:
        label: Descriptive label for this memory checkpoint
        
    Returns:
        Current memory usage in MB
    """
    process = psutil.Process(os.getpid())
    memory_info = process.memory_info()
    memory_mb = memory_info.rss / 1024 / 1024  # Convert to MB
    memory_logger.info(f"{label}: {memory_mb:.2f} MB")
    return memory_mb


def track_memory_usage(label: str = "Memory checkpoint", force_gc: bool = False) -> float:
    """
    Track memory usage and show difference from last check.
    
    Args:
        label: Descriptive label for this memory checkpoint
        force_gc: Whether to force garbage collection
        
    Returns:
        Current memory usage in MB
    """
    global last_memory_usage
    
    # Get current memory usage
    current_usage = log_memory_usage(label)
    
    # Force garbage collection if memory exceeds 400 MB threshold or if explicitly requested
    if current_usage > 400 or force_gc:
        # More aggressive GC when significantly over threshold
        if current_usage > 400:  # If over threshold
            # Multiple collection runs on all generations
            for i in range(3):
                gc.collect(i)
                
            memory_logger.info(f"Performed aggressive garbage collection - Memory was {current_usage:.2f} MB")
        else:
            # Standard collection when force_gc=True
            gc.collect()
            
        if current_usage > 450:  # Warning threshold
            memory_logger.warning(f"HIGH MEMORY USAGE - Memory exceeded 450 MB: {current_usage:.2f} MB")
            # Get updated memory usage after forced collection
            current_usage = log_memory_usage("After forced garbage collection")
    
    diff = current_usage - last_memory_usage
    if last_memory_usage > 0:  # Skip the first call
        memory_logger.info(f"Memory change: {diff:.2f} MB ({'+' if diff >= 0 else ''}{diff/last_memory_usage*100:.1f}%)")
    
    last_memory_usage = current_usage
    return current_usage


def cleanup_request_memory(local_vars: Dict[str, Any]) -> None:
    """
    Aggressively cleans memory for large DataFrames and blob clients after request completion or failure.
    
    Args:
        local_vars: The locals() dict from the calling scope
    """
    try:
        # List of variable names to clean up
        var_names = [
            'df_result_all', 'df_csv', 'sample_data', 'parsed_json', 'sql_df',
            'batch_data', 'chunk', 'defect_chain', 'test_generation',
            'blob_service_client', 'container_client', 'content', 'existing_npis',
            'temp_blob_client', 'batch_df', 'batch_content', 'batch_bytes'
        ]
        for var in var_names:
            if var in local_vars:
                # For DataFrames, try to clear cache if possible
                obj = local_vars[var]
                try:
                    if hasattr(obj, '__class__') and 'pandas' in str(obj.__class__.__module__):
                        if hasattr(obj, '_clear_item_cache'):
                            obj._clear_item_cache()
                except Exception:
                    pass
                # For blob clients, try to close if possible
                if 'client' in var and hasattr(obj, 'close'):
                    try:
                        obj.close()
                    except Exception:
                        pass
                # For HybridBlobReader objects
                if hasattr(obj, 'close') and 'HybridBlobReader' in str(type(obj)):
                    try:
                        obj.close()
                    except Exception:
                        pass
                local_vars[var] = None
        
        # Clear LangChain caches that might be holding references
        try:
            # Note: This references a global llm object that should be passed in if available
            # For now, we'll skip this to avoid import dependencies
            pass
        except Exception:
            pass
        
        # Clear pandas global cache
        try:
            if hasattr(pd.DataFrame, '_constructor'):
                pass  # No valid pandas cache clear method
        except Exception:
            pass
        
        # Aggressive garbage collection targeting all generations
        for i in range(3):
            gc.collect(i)
        
        # Try memory compaction (Linux only, harmless on Windows)
        try:
            import ctypes
            ctypes.CDLL('libc.so.6').malloc_trim(0)
        except Exception:
            pass
            
    except Exception as e:
        print(f"Warning: cleanup_request_memory failed: {e}")


def global_memory_cleanup() -> None:
    """
    Aggressive global memory cleanup targeting module-level objects.
    
    This function:
    - Clears pandas internal caches
    - Clears LangChain caches if available
    - Closes blob service clients and LLM connections
    - Forces multiple garbage collection cycles
    """
    try:
        # Clear pandas internal caches - no valid method available
        # gc.collect() below handles memory cleanup
        
        # Clear LangChain caches if available
        try:
            from langchain.cache import InMemoryCache
            if hasattr(InMemoryCache, '_cache'):
                InMemoryCache._cache.clear()
        except:
            pass
        
        # Get all objects and force cleanup of specific types
        all_objects = gc.get_objects()
        cleanup_count = 0
        
        for obj in all_objects:
            if hasattr(obj, '__class__'):
                class_name = obj.__class__.__name__
                module_name = getattr(obj.__class__, '__module__', '')
                
                # Target specific problematic classes
                # NOTE: never close 'blob' or 'azure' objects — they are long-lived shared
                # clients (BlobServiceClient, ContainerClient, etc.) whose HTTP transport
                # must stay open for the lifetime of the process.
                if any(keyword in class_name.lower() for keyword in ['llm', 'chain', 'openai', 'dataframe', 'series']):
                    cleanup_count += 1
                    
                    # Close connections (only non-Azure objects)
                    if hasattr(obj, 'close'):
                        try:
                            result = obj.close()
                            if asyncio.iscoroutine(result):
                                try:
                                    loop = asyncio.get_event_loop()
                                    if loop.is_running():
                                        loop.create_task(result)
                                    else:
                                        loop.run_until_complete(result)
                                except Exception:
                                    result.close()  # discard unawaited coroutine cleanly
                        except:
                            pass
                    
                    # Clear internal caches
                    for attr in ['_cache', 'cache', '_internal_cache', '_response_cache']:
                        if hasattr(obj, attr):
                            try:
                                cache = getattr(obj, attr)
                                if hasattr(cache, 'clear'):
                                    cache.clear()
                                elif isinstance(cache, dict):
                                    cache.clear()
                            except:
                                pass
        
        # Force multiple aggressive garbage collection cycles
        for i in range(5): 
            collected = gc.collect()
            if collected == 0 and i > 3:  # If nothing collected after 3 rounds, break
                break
            
        memory_logger.info(f"Global memory cleanup completed - processed {cleanup_count} objects, collected {collected} items")
        
    except Exception as e:
        memory_logger.warning(f"Global memory cleanup failed: {str(e)}")


async def cleanup_after_request_completion(
    job_id: str,
    issue_key: str,
    connected_clients: Optional[Dict] = None,
    llm: Optional[Any] = None
) -> None:
    """
    Run cleanup after a request completes to prevent memory leaks between requests.
    
    Args:
        job_id: Job identifier for logging
        issue_key: Issue key for logging
        connected_clients: Optional dict of WebSocket connections to clean up
        llm: Optional LLM instance to clear caches from
    """
    try:
        # Wait a moment to ensure main processing is complete
        await asyncio.sleep(5.0)
        
        # Log memory before cleanup
        memory_before = log_memory_usage(f"Memory before post-request cleanup for job {job_id}")
        
        # Clean up WebSocket connections for this job
        if connected_clients and job_id in connected_clients:
            try:
                # Close any remaining connections for this job
                for client in connected_clients[job_id].copy():
                    try:
                        await client.close()
                    except Exception:
                        pass
                del connected_clients[job_id]
                memory_logger.info(f"Cleaned up WebSocket connections for job {job_id}")
            except Exception:
                pass
        
        # Force aggressive cleanup
        if cleanup_lock.acquire(timeout=10.0):
            try:
                global_memory_cleanup()
                track_memory_usage("AGGRESSIVE POST-REQUEST CLEANUP", force_gc=True)
                
                # Extra cleanup for LangChain objects
                if llm is not None:
                    try:
                        # Clear any cached responses in LLM
                        for attr in ['_cache', 'cache', '_response_cache', '_llm_cache']:
                            if hasattr(llm, attr):
                                cache = getattr(llm, attr)
                                if hasattr(cache, 'clear'):
                                    cache.clear()
                    except Exception:
                        pass
                
                # Multiple rounds of garbage collection
                for _ in range(10):
                    gc.collect()
                    
            finally:
                cleanup_lock.release()
        else:
            memory_logger.warning(f"Could not acquire cleanup lock for job {job_id}")
            gc.collect()
        
        # Log memory after cleanup
        memory_after = log_memory_usage(f"Memory after post-request cleanup for job {job_id}")
        memory_logger.info(f"Memory change for job {job_id}: {memory_after - memory_before:.2f} MB")
        
    except Exception as e:
        memory_logger.error(f"Post-request cleanup failed for job {job_id}: {str(e)}")
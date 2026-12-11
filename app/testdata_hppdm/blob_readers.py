"""
Azure Blob Storage readers for memory-efficient streaming.

This module provides file-like readers for Azure Blob Storage that:
- Stream data in chunks to minimize memory usage
- Support both synchronous and asynchronous operations
- Implement standard file-like interfaces for compatibility with pandas
- Include memory tracking and garbage collection
"""

import gc
import asyncio
import logging
from typing import Optional

from app.testdata_hppdm.memory_utils import track_memory_usage

# Setup memory tracking logger
memory_logger = logging.getLogger('memory_tracker')


class BlobReader:
    """
    Memory-efficient reader for Azure Blob Storage that streams data in chunks.
    Implements file-like interface for compatibility with libraries like pandas.
    
    Args:
        blob_client: Azure BlobClient instance
        encoding: Text encoding (default: 'utf-8')
        chunk_size: Size of chunks to read (default: 1MB)
        max_buffer_size: Maximum buffer size before forcing flush (default: 1MB)
    """
    def __init__(self, blob_client, encoding: str = 'utf-8', chunk_size: int = 1024*1024, max_buffer_size: int = 1*1024*1024):
        track_memory_usage("BlobReader initialization start")
        self.blob_client = blob_client
        self.encoding = encoding
        self.chunk_size = chunk_size
        self.max_buffer_size = max_buffer_size
        self.iterator = None
        self.buffer = ""
        self.line_buffer = []
        self.eof = False
        self.closed = False
        self.position = 0
        self.chunks_loaded = 0
        track_memory_usage("BlobReader initialization complete")
        
    def __iter__(self):
        return self
        
    def __next__(self):
        line = self.readline()
        if line:
            return line
        raise StopIteration
    
    def readline(self) -> str:
        """Read a single line from the blob."""
        # Return buffered line if available
        if self.line_buffer:
            line = self.line_buffer.pop(0)
            self.position += len(line)
            return line
            
        # Read more data if buffer is empty
        while not self.eof and "\n" not in self.buffer:
            # Check if buffer is already too large before loading more
            if len(self.buffer) > self.max_buffer_size:
                memory_logger.warning(f"Buffer exceeds max size: {len(self.buffer)/1024/1024:.2f}MB > {self.max_buffer_size/1024/1024:.2f}MB")
                # Return partial data even if no newline found
                line = self.buffer
                self.buffer = ""
                self.position += len(line)
                return line
            
            self._load_chunk()
            
        # Process lines in buffer
        if "\n" in self.buffer:
            lines = self.buffer.split("\n", 1)
            line = lines[0] + "\n"
            self.buffer = lines[1] if len(lines) > 1 else ""
            self.position += len(line)
            
            # Free memory immediately
            del lines
            
            if track_memory:
                track_memory_usage(f"After readline() - returned {len(line)} bytes")
                
            return line
            
        # Return final line when EOF reached
        if self.buffer and self.eof:
            line = self.buffer
            self.buffer = ""
            self.position += len(line)
            return line
            
        return ""
    
    def read(self, size: int = -1) -> str:
        """
        Read specified number of bytes from the blob.
        
        Args:
            size: Number of bytes to read (-1 for all remaining data)
            
        Returns:
            String containing the read data
        """
        # Track memory for large reads
        should_track = (size < 0 or size > 1024*1024)
        
        if should_track:
            track_memory_usage(f"Before read(size={size}) - buffer size: {len(self.buffer)/1024:.1f}KB")
            
        if size < 0:
            # Instead of reading all remaining data at once,
            # set a reasonable maximum size (2MB chunks)
            max_chunk_size = 2 * 1024 * 1024
            return self.read(max_chunk_size)
        else:
            # If buffer is already too large, don't load more
            if len(self.buffer) > self.max_buffer_size and size > len(self.buffer):
                size = len(self.buffer)
                memory_logger.warning(f"Read size limited due to buffer size: {len(self.buffer)/1024/1024:.2f}MB")
            
            # Read specified amount
            while len(self.buffer) < size and not self.eof:
                self._load_chunk()
            
            # Only take up to available data (or size, whichever is smaller)
            actual_size = min(size, len(self.buffer))
            result = self.buffer[:actual_size]
            self.buffer = self.buffer[actual_size:]
            self.position += len(result)
            
            if should_track:
                track_memory_usage(f"After read() - returned {len(result)} bytes")
                
            return result
    
    def close(self) -> None:
        """Close the reader and release resources."""
        track_memory_usage("Before BlobReader.close()")
        self.closed = True
        self.buffer = ""
        self.line_buffer = []
        self.iterator = None
        track_memory_usage("After BlobReader.close()", force_gc=True)
        
    def __del__(self):
        """Ensure resources are released when object is garbage collected."""
        self.close()
        
    def _load_chunk(self) -> None:
        """Load next chunk from blob into buffer."""
        # Track memory every 2 chunks to avoid excessive logging
        track_memory = (self.chunks_loaded % 2 == 0)
        
        # Don't load more if buffer exceeds max size
        if len(self.buffer) > self.max_buffer_size:
            return
            
        if track_memory:
            track_memory_usage(f"Before loading chunk #{self.chunks_loaded}")
            
        if self.iterator is None:
            self.iterator = self.blob_client.download_blob().chunks()
        
        try:
            # Get next chunk and add to buffer
            chunk = next(self.iterator)
            chunk_size = len(chunk)
            
            # Decode data
            decoded_data = chunk.decode(self.encoding, errors='replace')
            
            # Add to buffer
            self.buffer += decoded_data
            self.chunks_loaded += 1
            
            # Explicitly delete chunk to free memory immediately
            del chunk
            del decoded_data
            
            # Force garbage collection after every few chunks
            if self.chunks_loaded % 2 == 0:
                gc.collect()
            
            if track_memory:
                track_memory_usage(f"After loading chunk #{self.chunks_loaded} ({chunk_size/1024:.1f}KB)")
                
            # If buffer gets too large, force garbage collection
            if len(self.buffer) > self.max_buffer_size:
                memory_logger.warning(f"Buffer exceeded max size after loading chunk: {len(self.buffer)/1024/1024:.2f}MB")
                gc.collect()
                
        except StopIteration:
            self.eof = True
            if track_memory:
                track_memory_usage("Reached end of blob")
            # Force garbage collection at end of file
            gc.collect()
        except Exception as e:
            memory_logger.error(f"Error loading chunk: {str(e)}")
            self.eof = True
            gc.collect()


class HybridBlobReader:
    """
    Memory-efficient reader for Azure Blob Storage that streams data in chunks.
    Implements both synchronous file-like interface (for pandas compatibility) 
    and asynchronous interface for modern async code.
    
    Detects whether it's being used in an async context and adapts automatically.
    
    Args:
        blob_client: Azure BlobClient instance
        encoding: Text encoding (default: 'utf-8')
        chunk_size: Size of chunks to read (default: 1MB)
        max_buffer_size: Maximum buffer size before forcing flush (default: 2MB)
    """
    def __init__(self, blob_client, encoding: str = 'utf-8', chunk_size: int = 1024*1024, max_buffer_size: int = 2*1024*1024):
        track_memory_usage("HybridBlobReader initialization start")
        self.blob_client = blob_client
        self.encoding = encoding
        self.chunk_size = chunk_size
        self.max_buffer_size = max_buffer_size
        self.iterator = None
        self.buffer = ""
        self.line_buffer = []
        self.eof = False
        self.closed = False
        self.position = 0
        self.chunks_loaded = 0
        track_memory_usage("HybridBlobReader initialization complete")
    
    # ---------- SYNCHRONOUS INTERFACE (FOR PANDAS) ----------
    
    def __iter__(self):
        """Synchronous iterator protocol."""
        return self
    
    def __next__(self):
        """Synchronous iterator protocol."""
        line = self.readline()
        if line:
            return line
        raise StopIteration
    
    def readline(self) -> str:
        """Read a line synchronously."""
        # Check if we're already inside an async context
        try:
            if asyncio._get_running_loop() is not None:
                # We're inside an async context - use direct sync implementation
                return self._readline_sync()
            else:
                # Not in async context - can use event loop
                loop = self._get_or_create_event_loop()
                return loop.run_until_complete(self._readline_async())
        except (RuntimeError, AttributeError):
            # Either no event loop or older Python version
            # Use direct sync implementation
            return self._readline_sync()
    
    def read(self, size: int = -1) -> str:
        """Read specified number of bytes synchronously."""
        # Check if we're already inside an async context
        try:
            if asyncio._get_running_loop() is not None:
                # We're inside an async context - use direct sync implementation
                return self._read_sync(size)
            else:
                # Not in async context - can use event loop
                loop = self._get_or_create_event_loop()
                return loop.run_until_complete(self._read_async(size))
        except (RuntimeError, AttributeError):
            # Either no event loop or older Python version
            # Use direct sync implementation
            return self._read_sync(size)
    
    def close(self) -> None:
        """Close the reader synchronously."""
        # Check if we're already inside an async context
        try:
            if asyncio._get_running_loop() is not None:
                # We're inside an async context - use direct sync implementation
                return self._close_sync()
            else:
                # Not in async context - can use event loop
                loop = self._get_or_create_event_loop()
                return loop.run_until_complete(self._close_async())
        except (RuntimeError, AttributeError):
            # Either no event loop or older Python version
            # Use direct sync implementation
            return self._close_sync()
    
    def _get_or_create_event_loop(self):
        """Get existing event loop or create a new one if needed."""
        try:
            return asyncio.get_event_loop()
        except RuntimeError:
            # No event loop in this thread
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            return loop
    
    # ---------- DIRECT SYNCHRONOUS IMPLEMENTATIONS ----------
    
    def _readline_sync(self) -> str:
        """Purely synchronous readline implementation."""
        # Return buffered line if available
        if self.line_buffer:
            line = self.line_buffer.pop(0)
            self.position += len(line)
            return line
            
        # Read more data if buffer is empty
        while not self.eof and "\n" not in self.buffer:
            # Check if buffer is already too large before loading more
            if len(self.buffer) > self.max_buffer_size:
                memory_logger.warning(f"Buffer exceeds max size: {len(self.buffer)/1024/1024:.2f}MB > {self.max_buffer_size/1024/1024:.2f}MB")
                # Return partial data even if no newline found
                line = self.buffer
                self.buffer = ""
                self.position += len(line)
                return line
            
            self._load_chunk_sync()
            
        # Process lines in buffer
        if "\n" in self.buffer:
            lines = self.buffer.split("\n", 1)
            line = lines[0] + "\n"
            self.buffer = lines[1] if len(lines) > 1 else ""
            self.position += len(line)
            
            # Free memory immediately
            del lines
            
            return line
            
        # Return final line when EOF reached
        if self.buffer and self.eof:
            line = self.buffer
            self.buffer = ""
            self.position += len(line)
            return line
            
        return ""
    
    def _read_sync(self, size: int = -1) -> str:
        """Purely synchronous read implementation."""
        # Track memory for large reads
        should_track = (size < 0 or size > 1024*1024)
        
        if should_track:
            track_memory_usage(f"Before read(size={size}) - buffer size: {len(self.buffer)/1024:.1f}KB")
            
        if size < 0:
            # Instead of reading all remaining data at once,
            # set a reasonable maximum size (2MB chunks)
            max_chunk_size = 2 * 1024 * 1024
            return self._read_sync(max_chunk_size)
        else:
            # If buffer is already too large, don't load more
            if len(self.buffer) > self.max_buffer_size and size > len(self.buffer):
                size = len(self.buffer)
                memory_logger.warning(f"Read size limited due to buffer size: {len(self.buffer)/1024/1024:.2f}MB")
            
            # Read specified amount
            while len(self.buffer) < size and not self.eof:
                self._load_chunk_sync()
            
            # Only take up to available data (or size, whichever is smaller)
            actual_size = min(size, len(self.buffer))
            result = self.buffer[:actual_size]
            self.buffer = self.buffer[actual_size:]
            self.position += len(result)
            
            if should_track:
                track_memory_usage(f"After read() - returned {len(result)} bytes")
                
            return result
    
    def _close_sync(self) -> None:
        """Purely synchronous close implementation."""
        track_memory_usage("Before HybridBlobReader.close()")
        self.closed = True
        self.buffer = ""
        self.line_buffer = []
        
        # Release reference to the blob client's iterator
        if hasattr(self, 'iterator') and self.iterator is not None:
            self.iterator = None
            
        # Explicitly release the blob client reference
        if hasattr(self, 'blob_client') and self.blob_client is not None:
            self.blob_client = None
            
        track_memory_usage("After HybridBlobReader.close()", force_gc=True)
    
    def _load_chunk_sync(self) -> None:
        """Synchronous version of chunk loading."""
        track_memory = (self.chunks_loaded % 2 == 0)
        
        # Don't load more if buffer exceeds max size
        if len(self.buffer) > self.max_buffer_size:
            return
            
        if track_memory:
            track_memory_usage(f"Before loading chunk #{self.chunks_loaded}")
            
        if self.iterator is None:
            self.iterator = self.blob_client.download_blob().chunks()
        
        try:
            # Get next chunk synchronously
            chunk = next(self.iterator)
            chunk_size = len(chunk)
            
            # Decode data
            decoded_data = chunk.decode(self.encoding, errors='replace')
            
            # Add to buffer
            self.buffer += decoded_data
            self.chunks_loaded += 1
            
            # Explicitly delete chunk to free memory immediately
            del chunk
            del decoded_data
            
            # Force garbage collection after every few chunks
            if self.chunks_loaded % 2 == 0:
                gc.collect()
            
            if track_memory:
                track_memory_usage(f"After loading chunk #{self.chunks_loaded} ({chunk_size/1024:.1f}KB)")
                
            # If buffer gets too large, force garbage collection
            if len(self.buffer) > self.max_buffer_size:
                memory_logger.warning(f"Buffer exceeded max size after loading chunk: {len(self.buffer)/1024/1024:.2f}MB")
                gc.collect()
                
        except StopIteration:
            self.eof = True
            if track_memory:
                track_memory_usage("Reached end of blob")
            # Force garbage collection at end of file
            gc.collect()
        except Exception as e:
            memory_logger.error(f"Error loading chunk: {str(e)}")
            self.eof = True
            gc.collect()
    
    # ---------- ASYNCHRONOUS INTERFACE ----------
    
    def __aiter__(self):
        """Async iterator protocol."""
        return self
    
    async def __anext__(self):
        """Async iterator protocol."""
        line = await self._readline_async()
        if line:
            return line
        raise StopAsyncIteration
    
    async def areadline(self) -> str:
        """Async version of readline."""
        return await self._readline_async()
    
    async def aread(self, size: int = -1) -> str:
        """Async version of read."""
        return await self._read_async(size)
    
    async def aclose(self) -> None:
        """Async version of close."""
        return await self._close_async()
    
    # ---------- INTERNAL ASYNC IMPLEMENTATIONS ----------
    
    async def _readline_async(self) -> str:
        """Async implementation of readline."""
        track_memory = (self.chunks_loaded % 2 == 0)
        if track_memory:
            track_memory_usage(f"Before async readline() - buffer size: {len(self.buffer)/1024:.1f}KB")
        
        # Return buffered line if available
        if self.line_buffer:
            line = self.line_buffer.pop(0)
            self.position += len(line)
            return line
            
        # Read more data if buffer is empty
        while not self.eof and "\n" not in self.buffer:
            # Check if buffer is already too large before loading more
            if len(self.buffer) > self.max_buffer_size:
                memory_logger.warning(f"Buffer exceeds max size: {len(self.buffer)/1024/1024:.2f}MB > {self.max_buffer_size/1024/1024:.2f}MB")
                # Return partial data even if no newline found
                line = self.buffer
                self.buffer = ""
                self.position += len(line)
                return line
            
            await self._load_chunk_async()
            
        # Process lines in buffer
        if "\n" in self.buffer:
            lines = self.buffer.split("\n", 1)
            line = lines[0] + "\n"
            self.buffer = lines[1] if len(lines) > 1 else ""
            self.position += len(line)
            
            # Free memory immediately
            del lines
            
            if track_memory:
                track_memory_usage(f"After async readline() - returned {len(line)} bytes")
                
            return line
            
        # Return final line when EOF reached
        if self.buffer and self.eof:
            line = self.buffer
            self.buffer = ""
            self.position += len(line)
            return line
            
        return ""
    
    async def _read_async(self, size: int = -1) -> str:
        """Async implementation of read."""
        # Track memory for large reads
        should_track = (size < 0 or size > 1024*1024)
        
        if should_track:
            track_memory_usage(f"Before async read(size={size}) - buffer size: {len(self.buffer)/1024:.1f}KB")
            
        if size < 0:
            # Instead of reading all remaining data at once,
            # set a reasonable maximum size (2MB chunks)
            max_chunk_size = 2 * 1024 * 1024
            return await self._read_async(max_chunk_size)
        else:
            # If buffer is already too large, don't load more
            if len(self.buffer) > self.max_buffer_size and size > len(self.buffer):
                size = len(self.buffer)
                memory_logger.warning(f"Read size limited due to buffer size: {len(self.buffer)/1024/1024:.2f}MB")
            
            # Read specified amount
            while len(self.buffer) < size and not self.eof:
                await self._load_chunk_async()
            
            # Only take up to available data (or size, whichever is smaller)
            actual_size = min(size, len(self.buffer))
            result = self.buffer[:actual_size]
            self.buffer = self.buffer[actual_size:]
            self.position += len(result)
            
            if should_track:
                track_memory_usage(f"After async read() - returned {len(result)} bytes")
                
            return result
    
    async def _close_async(self) -> None:
        """Async implementation of close."""
        track_memory_usage("Before async HybridBlobReader.close()")
        self.closed = True
        self.buffer = ""
        self.line_buffer = []
        self.iterator = None
        track_memory_usage("After async HybridBlobReader.close()", force_gc=True)
    
    async def _load_chunk_async(self) -> None:
        """Async implementation of chunk loading."""
        # Track memory every 2 chunks to avoid excessive logging
        track_memory = (self.chunks_loaded % 2 == 0)
        
        # Don't load more if buffer exceeds max size
        if len(self.buffer) > self.max_buffer_size:
            return
            
        if track_memory:
            track_memory_usage(f"Before loading chunk #{self.chunks_loaded}")
            
        if self.iterator is None:
            # Create download stream for the blob
            self.iterator = self.blob_client.download_blob().chunks()
        
        try:
            # Use asyncio.to_thread for the blocking operation
            chunk = await asyncio.to_thread(next, self.iterator, None)
            
            if chunk is None:
                self.eof = True
                return
                
            chunk_size = len(chunk)
            
            # Decode data
            decoded_data = chunk.decode(self.encoding, errors='replace')
            
            # Add to buffer
            self.buffer += decoded_data
            self.chunks_loaded += 1
            
            # Explicitly delete chunk to free memory immediately
            del chunk
            del decoded_data
            
            # Force garbage collection after every few chunks
            if self.chunks_loaded % 2 == 0:
                gc.collect()
            
            if track_memory:
                track_memory_usage(f"After loading chunk #{self.chunks_loaded} ({chunk_size/1024:.1f}KB)")
                
            # If buffer gets too large, force garbage collection
            if len(self.buffer) > self.max_buffer_size:
                memory_logger.warning(f"Buffer exceeded max size after loading chunk: {len(self.buffer)/1024/1024:.2f}MB")
                gc.collect()
                
        except StopIteration:
            self.eof = True
            if track_memory:
                track_memory_usage("Reached end of blob")
            # Force garbage collection at end of file
            gc.collect()
        except Exception as e:
            memory_logger.error(f"Error loading chunk: {str(e)}")
            self.eof = True
            gc.collect()
    
    def __del__(self):
        """Resource cleanup when object is garbage collected."""
        try:
            if not self.closed:
                # Check if we can use async context
                try:
                    loop = asyncio._get_running_loop()
                    if loop and loop.is_running():
                        # Create task for cleanup in async context
                        asyncio.create_task(self._close_async())
                        return
                except (RuntimeError, AttributeError):
                    pass
                
                # Fall back to sync close if no async context
                self._close_sync()
        except Exception:
            # Last resort cleanup
            self.closed = True
            self.buffer = ""
            self.line_buffer = []
            self.iterator = None

"""
Azure Blob Storage utility functions for healthcare provider test data operations.

This module provides functions for interacting with Azure Blob Storage:
- Retrieving limited records from blob storage with filtering
- Appending batch data to Azure append blobs
- Processing files from Azure Blob Storage with NPI filtering

All functions include comprehensive memory tracking and error handling.

MEMORY OPTIMIZATIONS (for AKS stability):
- _dataframe_to_bytes_generator(): Yields DataFrame as byte chunks without accumulation
  (prevents 2x memory overhead from BytesIO buffering)
- Chunked processing for large DataFrames (1000 rows per chunk)
- Aggressive garbage collection between batches

Note: This module uses string literals for job status values ('Processing', 'Failed')
to avoid circular dependencies. The calling code in datagen_v3.py will pass
JobStatus enum values which are string-based.
"""

import gc
import logging
import io
import csv
from typing import Union, List, Dict, Optional, Any, Generator
import polars as pl
from io import StringIO
from datetime import datetime
from azure.storage.blob import BlobServiceClient
from azure.core.exceptions import ResourceNotFoundError

from app.config import Config
from app.testdata_hppdm.memory_utils import track_memory_usage
from app.testdata_hppdm.blob_readers import HybridBlobReader

# Create a global config instance for blob storage operations
global_config = Config()

logger = logging.getLogger(__name__)


def _iter_polars_csv_chunks(content, separator: str, batch_size: int):
    csv_reader = csv.reader(content, delimiter=separator)

    try:
        header_row = next(csv_reader)
    except StopIteration:
        return

    header = [str(col).strip() for col in header_row]
    rows_batch = []

    for row in csv_reader:
        if not row:
            continue
        if len(row) < len(header):
            row = row + [''] * (len(header) - len(row))
        elif len(row) > len(header):
            row = row[:len(header)]

        rows_batch.append(row)
        if len(rows_batch) >= batch_size:
            yield pl.DataFrame(rows_batch, schema=header, orient="row")
            rows_batch = []

    if rows_batch:
        yield pl.DataFrame(rows_batch, schema=header, orient="row")


def get_region_data_blob(
        region_code: str,
        container_name: str = "hptsapis",
        blob_prefix: str = "HPPDM_TESTDATA/",
        query: Dict = None,
        column_values: Dict = None,
        fields: List[str] = None,
        limit: int = 10,  # Default changed to 10 rows
        skip: int = 0,
        separator: str = "|",
        encoding: str = "latin1",
        return_format: str = "polars"
    ) -> Union[List[Dict], pl.DataFrame]:
    """
    Retrieve a limited number of records from Azure Blob storage.
    """
    track_memory_usage("Starting Azure blob data retrieval (limited rows)")
    
    try:
        # Configure region-specific settings
        known_separators = {
            'WA': '|', 'CO': '|', 'GA': '|', 'HI': '|',
            'MAS': '|', 'NCAL': '|', 'SCAL': '|'
        }
        
        known_encodings = {
            'WA': 'utf8', 'CO': 'latin1', 'GA': 'latin-1',
            'HI': 'Windows-1252', 'MAS': 'ascii', 'NCAL': 'utf-8', 
            'NW': 'Windows-1252', 'SCAL': 'utf-8'
        }
        
        # Use region-specific separator and encoding or provided default
        actual_separator = known_separators.get(region_code, separator)
        actual_encoding = known_encodings.get(region_code, encoding)
        
        # Ensure we never use None as separator
        if actual_separator is None:
            actual_separator = '|'
            print(f"Warning: No separator defined for region {region_code}, using default '|'")
            
        blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        
        container_client = blob_service_client.get_container_client(container_name)
        
        # Use fixed blob name pattern
        blob_name = f"{blob_prefix}{region_code}_batch.txt"
        print(f"Using blob: {blob_name}")
        
        # Get blob client
        blob_client = container_client.get_blob_client(blob_name)
        
        # Check if blob exists
        try:
            track_memory_usage("Before checking blob properties")
            blob_properties = blob_client.get_blob_properties()
            track_memory_usage(f"Blob found: {blob_name}, Size: {blob_properties.size/1024/1024:.2f} MB")
        except ResourceNotFoundError:
            print(f"Blob '{blob_name}' not found")
            track_memory_usage("Blob not found, returning empty result")
            if return_format.lower() == 'dataframe':
                return pl.DataFrame()
            return []
        
        # Stream and parse CSV rows directly to avoid loading large text chunks in memory
        track_memory_usage("Before streaming blob rows")
        content = HybridBlobReader(blob_client, encoding=actual_encoding)
        csv_reader = csv.reader(content, delimiter=actual_separator)

        try:
            header = next(csv_reader)
        except StopIteration:
            header = []

        header = [str(col).strip() for col in header]

        if not header:
            print("Failed to read header from blob")
            track_memory_usage("Failed to read header, returning empty result")
            if return_format.lower() == 'dataframe':
                return pl.DataFrame()
            return []

        track_memory_usage("Before processing streamed rows")
        rows = []
        matched_count = 0
        skipped_matches = 0

        for values in csv_reader:
            if not values:
                continue

            if len(values) < len(header):
                values = values + [""] * (len(header) - len(values))
            elif len(values) > len(header):
                values = values[:len(header)]

            row = dict(zip(header, values))

            if query and not all(row.get(k) == str(v) for k, v in query.items()):
                continue

            if column_values and not all(
                row.get(k) in [str(v) for v in (val if isinstance(val, list) else [val])]
                for k, val in column_values.items()
            ):
                continue

            matched_count += 1
            if skipped_matches < skip:
                skipped_matches += 1
                continue

            if fields:
                row = {k: v for k, v in row.items() if k in fields}

            rows.append(row)

            if limit > 0 and len(rows) >= limit:
                break

        content.close()
        track_memory_usage("After processing streamed rows")
        
        track_memory_usage(f"After processing data lines: {len(rows)} rows extracted")
        
        # Convert to DataFrame if needed
        if return_format.lower() == 'dataframe':
            df = pl.DataFrame(rows) if rows else pl.DataFrame()
            print(f"Retrieved {len(df)} records from blob {blob_name}")
            track_memory_usage(f"Completed Azure blob data retrieval: {len(df)} rows in DataFrame")
            return df
        
        print(f"Retrieved {len(rows)} records from blob {blob_name}")
        track_memory_usage(f"Completed Azure blob data retrieval: {len(rows)} rows as dictionary list")
        return rows
        
    except Exception as e:
        print(f"Error retrieving data from Azure Blob: {str(e)}")
        track_memory_usage(f"Error in get_region_data_blob: {str(e)}", force_gc=True)
        if return_format.lower() == 'dataframe':
            return pl.DataFrame()
        return []
def append_batch_to_azure_blob(
    batch_data: Union[pl.DataFrame, str, bytes],
    connection_string: str,
    container_name: str,
    blob_name: str,
    create_if_not_exists: bool = True,
    separator: str = '|',
    encoding: str = 'utf-8',
    content_type: str = 'text/plain',
    include_header: Optional[bool] = None,
    log_progress: bool = True,
    blob_service_client: Optional[BlobServiceClient] = None,
) -> bool:
    """
    Append batch data to an Azure append blob with memory-efficient streaming.

    For DataFrames, streams CSV chunks directly to the blob via
    _dataframe_to_bytes_generator — never materializes the full byte string.

    Args:
        batch_data: DataFrame, string, or bytes to append
        connection_string: Azure storage connection string
        container_name: Container name
        blob_name: Blob name
        create_if_not_exists: Create blob/container if they don't exist
        separator: Field separator for DataFrame conversion
        encoding: Text encoding
        content_type: Content type for the blob
        include_header: Whether to include DataFrame header (None = auto-detect first batch)
        log_progress: Whether to log progress messages
        blob_service_client: Optional pre-existing BlobServiceClient to reuse. When
            provided the caller owns the client lifecycle and it will NOT be closed
            here. Pass this from a long-running loop to avoid per-call SSL handshakes.

    Returns:
        bool: True if successful, False otherwise
    """
    _owns_client = blob_service_client is None
    total_bytes = 0
    try:
        if _owns_client:
            blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        container_client = blob_service_client.get_container_client(container_name)

        # Create container if needed — suppress already-exists error
        if create_if_not_exists:
            try:
                container_client.create_container()
                if log_progress:
                    print(f"Created container: {container_name}")
            except Exception:
                pass

        blob_client = container_client.get_blob_client(blob_name)

        # Check blob existence once — reuse for header decision and creation
        blob_exists = False
        try:
            blob_client.get_blob_properties()
            blob_exists = True
        except ResourceNotFoundError:
            pass

        if not blob_exists and create_if_not_exists:
            from azure.storage.blob import ContentSettings
            blob_client.create_append_blob(
                content_settings=ContentSettings(content_type=content_type)
            )
            if log_progress:
                print(f"Created append blob: {blob_name}")

        # Header: explicit override, or auto-detect (only on new/first blob)
        use_header = include_header if include_header is not None else not blob_exists

        # Stream to blob based on input type
        if isinstance(batch_data, pl.DataFrame):
            # Stream chunk-by-chunk — no full bytes object ever built
            # Each chunk is appended as a separate block and then released
            for chunk_bytes in _dataframe_to_bytes_generator(
                batch_data,
                separator=separator,
                encoding=encoding,
                include_header=use_header
            ):
                blob_client.append_block(chunk_bytes)
                total_bytes += len(chunk_bytes)
                # chunk_bytes released automatically after loop iteration

        elif isinstance(batch_data, str):
            content = batch_data.encode(encoding)
            blob_client.append_block(content)
            total_bytes = len(content)
            del content

        elif isinstance(batch_data, bytes):
            blob_client.append_block(batch_data)
            total_bytes = len(batch_data)
            # caller owns this bytes object — do not del

        else:
            raise ValueError(f"Unsupported batch_data type: {type(batch_data)}")

        if log_progress:
            print(f"Appended {total_bytes / 1024:.2f} KB to blob {blob_name}")

        return True

    except Exception as e:
        logger.error(f"Error appending to Azure blob: {str(e)}")
        if log_progress:
            print(f"Failed to append to blob {blob_name}: {str(e)}")
        return False

    finally:
        if _owns_client and blob_service_client is not None:
            try:
                blob_service_client.close()
            except Exception:
                pass
            blob_service_client = None
        gc.collect()
    

def _dataframe_to_bytes_generator(
    df: pl.DataFrame,
    separator: str = '|',
    encoding: str = 'utf-8',
    include_header: bool = True,
    chunk_rows: int = 5000
) -> Generator[bytes, None, None]:
    """
    Yield DataFrame rows as encoded CSV bytes in chunks.

    Streams the DataFrame in row-batches to avoid materializing the full
    CSV string in memory at once.

    Args:
        df: DataFrame to convert
        separator: Field separator
        encoding: Text encoding
        include_header: Whether to yield header row first
        chunk_rows: Number of rows per yielded chunk

    Yields:
        bytes: Encoded CSV chunk
    """
    if df.height == 0:
        return

    # Yield header separately so it's only ever one small allocation
    if include_header:
        header_line = separator.join(df.columns) + '\n'
        yield header_line.encode(encoding)

    # Stream rows in slices — only one chunk lives in memory at a time
    for offset in range(0, df.height, chunk_rows):
        chunk_df = df.slice(offset, chunk_rows)

        buffer = io.BytesIO()
        chunk_df.write_csv(
            buffer,
            separator=separator,
            include_header=False,     # header already yielded above
            quote_style="never"       # emit bare values, no surrounding quotes
        )
        chunk_bytes = buffer.getvalue()
        buffer.close()

        del buffer
        del chunk_df                  # release slice before yielding
        yield chunk_bytes
        del chunk_bytes               # release after caller consumes it



async def region_data_from_file(
    file_path: str,
    provider_npi_column: str,
    provider_npis: Union[List[str], set[str]] = None,
    num_rows_to_get: Optional[int] = None,
    region: str = "CO",
    separator: str = None,
    encoding: str = None,
    batch_size: int = 20000,
    notify_job_update_func = None,
    job_id: str = None,
    identifier_column_region: Optional[str] = None,
    return_format: str = "polars"
) -> Union[pl.DataFrame]:
    """
    Process file from Azure Blob Storage with filtering by provider NPIs or row count.
    
    Args:
        file_path: Blob path (must start with 'HPPDM_TESTDATA/')
        provider_npi_column: Column name containing provider NPIs
        provider_npis: List/set of NPIs to filter by (None = no NPI filtering)
        num_rows_to_get: Number of rows to retrieve (None = get all)
        region: Region code for encoding/separator defaults
        separator: Field separator (None = use region default)
        encoding: File encoding (None = use region default)
        batch_size: Chunk size for processing
        notify_job_update_func: Callback for job status updates
        job_id: Job ID for status updates
        identifier_column_region: Column name for Identifier filtering
        
    Returns:
        DataFrame with filtered data
    """
    import asyncio
    
    track_memory_usage("Starting region_data_from_file function")
    
    # Validate that file_path is a blob path
    is_blob_path = file_path and isinstance(file_path, str) and file_path.startswith("HPPDM_TESTDATA/")
    
    if not is_blob_path:
        error_message = f"Invalid file path: {file_path}. Must be a blob path starting with 'HPPDM_TESTDATA/'"
        print(error_message)
        
        if notify_job_update_func and job_id:
            await notify_job_update_func(
                job_id,
                "Failed",
                error_message
            )
            await asyncio.sleep(0)
        
        raise ValueError(error_message)
    
    # Determine if we're filtering by NPI list or just getting a row count
    filtering_by_npis = provider_npis is not None
    
    # If filtering by NPIs, convert to set for faster lookups
    if filtering_by_npis:
        # Convert to set of strings for consistent comparison
        target_npis = {str(npi).strip() for npi in provider_npis}
    
    # Get region-specific settings if not explicitly provided
    if not separator:
        known_separators = {
            'WA': '|', 'CO': '|', 'GA': '|', 'HI': '|',
            'MAS': '|', 'NCAL': '|', 'SCAL': '|'
        }
        separator = known_separators.get(region, '|')
    
    if not encoding:
        known_encodings = {
            'WA': 'utf8', 'CO': 'latin1', 'GA': 'latin-1',
            'HI': 'Windows-1252', 'MAS': 'ascii', 'NCAL': 'utf-8', 
            'NW': 'Windows-1252', 'SCAL': 'utf-8'
        }
        encoding = known_encodings.get(region, 'utf-8')
    
    # Get identifier column name for this region if not explicitly provided
    if identifier_column_region is None:
        default_identifier_columns = {
            'WA': '0-Identifier', 'CO': '0-Identifier', 'GA': '0-Identifier',
            'HI': 'Identifier', 'MAS': 'Identifier', 'NCAL': '0-Identifier',
            'SCAL': '0-Identifier', 'NW': 'Identifier'
        }
        identifier_column_region = default_identifier_columns.get(region, '0-Identifier')
    
    # Initialize storage for matched rows
    matched_chunks: List[pl.DataFrame] = []
    total_rows = 0
    matched_rows = 0
    processed_chunks = 0
    
    if notify_job_update_func and job_id:
        if filtering_by_npis:
            await notify_job_update_func(
                job_id,
                "Processing",
                f"Searching for {len(target_npis)} specific provider NPIs in blob {file_path}"
            )
            await asyncio.sleep(0)
        elif num_rows_to_get is not None:
            if identifier_column_region:
                await notify_job_update_func(
                    job_id,
                    "Processing",
                    f"Extracting {num_rows_to_get} rows with Identifier='I' from blob {file_path}"
                )
                await asyncio.sleep(0)
            else:
                await notify_job_update_func(
                    job_id,
                    "Processing",
                    f"Extracting {num_rows_to_get} rows from blob {file_path}"
                )
                await asyncio.sleep(0)
        else:
            await notify_job_update_func(
                job_id,
                "Processing",
                f"Extracting all rows from blob {file_path}"
            )
            await asyncio.sleep(0)
    
    try:
        # Create blob service client to access Azure Blob Storage
        blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        container_client = blob_service_client.get_container_client("hptsapis")
        
        # Get blob client for the file
        blob_client = container_client.get_blob_client(file_path)
        
        # Check if blob exists
        try:
            blob_properties = blob_client.get_blob_properties()
        except ResourceNotFoundError:
            error_message = f"Blob {file_path} not found in container 'hptsapis'"
            print(error_message)
            if notify_job_update_func and job_id:
                await notify_job_update_func(
                    job_id,
                    "Failed",
                    error_message
                )
                await asyncio.sleep(0)
            raise ValueError(error_message)
        
        # Download the blob data
        if notify_job_update_func and job_id:
            await notify_job_update_func(
                job_id,
                "Processing",
                f"Downloading data from blob {file_path}"
            )
            await asyncio.sleep(0)
      
        # Use StringIO to create a file-like object from the downloaded content
        content = HybridBlobReader(blob_client, encoding=encoding)
        
        # Process the data in chunks using pandas
        if notify_job_update_func and job_id:
            await notify_job_update_func(
                job_id,
                "Processing",
                f"Processing data from blob {file_path}"
            )
            await asyncio.sleep(0)
        
        # Read the data in chunks
        for chunk_pl in _iter_polars_csv_chunks(content, separator=separator, batch_size=batch_size):
            processed_chunks += 1
            chunk_rows = len(chunk_pl)
            total_rows += chunk_rows

            # Check if the specified NPI column exists in this chunk
            if provider_npi_column not in chunk_pl.columns:
                if notify_job_update_func and job_id:
                    await notify_job_update_func(
                        job_id,
                        "Processing",
                        f"Error: Specified provider NPI column '{provider_npi_column}' not found in chunk {processed_chunks}"
                    )
                    await asyncio.sleep(0)
                continue

            # Clean the NPI column to ensure proper matching
            chunk_pl = chunk_pl.with_columns(
                pl.col(provider_npi_column).cast(pl.Utf8).str.strip_chars().alias(provider_npi_column)
            )

            # Apply filtering based on the request type
            if filtering_by_npis:
                # Filter by specific NPIs
                matching_rows = chunk_pl.filter(pl.col(provider_npi_column).is_in(list(target_npis)))

                if matching_rows.height > 0:
                    matched_chunks.append(matching_rows)
                    matched_rows += matching_rows.height
                    found_npis = set(matching_rows.get_column(provider_npi_column).drop_nulls().to_list())

                    if notify_job_update_func and job_id and (processed_chunks % 5 == 0):
                        await notify_job_update_func(
                            job_id,
                            "Processing",
                            f"Found {len(found_npis)} unique NPIs ({matched_rows} total rows) in {processed_chunks} chunks"
                        )
                        await asyncio.sleep(0)
            else:
                # Just getting a specific number of rows
                if num_rows_to_get is not None and identifier_column_region and identifier_column_region in chunk_pl.columns:
                    # Filter by identifier column = 'I'
                    filtered_chunk = chunk_pl.filter(pl.col(identifier_column_region).cast(pl.Utf8) == 'I')

                    if filtered_chunk.height > 0:
                        matched_chunks.append(filtered_chunk)
                        matched_rows += filtered_chunk.height

                        if notify_job_update_func and job_id and (processed_chunks % 5 == 0):
                            await notify_job_update_func(
                                job_id,
                                "Processing",
                                f"Found {matched_rows} rows with Identifier='I' in {processed_chunks} chunks"
                            )
                            await asyncio.sleep(0)
                else:
                    # Get all rows or identifier column not found
                    matched_chunks.append(chunk_pl)
                    matched_rows += chunk_rows

                    if num_rows_to_get is not None and identifier_column_region and identifier_column_region not in chunk_pl.columns:
                        if notify_job_update_func and job_id and (processed_chunks % 5 == 0):
                            await notify_job_update_func(
                                job_id,
                                "Processing",
                                f"Warning: Identifier column '{identifier_column_region}' not found - using unfiltered data"
                            )
                            await asyncio.sleep(0)
                
                # If we have enough rows, stop processing
                if num_rows_to_get is not None and matched_rows >= num_rows_to_get:
                    if notify_job_update_func and job_id:
                        await notify_job_update_func(
                            job_id,
                            "Processing",
                            f"{num_rows_to_get} processesd rows retrieved in {processed_chunks} chunks"
                        )
                        await asyncio.sleep(0)
                    break
            
            # Force garbage collection after processing each chunk
            if processed_chunks % 2 == 0:
                gc.collect()

            del chunk_pl
        
        # Close the StringIO object to free memory
        content.close()
        
        # Combine all matched chunks
        if matched_chunks:
            result_pl = pl.concat(matched_chunks, how="vertical_relaxed") if len(matched_chunks) > 1 else matched_chunks[0]

            # If we were getting a specific number of rows, truncate to that number
            if not filtering_by_npis and num_rows_to_get is not None and result_pl.height > num_rows_to_get:
                result_pl = result_pl.head(num_rows_to_get)

            if notify_job_update_func and job_id:
                if filtering_by_npis:
                    found_npis = set(result_pl.get_column(provider_npi_column).drop_nulls().to_list())
                    missing_npis = target_npis - found_npis
                    message = f"Found {len(found_npis)} of {len(target_npis)} requested NPIs ({result_pl.height} rows)"
                    if missing_npis and len(missing_npis) < 10:
                        message += f". Missing NPIs: {', '.join(list(missing_npis)[:10])}"
                elif identifier_column_region and num_rows_to_get is not None:
                    message = f"Retrieved {result_pl.height} rows with Identifier='I' as requested"
                else:
                    message = f"Retrieved {result_pl.height} rows as requested"

                # Note: There's a typo in the original code - should be notify_job_update_func
                await notify_job_update_func(
                    job_id,
                    "Processing",
                    message
                )
                await asyncio.sleep(0)
                
            track_memory_usage("Completed region_data_from_file function", force_gc=True)
            return result_pl
        else:
            if notify_job_update_func and job_id:
                if filtering_by_npis:
                    message = f"No matches found for the {len(target_npis)} requested NPIs in {total_rows} processed rows"
                elif identifier_column_region and num_rows_to_get is not None:
                    message = f"No rows found with Identifier='I' in the file"
                else:
                    message = "No rows found in the file"

                # Note: There's a typo in the original code - should be notify_job_update_func
                await notify_job_update_func(
                    job_id,
                    "Processing",
                    message
                )
                await asyncio.sleep(0)
            
            # Return an empty DataFrame
            return pl.DataFrame()
            
    except Exception as e:
        if notify_job_update_func and job_id:
            await notify_job_update_func(
                job_id,
                "Processing",
                f"Error processing blob: {str(e)}"
            )
            await asyncio.sleep(0)
        track_memory_usage("Error in region_data_from_file function")
        raise


async def append_new_records_from_blob(
    connection_string: str,
    container_name: str,
    blob_name: str,
    temp_blob_path: str,
    df_result_all: pl.DataFrame,
    provider_npi_column: str,
    separator: str = '|',
    encoding: str = 'utf-8',
    batch_size: int = 20000,
    include_header: bool = False,
    log_progress: bool = True,
    notify_job_update_func=None,
    job_id: str = None
):
    """
    Reads data from a temp Azure blob file, finds records not in df_result_all (by provider_npi_column),
    and appends them to the output blob.
    
    Args:
        connection_string: Azure Blob Storage connection string
        container_name: Container name for the blob
        blob_name: Name of the blob to append data to
        temp_blob_path: Path to temporary blob with source data
        df_result_all: DataFrame with existing records
        provider_npi_column: Column name for provider NPI
        separator: Column separator for CSV format
        encoding: Text encoding to use
        batch_size: Number of rows to process in each batch
        include_header: Whether to include header row in first batch
        log_progress: Whether to log progress
        notify_job_update_func: Optional async function for job status updates
        job_id: Optional job ID for status updates
        
    Returns:
        Dict with success status, total appended, and blob name
    """
    import asyncio
    
    track_memory_usage("Starting append_new_records_from_blob function")

    try:
        # Build existing NPI set for fast membership checks
        existing_npis = set(
            df_result_all
            .get_column(provider_npi_column)
            .cast(pl.Utf8)
            .str.strip_chars()
            .drop_nulls()
            .to_list()
        )
        track_memory_usage(f"Created existing NPIs list with {len(existing_npis)} entries")

        # Prepare Azure Blob client
        blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        container_client = blob_service_client.get_container_client(container_name)
        temp_blob_client = container_client.get_blob_client(temp_blob_path)

        # Download temp blob content
        content = HybridBlobReader(temp_blob_client, encoding=encoding)

        # Read in batches
        total_appended = 0
        is_first_batch = not append_batch_to_azure_blob  # Only True if blob does not exist

        batch_count = 0
        for chunk_pl in _iter_polars_csv_chunks(content, separator=separator, batch_size=batch_size):
            batch_count += 1
            track_memory_usage(f"Processing chunk {batch_count} in append_new_records_from_blob")

            chunk_pl = chunk_pl.with_columns(
                pl.col(provider_npi_column).cast(pl.Utf8).str.strip_chars().alias(provider_npi_column)
            )

            # Filter for records not in df_result_all
            new_chunk = chunk_pl.filter(~pl.col(provider_npi_column).is_in(list(existing_npis)))
            
            # Clean up mask and chunk immediately
            del chunk_pl
            
            if new_chunk.height > 0:
                # Append to output blob
                result = append_batch_to_azure_blob(
                    batch_data=new_chunk,
                    connection_string=connection_string,
                    container_name=container_name,
                    blob_name=blob_name,
                    create_if_not_exists=is_first_batch,
                    separator=separator,
                    encoding=encoding,
                    include_header=include_header if is_first_batch else False,
                    log_progress=log_progress
                )
                if not result:
                    raise Exception("Failed to append new records to blob")
                total_appended += new_chunk.height
                is_first_batch = False  # Only include header for the first batch

            # Optionally update job status
            if notify_job_update_func and job_id:
                await notify_job_update_func(
                    job_id,
                    "Processing",
                    f"Appended records so far: {total_appended} records"
                )
                await asyncio.sleep(0)

            # Aggressive memory cleanup - free all variables and force garbage collection
            if 'new_chunk' in locals():
                del new_chunk
            
            # Force garbage collection every few chunks
            if batch_count % 5 == 0:
                gc.collect()
                
            # Extra aggressive cleanup every 20 chunks instead of 10
            if batch_count % 5 == 0:
                try:
                    # Multiple garbage collection passes
                    for _ in range(2):
                        gc.collect()
                    track_memory_usage(f"Aggressive cleanup after chunk {batch_count}", force_gc=True)
                except Exception as cleanup_error:
                    logger.warning(f"Aggressive cleanup failed at chunk {batch_count}: {str(cleanup_error)}")

        # Close content reader
        if hasattr(content, 'close'):
            content.close()
        del content

        track_memory_usage("Completed append_new_records_from_blob function", force_gc=True)
        return {
            "success": True,
            "total_appended": total_appended,
            "blob_name": blob_name
        }

    except Exception as e:
        logger.error(f"Error in append_new_records_from_blob: {str(e)}")
        if notify_job_update_func and job_id:
            try:
                await notify_job_update_func(
                    job_id,
                    "Failed",
                    f"Error appending new records from blob: {str(e)}"
                )
                await asyncio.sleep(0)
            except:
                pass
        return {
            "success": False,
            "error": str(e)
        }
    finally:
    # Ensure cleanup happens regardless of success or failure
        try:
            # Close content reader first if it exists
            if 'content' in locals() and content is not None:
                if hasattr(content, 'close'):
                    content.close()
                content = None
                
            # Clean up any remaining variables
            if 'existing_npis' in locals():
                del existing_npis
                
            # Clean up blob clients in reverse order
            if 'temp_blob_client' in locals() and temp_blob_client is not None:
                temp_blob_client = None
            if 'container_client' in locals() and container_client is not None:
                container_client = None
            if 'blob_service_client' in locals() and blob_service_client is not None:
                blob_service_client = None
            
            # Final aggressive garbage collection
            for _ in range(3):
                gc.collect()
            track_memory_usage("Final cleanup in append_new_records_from_blob", force_gc=True)
        except Exception as cleanup_error:
            logger.warning(f"Final cleanup failed in append_new_records_from_blob: {str(cleanup_error)}")


def generate_and_save_file_to_azure_blob(
    data: Union[pl.DataFrame, str, bytes],
    region: str,
    file_name_prefix: str = 'generated_data',
    connection_string: str = None,
    container_name: str = "hptsapis",
    separator: str = '|',
    encoding: str = 'utf-8',
    batch_size: int = 20000,
    metadata: Optional[Dict] = None,
    append_mode: bool = False
):
    """
    Generates a file from DataFrame and saves it to Azure Blob Storage,
    with option to append to an existing file.
    
    Args:
        data: DataFrame, string, or bytes to save
        region: Region code for file naming
        file_name_prefix: Prefix for the generated file name
        connection_string: Azure Blob Storage connection string (uses global_config if None)
        container_name: Container name for the blob
        separator: Column separator for CSV format
        encoding: Text encoding to use
        batch_size: Number of rows to process in each batch
        metadata: Optional metadata to include in response
        append_mode: Whether to append to existing file
        
    Returns:
        Dict with file metadata including file_id, file_name, blob_url, etc.
    """
    import uuid
    
    if connection_string is None:
        connection_string = global_config.AZURE_BLOB_STRING
    
    track_memory_usage("Starting Azure Blob file generation")
    
    # Initialize variables for proper cleanup
    blob_service_client = None
    container_client = None
    blob_client = None
    batch_df = None
    
    try:
        # Generate a unique identifier
        unique_id = str(uuid.uuid4())
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        
        # Set up blob name using region
        blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_{file_name_prefix}_{timestamp}_{unique_id[:8]}.txt"
        
        # Create a BlobServiceClient
        blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        
        # Get container client
        container_client = blob_service_client.get_container_client(container_name)
        
        # Check if container exists, create if not
        try:
            container_client.get_container_properties()
        except ResourceNotFoundError:
            print(f"Creating container: {container_name}")
            container_client.create_container()
        
        # Get blob client
        blob_client = blob_service_client.get_blob_client(
            container=container_name, 
            blob=blob_name
        )
        
        # Check if blob exists for append mode
        blob_exists = False
        if append_mode:
            try:
                blob_client.get_blob_properties()
                blob_exists = True
            except ResourceNotFoundError:
                blob_exists = False
        
        # Process data
        success = True
        row_count = 0
        
        if isinstance(data, pl.DataFrame):
            # No need to copy - work with original DataFrame to save memory
            total_rows = len(data)
            batch_count = (total_rows + batch_size - 1) // batch_size  # Ceiling division
            
            print(f"Writing {total_rows} rows to {blob_name} in {batch_count} batches")
            
            for i in range(0, total_rows, batch_size):
                # Track memory before each batch
                track_memory_usage(f"Before processing batch {(i//batch_size) + 1} of {batch_count}")
                
                # Get the current batch - use view instead of copy for better memory efficiency
                batch_df = data.slice(i, min(batch_size, total_rows - i))
                row_count += len(batch_df)
                
                # First batch should be created with header, subsequent batches without header
                is_first_batch = (i == 0) and not (append_mode and blob_exists)
                
                # Use the append_batch_to_azure_blob function
                result = append_batch_to_azure_blob(
                    batch_data=batch_df,
                    connection_string=connection_string,
                    container_name=container_name,
                    blob_name=blob_name,
                    create_if_not_exists=is_first_batch,
                    separator=separator,
                    encoding=encoding,
                    include_header=is_first_batch,
                    log_progress=True
                )
                
                if not result:
                    print(f"Failed to write batch {i//batch_size + 1} of {batch_count}")
                    success = False
                    break
                else:
                    print(f"Successfully wrote batch {i//batch_size + 1} of {batch_count} ({len(batch_df)} rows)")
                
                # IMMEDIATE CLEANUP AFTER EACH BATCH
                del batch_df
                batch_df = None
                
                # Force garbage collection after each batch
                gc.collect()
                
                # Extra aggressive cleanup every 2 batches for large datasets
                if (i // batch_size + 1) % 2 == 0:
                    try:
                        # Multiple garbage collection cycles
                        for _ in range(3):
                            gc.collect()
                        track_memory_usage(f"Aggressive cleanup after batch {(i//batch_size) + 1}", force_gc=True)
                    except Exception as cleanup_error:
                        print(f"Warning: Aggressive cleanup failed at batch {(i//batch_size) + 1}: {str(cleanup_error)}")
                else:
                    # Regular memory tracking
                    track_memory_usage(f"After processing batch {(i//batch_size) + 1}")
        
        elif isinstance(data, (str, bytes)):
            # Handle string or bytes content
            is_first_batch = not (append_mode and blob_exists)
            result = append_batch_to_azure_blob(
                batch_data=data,
                connection_string=connection_string,
                container_name=container_name,
                blob_name=blob_name,
                create_if_not_exists=is_first_batch,
                separator=separator,
                encoding=encoding,
                log_progress=True
            )
            success = result
            row_count = 1 if success else 0  # Placeholder for non-DataFrame data
        
        # Prepare metadata
        file_metadata = {
            "file_id": unique_id,
            "file_name": blob_name,
            "blob_url": f"https://{container_name}.blob.core.windows.net/{blob_name}",
            "container": container_name,
            "created_at": datetime.now().isoformat(),
            "separator": separator,
            "encoding": encoding,
            "success": success,
            "region": region
        }
        
        if isinstance(data, pl.DataFrame):
            file_metadata["row_count"] = row_count
        
        # Add additional metadata if provided
        if metadata:
            file_metadata.update(metadata)
        
        track_memory_usage("Completed Azure Blob file generation", force_gc=True)
        
        return file_metadata
        
    except Exception as e:
        logger.error(f"Error in generate_and_save_file_to_azure_blob: {str(e)}")
        return {
            "file_id": None,
            "success": False,
            "error": str(e),
            "file_name": None,
            "region": region
        }
        
    finally:
        # GUARANTEED CLEANUP regardless of success or failure
        try:
            # Clean up batch DataFrame if it exists
            if 'batch_df' in locals() and batch_df is not None:
                del batch_df
                
            # Clean up original data copy if we made one
            if 'data' in locals() and isinstance(data, pl.DataFrame):
                del data
                
            # Clean up Azure clients
            if blob_client is not None:
                del blob_client
            if container_client is not None:
                del container_client
            if blob_service_client is not None:
                del blob_service_client
            
            # Force multiple garbage collection cycles in finally block
            for _ in range(3):
                gc.collect()
                
            track_memory_usage("Final cleanup in generate_and_save_file_to_azure_blob", force_gc=True)
            
        except Exception as cleanup_error:
            print(f"Warning: Final cleanup failed in generate_and_save_file_to_azure_blob: {str(cleanup_error)}")


async def upload_to_azureblob(
    job_id: str,
    blob_name: str,
    file,  # UploadFile type from FastAPI
    job_store,
    notify_job_update_func,
    connection_string: str = None
):
    """
    Streams the file upload to Azure Blob Storage without loading the entire file into memory.
    
    Args:
        job_id: Unique identifier for the job
        blob_name: Name/path of the blob in Azure Storage
        file: UploadFile object from FastAPI (or similar file-like object)
        job_store: Job store instance for updating job status
        notify_job_update_func: Async function to notify job updates via WebSocket
        connection_string: Azure Blob Storage connection string (uses global config if None)
        
    Returns:
        bool: True if upload successful, False otherwise
    """
    import asyncio
    
    connection_str = connection_string or global_config.AZURE_BLOB_STRING
    
    try:
        blob_service_client = BlobServiceClient.from_connection_string(connection_str)
        container_client = blob_service_client.get_container_client("hptsapis")
        try:
            container_client.get_container_properties()
        except ResourceNotFoundError:
            container_client.create_container()
        blob_client = container_client.get_blob_client(blob_name)

        # Use the file.file (a SpooledTemporaryFile) as a stream
        file.file.seek(0)
        blob_client.upload_blob(file.file, overwrite=True)

        # Get file size (seek to end, then back)
        file.file.seek(0, 2)
        file_size_mb = file.file.tell() / (1024 * 1024)
        file.file.seek(0)

        job_store.update_one(
            {"job_id": job_id},
            {
                "original_filename": file.filename,
                "blob_name": blob_name,
                "blob_container": "hptsapis",
                "file_size_mb": file_size_mb,
                "message": "Uploading the trigger file.",
                "status": "Processing",  # String literal to avoid circular dependency
                "updated_at": datetime.now()
            }
        )
        
        # Determine status based on blob location
        # TEMP folder = intermediate file, still processing
        # TESTDATA folder = final output file, completed
        if "TEMP" in blob_name.upper():
            upload_status = "Processing"
            upload_message = "File uploaded to Azure Blob successfully. Starting data processing..."
        else:  # TESTDATA or other final locations
            upload_status = "Completed"
            upload_message = "File uploaded to Azure Blob successfully."

        # Notify via websocket
        await notify_job_update_func(
            job_id,
            upload_status,
            upload_message
        )
        await asyncio.sleep(0)
        return True
    except Exception as e:
        job_store.update_one(
            {"job_id": job_id},
            {
                "status": "Failed",  # String literal to avoid circular dependency
                "message": f"Failed: {str(e)}",
                "updated_at": datetime.now(),
                "error": str(e)
            }
        )
        await notify_job_update_func(
            job_id,
            "Failed",  # String literal to avoid circular dependency
            f"Failed to upload file: {str(e)}"
        )
        await asyncio.sleep(0)
        return False

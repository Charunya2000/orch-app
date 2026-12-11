"""
SQL Server utility functions for healthcare provider test data operations.

This module provides functions for SQL Server database operations:
- Asynchronous query execution with connection pooling
- Streaming query results to CSV files
- Error handling and connection management
- Region-based data querying and batch processing to Azure Blob Storage

MEMORY OPTIMIZATIONS (for AKS stability):
- query_sql_server(): Added chunksize parameter to read SQL results in chunks (default 10K rows)
  (prevents loading entire result set into memory at once)
- _execute_query(): Implements Polars-based chunk processing
- query_region_and_append_to_azure_blob(): Uses cursor.fetchmany() for true streaming

All functions use pyodbc with ODBC Driver 17 for SQL Server.
"""

import asyncio
import csv
import gc
import io
import logging
import re
import time
from datetime import date, datetime, time as dtime
from decimal import Decimal
from typing import Optional, Dict, Any, Union
import polars as pl
import pyodbc

from app.testdata_hppdm.azure_blob_utils import get_region_data_blob, append_batch_to_azure_blob

logger = logging.getLogger(__name__)

_BLOB_COLUMNS_CACHE: Dict[str, list] = {}


def _get_blob_columns_cached(region: str) -> list:
    cache_key = region.upper().replace('KP', '')
    cached_columns = _BLOB_COLUMNS_CACHE.get(cache_key)
    if cached_columns is not None:
        return cached_columns

    column_db_df = get_region_data_blob(region_code=cache_key, limit=2)
    blob_columns = _extract_blob_columns(column_db_df)
    _BLOB_COLUMNS_CACHE[cache_key] = blob_columns
    return blob_columns


def _log_sql_dataframe(df: pl.DataFrame, context: str, preview_rows: int = 5) -> None:
    """
    Log SQL DataFrame metadata and a small preview safely.
    """
    try:
        logger.info(
            "%s: SQL DataFrame retrieved with shape=(%s, %s)",
            context,
            df.height,
            df.width,
        )
        #logger.info("%s: SQL DataFrame columns=%s", context, df.columns)

        if df.height > 0 and logger.isEnabledFor(logging.DEBUG):
            preview_df = df.head(preview_rows)
            logger.debug(
                "%s: SQL DataFrame preview (top %s rows): %s",
                context,
                min(preview_rows, df.height),
                preview_df.to_dicts(),
            )
    except Exception as log_error:
        logger.warning("Failed to log SQL DataFrame preview: %s", log_error)


def _odbc_value(value: Any) -> str:
    """
    Safely format ODBC connection string values.
    Handles reserved characters such as ';' and braces in credentials.
    """
    text = "" if value is None else str(value)
    return "{" + text.replace("}", "}}") + "}"


def _make_unique_columns(columns) -> list:
    """
    Ensure SQL result column names are unique for Polars DataFrame creation.
    """
    seen: Dict[str, int] = {}
    unique_columns = []
    for column in columns:
        key = str(column)
        count = seen.get(key, 0)
        if count == 0:
            unique_columns.append(key)
        else:
            unique_columns.append(f"{key}_{count}")
        seen[key] = count + 1
    return unique_columns


def _rows_to_csv_bytes(
    rows,
    target_columns: list,
    separator: str = '|',
    encoding: str = 'utf-8',
    include_header: bool = False,
    blob_db_columns: list = None,
    drop_first_column: bool = True,
) -> bytes:
    """
    Convert raw SQL cursor rows directly to CSV-encoded bytes,
    bypassing Polars DataFrame creation entirely.

    This avoids the 2-3x memory amplification that occurs when converting
    rows → normalized list → Polars DataFrame → CSV string → bytes.

    If *blob_db_columns* is provided the first (len(blob_db_columns)+1)
    values of each row are selected and the header is mapped to
    ['STAGE_Index'] + blob_db_columns.
    
    If *drop_first_column* is True, the first column (typically STAGE_Index)
    is excluded from the output.
    """
    buf = io.BytesIO()

    if blob_db_columns:
        keep_count = len(blob_db_columns) + 1
        header_names = ['STAGE_Index'] + blob_db_columns
        
        # Apply first column dropping to blob_db_columns scenario
        if drop_first_column:
            keep_count = len(blob_db_columns)
            header_names = blob_db_columns
            start_index = 1  # Skip first column (STAGE_Index)
        else:
            start_index = 0
    else:
        keep_count = len(target_columns)
        header_names = target_columns
        
        # Apply first column dropping to regular scenario
        if drop_first_column and len(target_columns) > 1:
            keep_count = len(target_columns) - 1
            header_names = target_columns[1:]  # Skip first column name
            start_index = 1  # Skip first column data
        else:
            start_index = 0

    if include_header:
        buf.write((separator.join(header_names) + '\n').encode(encoding))

    for row in rows:
        # row is a pyodbc.Row – index-access is fastest
        values = []
        for i in range(start_index, start_index + keep_count):
            v = row[i]
            if v is None:
                values.append('')
            elif isinstance(v, str):
                values.append(v)
            elif isinstance(v, (bytes, bytearray, memoryview)):
                values.append(str(v))
            elif isinstance(v, (date, datetime, dtime)):
                values.append(str(v))
            elif isinstance(v, Decimal):
                values.append(str(v))
            else:
                values.append(str(v))
        buf.write((separator.join(values) + '\n').encode(encoding))

    result = buf.getvalue()
    buf.close()
    return result


def _rows_to_polars(rows, columns) -> pl.DataFrame:
    """
    Convert SQL rows and column names to a Polars DataFrame.
    """
    if not rows:
        return pl.DataFrame(schema=columns)

    expected_width = len(columns)

    try:
        return pl.DataFrame(
            rows,
            schema=columns,
            orient="row",
            strict=False,
            infer_schema_length=1024,
        )
    except Exception as fast_path_error:
        logger.debug("Fast SQL row conversion fallback triggered: %s", fast_path_error)

    normalized_rows = []
    mismatch_count = 0
    for row in rows:
        row_values = list(row) if not isinstance(row, list) else row
        row_width = len(row_values)
        if row_width != expected_width:
            mismatch_count += 1
            if row_width < expected_width:
                row_values = row_values + [None] * (expected_width - row_width)
            else:
                row_values = row_values[:expected_width]
        normalized_rows.append(row_values)

    if mismatch_count:
        logger.warning(
            "Normalized %s SQL rows with mismatched width (expected %s columns)",
            mismatch_count,
            expected_width,
        )

    def _value_family(value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, bool):
            return "bool"
        if isinstance(value, (int, float, Decimal)):
            return "number"
        if isinstance(value, str):
            return "text"
        if isinstance(value, (bytes, bytearray, memoryview)):
            return "bytes"
        if isinstance(value, (date, datetime, dtime)):
            return "temporal"
        return "other"

    mixed_column_indexes = []
    mixed_column_names = []
    sample_limit = min(len(normalized_rows), 2000)

    for index, column_name in enumerate(columns):
        families = set()
        for row_values in normalized_rows[:sample_limit]:
            family = _value_family(row_values[index])
            if family is not None:
                families.add(family)
                if len(families) > 1:
                    break

        should_coerce = len(families) > 1 and (
            "text" in families or "bytes" in families or "other" in families
        )

        if should_coerce:
            mixed_column_indexes.append(index)
            mixed_column_names.append(column_name)

    if mixed_column_indexes:
        logger.warning(
            "Coercing %s mixed SQL columns to Utf8 for stable Polars conversion: %s",
            len(mixed_column_names),
            mixed_column_names,
        )
        for row_values in normalized_rows:
            for index in mixed_column_indexes:
                value = row_values[index]
                if value is not None and not isinstance(value, str):
                    row_values[index] = str(value)

    try:
        return pl.DataFrame(
            normalized_rows,
            schema=columns,
            orient="row",
            strict=False,
            infer_schema_length=None,
        )
    except Exception as conversion_error:
        logger.warning("Row-wise Polars conversion failed, applying column-wise fallback: %s", conversion_error)

        column_data = {column_name: [] for column_name in columns}
        for row_values in normalized_rows:
            for index, column_name in enumerate(columns):
                value = row_values[index]
                if value is not None and not isinstance(value, (str, int, float, bool, bytes)):
                    value = str(value)
                column_data[column_name].append(value)

        return pl.DataFrame(
            {
                column_name: pl.Series(column_name, values, strict=False)
                for column_name, values in column_data.items()
            }
        )


def _extract_blob_columns(column_db_data) -> list:
    if column_db_data is None:
        return []

    if isinstance(column_db_data, pl.DataFrame):
        return column_db_data.columns if column_db_data.height > 0 else []

    if isinstance(column_db_data, list):
        if not column_db_data:
            return []
        first_item = column_db_data[0]
        if isinstance(first_item, dict):
            return list(first_item.keys())
        return []

    if isinstance(column_db_data, dict):
        return list(column_db_data.keys())

    return []


async def query_sql_server(
    db_server: str,
    db_database: str,
    db_username: str,
    db_password: str,
    query: str,
    params: Optional[tuple] = None,
    chunksize: Optional[int] = None,
    return_format: str = "polars"
) -> Union[pl.DataFrame, Dict[str, Any]]:
    """
    Asynchronously connect to Microsoft SQL Server and execute a query.
    
    Args:
        db_server: SQL Server hostname or IP
        db_database: Database name
        db_username: SQL Server authentication username
        db_password: SQL Server authentication password
        query: SQL query to execute
        params: Optional parameters for parameterized queries
        chunksize: If provided (e.g., 10000), reads query results in chunks
                   to reduce memory usage. Recommended for queries returning >50k rows.
        return_format: Output format ("polars" supported)
        
    Returns:
        DataFrame with query results, or dict with error information
    """
    try:
        # Build connection string
        conn_str = (
            f"DRIVER={{ODBC Driver 17 for SQL Server}};"
            f"SERVER={_odbc_value(db_server)};"
            f"DATABASE={_odbc_value(db_database)};"
            f"UID={_odbc_value(db_username)};"
            f"PWD={_odbc_value(db_password)};"
            f"TrustServerCertificate=yes;"
        )
        
        # Run database operations in a thread pool to avoid blocking the event loop
        return await asyncio.to_thread(
            lambda: _execute_query(conn_str, query, params, chunksize=chunksize, return_format=return_format)
        )
        
    except Exception as e:
        print(f"Error: {str(e)}")
        raise

def _execute_query(
    conn_str: str,
    query: str,
    params: Optional[tuple] = None,
    job_id: Optional[str] = None,
    notify_job_update_func: Optional[callable] = None,
    chunksize: Optional[int] = None,
    return_format: str = "polars"
) -> Union[pl.DataFrame, Dict[str, str]]:
    """
    Helper function to execute query in thread pool.
    
    Args:
        conn_str: ODBC connection string
        query: SQL query to execute
        params: Optional query parameters
        job_id: Optional job ID for status updates (unused in current implementation)
        notify_job_update_func: Optional callback for job updates (unused in current implementation)
        chunksize: If provided, read query results in chunks to reduce memory usage.
                   Returns concatenated DataFrame. For very large results, consider
                   using cursor.fetchmany() pattern instead.
        return_format: Output format ("polars" supported)
        
    Returns:
        DataFrame with query results, or dict with error information
    """
    conn = None
    cursor = None
    try:
        conn = pyodbc.connect(conn_str, timeout=60)
        cursor = conn.cursor()
        if params:
            cursor.execute(query, params)
        else:
            cursor.execute(query)

        columns = [column[0] for column in cursor.description]
        unique_columns = _make_unique_columns(columns)
        if unique_columns != columns:
            logger.warning("Duplicate SQL column names detected; renamed columns for Polars compatibility")

        # Use chunked reading for large result sets if requested
        if chunksize:
            chunk_frames = []
            _chunk_count = 0
            while True:
                rows = cursor.fetchmany(chunksize)
                if not rows:
                    break
                # Convert to Polars immediately, then release Python tuples —
                # tuple list and Polars frame must NOT coexist in memory
                chunk_pl = _rows_to_polars(rows, unique_columns)
                del rows  # ← explicitly free tuple list before next fetch
                chunk_frames.append(chunk_pl)
                del chunk_pl
                _chunk_count += 1
                
                # Incrementally concat every 10 chunks to bound the number
                # of live frames (prevents holding 40+ small frames at once)
                if _chunk_count % 10 == 0 and len(chunk_frames) > 1:
                    merged = pl.concat(chunk_frames, how="vertical_relaxed", rechunk=False)
                    chunk_frames.clear()
                    chunk_frames.append(merged)
                    del merged
                    gc.collect()

            if not chunk_frames:
                return pl.DataFrame(schema=unique_columns)

            # rechunk=False avoids allocating a third contiguous copy of the data
            result_pl = pl.concat(chunk_frames, how="vertical_relaxed", rechunk=False)
            del chunk_frames  # ← free the list of per-chunk DataFrames
            return result_pl

        rows = cursor.fetchall()
        if not rows:
            return pl.DataFrame(schema=unique_columns)

        result_pl = _rows_to_polars(rows, unique_columns)
        del rows
        return result_pl
            
    except pyodbc.Error as e:
        error_message = f"Database query failed: {e}"
        logger.error(error_message)
        return {"error": error_message, "status": "FAILED"}
    except Exception as e:
        # Handle SQL conversion errors and other exceptions
        error_str = str(e)
        if "Invalid column name" in error_str:
            # Extract column names from the error
            column_matches = re.findall(r"Invalid column name '([^']*)'", error_str)
            if column_matches:
                invalid_columns = "', '".join(column_matches)
                error_message = f"Database columns not found: '{invalid_columns}'. Please verify the region configuration and database schema match your request."
            else:
                error_message = f"Database column names don't match the expected schema. Details: {error_str}"
        else:
            error_message = f"Database query execution failed: {error_str}"
        
        logger.error(error_message)
        return {"error": error_message, "status": "FAILED"}
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()


async def query_sql_server_streaming(
    server: str,
    database: str,
    username: str,
    password: str,
    query: str,
    output_path: str,
    params: Optional[tuple] = None
) -> str:
    """
    Connect to Microsoft SQL Server and stream results directly to a CSV file.
    
    This function is designed for large result sets that would consume too much
    memory if loaded into a DataFrame. Results are written directly to disk
    in batches to minimize memory usage.
    
    Args:
        server: SQL Server hostname or IP
        database: Database name
        username: SQL Server authentication username
        password: SQL Server authentication password
        query: SQL query to execute
        output_path: Path to write CSV output
        params: Optional parameters for parameterized queries
        
    Returns:
        Path to the CSV file containing results
    """
    try:
        # Build connection string
        conn_str = (
            f"DRIVER={{ODBC Driver 17 for SQL Server}};"
            f"SERVER={_odbc_value(server)};"
            f"DATABASE={_odbc_value(database)};"
            f"UID={_odbc_value(username)};"
            f"PWD={_odbc_value(password)};"
        )
        
        # Establish connection
        conn = pyodbc.connect(conn_str, timeout=60)
        print("Connection established successfully.")
        
        # Create cursor and execute query
        cursor = conn.cursor()
        if params:
            cursor.execute(query, params)
        else:
            cursor.execute(query)
            
        # Get column names
        columns = [column[0] for column in cursor.description]
        
        # Stream results directly to CSV file
        with open(output_path, 'w', newline='') as csvfile:
            writer = csv.writer(csvfile, delimiter='|')
            writer.writerow(columns)  # Write header
            
            # Fetch and write rows in batches to minimize memory usage
            batch_size = 10000
            while True:
                rows = cursor.fetchmany(batch_size)
                if not rows:
                    break
                    
                # Write batch to file
                writer.writerows(rows)
                
                # Force garbage collection
                gc.collect()
        
        return output_path
        
    except Exception as e:
        print(f"Error: {str(e)}")
        raise
        
    finally:
        # Ensure connection is closed
        if 'conn' in locals() and conn:
            conn.close()


# Region-specific configuration dictionaries for SQL operations
def _get_region_configs(region: str) -> Dict[str, Dict[str, str]]:
    """
    Get region-specific SQL and data configurations.
    
    Args:
        region: Region code (WA, CO, GA, etc.)
        
    Returns:
        Dictionary with region-specific mappings
    """
    return {
        'table_region': {
            'WA': 'STAGE_WA_ALL', 'CO': 'STAGE_CO_ALL', 'GA': 'STAGE_GA2_ALL',
            'HI': 'STAGE_HI_ALL', 'MAS': 'STAGE_MAS_ALL', 'NCAL': 'STAGE_NCAL_ALL',
            'NW': 'STAGE_NW_ALL', 'SCAL': 'STAGE_SCAL_ALL'
        },
        'provider_npi_column_region': {
            'WA': '96-Pvd_NPI', 'CO': '96-Pvd_NPI', 'GA': '96-Pvd_NPI',
            'HI': 'provnpi', 'MAS': 'ProvNPI', 'NCAL': '96-Pvd_NPI',
            'SCAL': '96-Pvd_NPI', 'NW': 'Provider NPI'
        },
        'sql_pvdnpi_column_region': {
            'WA': 'PVD_NPI', 'CO': 'PVD_NPI', 'GA': 'PVD_NPI',
            'HI': 'PROVNPI', 'MAS': 'PROVIDER_NPI', 'NCAL': 'PVD_NPI',
            'SCAL': 'PVD_NPI', 'NW': 'PROVIDER_NPI'
        },
        'sql_identifier_column_region': {
            'WA': 'IDENTIFIER', 'CO': 'IDENTIFIER', 'GA': 'IDENTIFIER',
            'HI': 'IDENTIFIER', 'MAS': 'IDENTIFIER', 'NCAL': 'IDENTIFIER',
            'SCAL': 'IDENTIFIER', 'NW': 'IDENTIFIER'
        },
        'collection_region': {
            'WA': 'WA_batch', 'CO': 'CO_batch', 'GA': 'GA_batch',
            'HI': 'HI_batch', 'MAS': 'MAS_batch', 'NCAL': 'NCAL_batch',
            'NW': 'NW_batch', 'SCAL': 'SCAL_batch'
        },
        'known_separators': {
            'WA': '|', 'CO': '|', 'GA': '|', 'HI': '|',
            'MAS': '|', 'NCAL': '|', 'SCAL': '|'
        },
        'known_encodings': {
            'WA': 'utf8', 'CO': 'latin1', 'GA': 'latin-1',
            'HI': 'Windows-1252', 'MAS': 'ascii', 'NCAL': 'utf-8',
            'NW': 'Windows-1252', 'SCAL': 'utf-8'
        }
    }


async def region_data_sql_db(
    region: str,
    sql_table_name: str = None,
    provider_npi_column: str = None,
    sql_query: str = None,
    db_name: str = None,
    db_credentials: Dict[str, Dict[str, str]] = None,
    get_region_data_blob_func: Optional[callable] = None,  # Deprecated, ignored
    track_memory_usage_func: Optional[callable] = None,
    return_format: str = "polars",
    chunksize: int = 10000,
) -> Union[pl.DataFrame, str]:
    """
    Query data from SQL database for a specific region with schema validation.
    
    Args:
        region: Region code (WA, CO, GA, etc.)
        sql_table_name: Optional override for SQL table name
        provider_npi_column: Optional override for provider NPI column name
        sql_query: Optional custom SQL query to execute
        db_name: Database credentials key (EPDM, EPDM_SITPDS, etc.)
        db_credentials: Database credentials dictionary
        get_region_data_blob_func: Deprecated parameter, no longer used (kept for backward compatibility)
        track_memory_usage_func: Function to track memory usage
        return_format: Output format ("polars" supported)
        chunksize: SQL fetchmany chunk size for chunked read path
        
    Returns:
        DataFrame with query results, or "FAILED" string on error
    """
    # Normalize region code
    region = region.upper().replace('KP', '')
    
    # Get region configs
    configs = _get_region_configs(region)
    
    # Track memory if function provided
    if track_memory_usage_func:
        track_memory_usage_func("Starting SQL query for region")
    
    table_name = sql_table_name or configs['table_region'].get(region)
    npi_column = provider_npi_column or configs['provider_npi_column_region'].get(region)
    
    if not table_name:
        raise ValueError(f"No SQL table mapping found for region: {region}")
    
    if not npi_column:
        raise ValueError(f"No provider NPI column mapping found for region: {region}")
    
    # Build SQL query if not provided
    creds = db_credentials.get(db_name.upper()) if db_credentials else {}
    db_server = creds.get("db_server")
    db_database = creds.get("db_database")
    db_username = creds.get("db_username")
    db_password = creds.get("db_password")
    
    sql_npi_column = configs['sql_pvdnpi_column_region'].get(region)
    sql_identifier = configs['sql_identifier_column_region'].get(region, 'IDENTIFIER')
    
    if sql_query is None:
        if region != 'WA':
            sql_query = f"SELECT * FROM {db_database}.epdm.{table_name} ORDER BY {sql_npi_column} \
            OFFSET 0 ROWS FETCH NEXT 50000 ROWS ONLY"
        else:
            sql_query = f"SELECT * FROM {db_database}.epdm.{table_name} WHERE {sql_identifier}= 'I' ORDER BY {sql_npi_column} \
                OFFSET 0 ROWS FETCH NEXT 50000 ROWS ONLY"
    
    # Resolve blob schema before SQL query so schema lookup doesn't overlap with large SQL DataFrame in memory
    blob_db_columns = _get_blob_columns_cached(region)

    # Track memory before query
    if track_memory_usage_func:
        track_memory_usage_func("Before SQL query execution")
    
    # Execute SQL query with chunking for better memory efficiency
    # Use chunksize=10000 to read results in batches
    sql_pl = await query_sql_server(
        db_server=db_server,
        db_database=db_database,
        db_username=db_username,
        db_password=db_password,
        query=sql_query,
        chunksize=chunksize,
        return_format="polars"
    )
    
    # Check if SQL query returned an error
    if isinstance(sql_pl, dict) and "error" in sql_pl:
        raise Exception(sql_pl["error"])

    # Track memory after query
    if track_memory_usage_func:
        track_memory_usage_func("After SQL query execution")

    # Reshape SQL result
    if sql_pl is not None and sql_pl.height > 0:

        if blob_db_columns and len(blob_db_columns) > 0:
            # Validate column count
            if sql_pl.width < len(blob_db_columns) + 1:
                raise ValueError(
                    f"SQL query returned {sql_pl.width} columns, but expected at least {len(blob_db_columns) + 1} columns "
                    f"based on blob storage schema for region {region}."
                )

            # ✅ Drop unneeded columns immediately — before any logging or validation
            # so the wide DataFrame is eligible for GC as early as possible
            selected_columns = sql_pl.columns[0:len(blob_db_columns) + 1]
            sql_pl = sql_pl.select(selected_columns)

            rename_map = {sql_pl.columns[0]: 'STAGE_Index'}
            for idx, target_col in enumerate(blob_db_columns, start=1):
                rename_map[sql_pl.columns[idx]] = target_col
            sql_pl = sql_pl.rename(rename_map)

        # Log the already-narrowed frame (not the wide one)
        _log_sql_dataframe(sql_pl, f"region_data_sql_db[{region}] reshaped")

        return sql_pl
    else:
        raise ValueError(
            f"SQL query returned no data for region {region}. "
            f"Query: {sql_query}. "
            f"Please verify the query and that data exists in the database."
        )


async def query_region_and_append_to_azure_blob(
    connection_string: str,
    container_name: str,
    blob_name: str,
    region: str,
    db_name: str,
    db_credentials: Dict[str, Dict[str, str]],
    sql_query: str = None,
    batch_size: int = 20000,
    separator: str = '|',
    encoding: str = 'utf-8',
    include_header: bool = False,
    log_progress: bool = True,
    notify_job_update_func: Optional[callable] = None,
    job_id: str = None,
    get_region_data_blob_func: Optional[callable] = None,
    append_batch_to_azure_blob_func: Optional[callable] = None,
    track_memory_usage_func: Optional[callable] = None,
    job_status_enum: Optional[Any] = None
) -> Dict[str, Any]:
    """
    Query data from region and append results to Azure Blob Storage in batches.
    
    Args:
        connection_string: Azure Blob Storage connection string
        container_name: Container name for the blob
        blob_name: Name of the blob to append data to
        region: Region code (CO, WA, etc.)
        db_name: Database credentials key
        db_credentials: Database credentials dictionary
        sql_query: Custom SQL query to execute (optional)
        batch_size: Number of rows to process in each batch
        separator: Column separator for CSV format
        encoding: Text encoding to use
        include_header: Whether to include header row in first batch
        log_progress: Whether to log progress
        notify_job_update_func: Optional async function for job status updates
        job_id: Optional job ID for status updates
        get_region_data_blob_func: Function to get region data blob
        append_batch_to_azure_blob_func: Function to append batch to blob
        track_memory_usage_func: Function to track memory usage
        job_status_enum: JobStatus enum for status updates
        
    Returns:
        Dict with metadata about the operation
    """
    logger = logging.getLogger(__name__)
    
    start_time = time.time()
    total_rows = 0
    total_batches = 0
    conn = None
    cursor = None
    _blob_svc = None
    
    if track_memory_usage_func:
        track_memory_usage_func("Starting query_region_and_append_to_azure_blob function")
    
    try:
        # Normalize region code
        region = region.upper().replace('KP', '')
        
        # Get region configs
        configs = _get_region_configs(region)
        
        if log_progress:
            logger.info(f"Starting query for region {region}")
        
        if notify_job_update_func and job_id and job_status_enum:
            await notify_job_update_func(
                job_id,
                job_status_enum.PROCESSING,
                f"Starting data query for region {region}"
            )
            await asyncio.sleep(0)
        
        # SQL Connection setup
        creds = db_credentials.get(db_name)
        db_server = creds["db_server"]
        db_database = creds["db_database"]
        db_username = creds["db_username"]
        db_password = creds["db_password"]
        
        # Generate SQL query if not provided
        stage_index = f"STAGE_{region}_ALL_IK"
        pvd_npi_sql = configs['sql_pvdnpi_column_region'].get(region, 'PVD_NPI')
        identifier_sql = configs['sql_identifier_column_region'].get(region, 'IDENTIFIER')
        
        if sql_query is None:
            table_name = configs['table_region'].get(region)
            if not table_name:
                raise ValueError(f"No SQL table mapping found for region: {region}")
            
            if region != 'WA':
                sql_query = f"SELECT * FROM {db_database}.epdm.{table_name} ORDER BY {stage_index}"
            else:
                sql_query = f"SELECT * FROM {db_database}.epdm.{table_name} WHERE {identifier_sql}= 'I' ORDER BY {pvd_npi_sql}"
        
        # Build connection string and connect
        conn_str = (
            f"DRIVER={{ODBC Driver 17 for SQL Server}};"
            f"SERVER={_odbc_value(db_server)};"
            f"DATABASE={_odbc_value(db_database)};"
            f"UID={_odbc_value(db_username)};"
            f"PWD={_odbc_value(db_password)};"
            f"TrustServerCertificate=yes;"
        )
        
        conn = pyodbc.connect(conn_str, timeout=60)
        logger.info("Connection established successfully.")
        
        # Create cursor and execute query
        cursor = conn.cursor()
        await asyncio.to_thread(cursor.execute, sql_query)
        
        # Get column names for header
        columns = [column[0] for column in cursor.description]
        
        # Initialize Azure blob
        is_first_batch = True
        effective_get_region_data_blob = get_region_data_blob_func or get_region_data_blob
        effective_append_batch_to_azure_blob = append_batch_to_azure_blob_func or append_batch_to_azure_blob

        blob_db_columns = _BLOB_COLUMNS_CACHE.get(region)
        if blob_db_columns is None:
            column_db_df = effective_get_region_data_blob(region_code=region, limit=3)
            blob_db_columns = _extract_blob_columns(column_db_df)
            _BLOB_COLUMNS_CACHE[region] = blob_db_columns
        # Cache unique column names once — avoids recalculating per batch
        unique_columns = _make_unique_columns(columns)
        expected_columns = ['STAGE_Index'] + blob_db_columns if blob_db_columns else unique_columns
        
        # ── Create a single BlobServiceClient & append-blob handle ──
        # Reused across ALL batches to avoid per-batch HTTP connection overhead
        # and the memory cost of repeatedly instantiating service clients.
        from azure.storage.blob import BlobServiceClient as _BlobSvc, ContentSettings
        _blob_svc = _BlobSvc.from_connection_string(connection_string)
        _container_client = _blob_svc.get_container_client(container_name)
        _blob_client = _container_client.get_blob_client(blob_name)

        # Ensure the append blob exists (created by the earlier
        # generate_and_save_file_to_azure_blob call, but guard anyway)
        try:
            _blob_client.get_blob_properties()
        except Exception:
            try:
                _blob_client.create_append_blob(
                    content_settings=ContentSettings(content_type='text/plain')
                )
            except Exception:
                pass  # may already exist from a race

        # Process in batches — stream SQL rows directly to CSV bytes
        # to avoid the 2-3× memory amplification of _rows_to_polars.
        while True:
            if track_memory_usage_func:
                track_memory_usage_func(f"Before fetching batch {total_batches + 1}")
            
            rows = await asyncio.to_thread(cursor.fetchmany, batch_size)
            
            if not rows:
                break
            
            batch_size_actual = len(rows)
            total_rows += batch_size_actual
            total_batches += 1
            
            # ── Convert rows directly to CSV bytes — no Polars intermediate ──
            batch_include_header = include_header if is_first_batch else False
            csv_bytes = _rows_to_csv_bytes(
                rows,
                target_columns=unique_columns,
                separator=separator,
                encoding=encoding,
                include_header=batch_include_header,
                blob_db_columns=blob_db_columns if blob_db_columns else None,
                drop_first_column=True,  # Drop first column (STAGE_Index) for SQL data
            )

            # Free raw rows immediately — csv_bytes is the only copy we need
            del rows
            rows = None

            if track_memory_usage_func:
                track_memory_usage_func(f"After converting batch {total_batches} to CSV bytes ({len(csv_bytes)} bytes)")
            
            # ── Append directly to the already-open blob client ──
            _blob_client.append_block(csv_bytes)
            appended_kb = len(csv_bytes) / 1024

            del csv_bytes
            csv_bytes = None
            
            # Single gc pass is sufficient — we only had one large allocation
            gc.collect()
            
            if log_progress:
                logger.info(f"Appended batch {total_batches} ({batch_size_actual} rows, {appended_kb:.2f} KB)")
                print(f"Appended {appended_kb:.2f} KB to blob {blob_name}")
            
            # Send status update every few batches
            if notify_job_update_func and job_id and job_status_enum and total_batches % 5 == 0:
                await notify_job_update_func(
                    job_id,
                    job_status_enum.PROCESSING,
                    f"Processed {total_rows} rows ({total_batches} batches)"
                )
                await asyncio.sleep(0)
            
            # Periodic deeper cleanup
            if total_batches % 4 == 0:
                gc.collect(0)
                gc.collect(1)
                gc.collect(2)
                if track_memory_usage_func:
                    track_memory_usage_func(f"After processing batch {total_batches}", force_gc=True)
            
            is_first_batch = False
        
        # Calculate metrics
        elapsed_time = time.time() - start_time
        rows_per_second = total_rows / elapsed_time if elapsed_time > 0 else 0
        
        if log_progress:
            logger.info(f"Query and append completed: {total_rows} rows in {elapsed_time:.2f} seconds "
                       f"({rows_per_second:.2f} rows/sec)")
        
        if notify_job_update_func and job_id and job_status_enum:
            await notify_job_update_func(
                job_id,
                job_status_enum.COMPLETED,
                f"Successfully appended {total_rows} rows from region {region} to blob"
            )
            await asyncio.sleep(0)
        
        return {
            "success": True,
            "total_rows": total_rows,
            "total_batches": total_batches,
            "elapsed_seconds": elapsed_time,
            "rows_per_second": rows_per_second,
            "blob_name": blob_name,
            "region": region
        }
        
    except Exception as e:
        error_msg = f"Error in query_region_and_append_to_azure_blob: {str(e)}"
        logger.error(error_msg)
        
        if notify_job_update_func and job_id and job_status_enum:
            try:
                await notify_job_update_func(
                    job_id,
                    job_status_enum.FAILED,
                    f"Error appending region data: {str(e)}"
                )
                await asyncio.sleep(0)
            except:
                pass
        
        return {
            "success": False,
            "error": str(e),
            "total_rows": total_rows,
            "total_batches": total_batches,
            "region": region
        }
        
    finally:
        if cursor:
            cursor.close()
            cursor = None
        
        if conn:
            conn.close()
            conn = None
        
        # Close the shared BlobServiceClient
        try:
            if _blob_svc is not None:
                _blob_svc.close()
                _blob_svc = None
        except Exception:
            pass
        
        # Explicitly null batch variables
        try:
            csv_bytes = None  # noqa: F841
        except Exception:
            pass
        try:
            rows = None  # noqa: F841
        except Exception:
            pass
        
        # Garbage collection
        for gen in range(3):
            gc.collect(gen)
        
        gc.collect()
        if track_memory_usage_func:
            track_memory_usage_func("End of query_region_and_append_to_azure_blob function", force_gc=True)

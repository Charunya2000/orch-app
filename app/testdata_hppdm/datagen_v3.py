import os
import json
#import pprint
import glob

from typing import List, Dict, Any, Optional, Union, BinaryIO
from enum import Enum
from fastapi.background import BackgroundTasks
from fastapi import WebSocket, WebSocketDisconnect, WebSocketException
import asyncio 
import time
import pyodbc  
import psutil  # Add this import for memory tracking
import gc      # For garbage collection
import threading 
import csv
import traceback

import logging # For better logging



from pydantic import BaseModel, Field
import polars as pl
import numpy as np
import random
import requests


import msal
import jwt
import requests
import re
import httpx


from datetime import datetime
from bson import ObjectId
import base64
import uuid
import io
from gridfs import GridFS

from fastapi import APIRouter, Header, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse, StreamingResponse
from langchain_core.messages import HumanMessage, SystemMessage, AIMessage
from langchain_core.runnables.config import RunnableConfig
from app._KPLangChainLLMNexus import create_kp_langchain_llm, KPLangChainLLM
from app.testdata_hppdm.prompt_templates import (
    REFINE_SCENARIO_PROMPT,
    RECORD_MAPPING,
    GENERATE_DATA,
    GENERATE_DATA_LIMITED,
    GENERATE_TEST_DATA_LIMITED,
    GENERATE_TEST_FREE,
    GENERATE_TEST_MAP_COMPLEX,
    GENERATE_TEST_DATA_COMPLEX,
    JIRA_ISSUE_TYPE,
    PARSE_COLUMN_TRANSFORMATION,
    JIRA_DEFECT_Complex,
    JIRA_DEFECT
)
from app.testdata_hppdm.azure_blob_job_store import AzureBlobJobStore
from app.testdata_hppdm.sharepoint_downloader import SharePointDownloader
from app.testdata_hppdm.memory_utils import (
    log_memory_usage,
    track_memory_usage,
    cleanup_request_memory,
    global_memory_cleanup,
    cleanup_after_request_completion
)
from app.testdata_hppdm.blob_readers import BlobReader, HybridBlobReader
from app.testdata_hppdm.datagen_utils import (
    get_jira_defect, 
    make_error_user_friendly_with_llm,
    extract_json,
    extract_transformation_details,
    map_json_records_split
)
from app.testdata_hppdm.azure_blob_utils import (
    get_region_data_blob,
    append_batch_to_azure_blob,
    region_data_from_file,
    append_new_records_from_blob,
    generate_and_save_file_to_azure_blob,
    upload_to_azureblob
)
from app.testdata_hppdm.transformation_utils import (
    apply_conditions_to_data,
    apply_transformation_to_batch,
    _apply_value_generation
)
from app.testdata_hppdm.sql_utils import (
    query_sql_server,
    query_sql_server_streaming,
    region_data_sql_db,
    query_region_and_append_to_azure_blob
)
from app.testdata_hppdm.combine_utils import run_combine_on_local_csv
from langchain_core.documents import Document
from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, ContentSettings, ContainerClient, BlobClient, DelimitedTextDialect, BlobQueryError
from app.services.db_service import DBService
from app.config import Config
#from app.auth2.models import AuthService


#from pymongo import MongoClient
#import certifi

from app.testdata_hppdm.memory_tracker import MemoryTracker, start_monitoring, print_memory_stats
import logging

# start_with_autosave = getattr(MemoryTracker.get_instance(), 'start_with_autosave', None)
# if callable(start_with_autosave):
#     start_with_autosave(interval=1.0, print_interval=10, save_interval=1)
# else:
#     # Fall back to regular monitoring
#     start_monitoring(interval=1.0, print_interval=10)

logger = logging.getLogger(__name__)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    filename='orchestration-app.log',  # <--- log file name
    filemode='a'  # append mode
)


gendata_router = APIRouter()
global_config = Config()

# Thread lock for safe memory cleanup
cleanup_lock = threading.Lock()

# Global LLM instance - initialized early
llm: KPLangChainLLM = None

# Initialize LLM asynchronously at startup
async def init_llm():
    global llm
    if llm is None:
        logger.info("Initializing NexusOS LLM at startup...")
        llm = await create_kp_langchain_llm(
            model=global_config.DEPLOYMENT_NAME_GEN,
            temperature=0,
            max_tokens=16000
        )
        if llm is None:
            logger.error("Failed to initialize NexusOS LLM.")
        else:
            logger.info("NexusOS LLM initialized successfully.")
    return llm


def _is_failed_or_empty_batch(batch_data) -> bool:
    if batch_data is None:
        return True
    if isinstance(batch_data, str) and batch_data == "FAILED":
        return True
    if isinstance(batch_data, pl.DataFrame):
        return batch_data.is_empty()
    return False


def _drop_first_column_if_present(batch_data):
    if isinstance(batch_data, pl.DataFrame):
        if batch_data.width > 0:
            return batch_data.drop(batch_data.columns[0])
        return batch_data
    return batch_data


def _is_dataframe_object(data) -> bool:
    return isinstance(data, pl.DataFrame)


def _resolve_identifier_column_name(df: pl.DataFrame, preferred_column: Optional[str]) -> Optional[str]:
    if preferred_column and preferred_column in df.columns:
        return preferred_column

    candidate_columns = ["0-Identifier", "Identifier", "IDENTIFIER"]
    lower_to_actual = {column.lower(): column for column in df.columns}

    if preferred_column:
        preferred_lower = preferred_column.lower()
        if preferred_lower in lower_to_actual:
            return lower_to_actual[preferred_lower]

    for candidate in candidate_columns:
        if candidate in df.columns:
            return candidate
        candidate_lower = candidate.lower()
        if candidate_lower in lower_to_actual:
            return lower_to_actual[candidate_lower]

    return None


def _iter_polars_csv_chunks(content, separator: str, batch_size: int):
    csv_reader = csv.reader(content, delimiter=separator)

    try:
        header_row = next(csv_reader)
    except StopIteration:
        return

    header = [str(col).strip() for col in header_row]
    batch_rows = []

    for row in csv_reader:
        if not row:
            continue

        if len(row) < len(header):
            row = row + [''] * (len(header) - len(row))
        elif len(row) > len(header):
            row = row[:len(header)]

        batch_rows.append(row)

        if len(batch_rows) >= batch_size:
            yield pl.DataFrame(batch_rows, schema=header, orient="row")
            batch_rows = []

    if batch_rows:
        yield pl.DataFrame(batch_rows, schema=header, orient="row")


def _collect_lazy_safe(lazy_frame: pl.LazyFrame) -> pl.DataFrame:
    try:
        return lazy_frame.collect(streaming=True)
    except Exception:
        return lazy_frame.collect()


def _optimize_lazyframe_for_memory(
    lazy_frame: pl.LazyFrame,
    select_columns: Optional[List[str]] = None,
    filter_any_not_null_columns: Optional[List[str]] = None,
    cast_utf8_columns: Optional[List[str]] = None,
    preserve_utf8_columns: Optional[List[str]] = None,
    use_categorical_for_utf8: bool = True,
) -> pl.LazyFrame:
    schema = lazy_frame.collect_schema()
    available_columns = set(schema.names())
    available_columns_map = {column.lower(): column for column in available_columns}

    if select_columns:
        selected = [column for column in select_columns if column in available_columns]
        if selected:
            lazy_frame = lazy_frame.select([pl.col(column) for column in selected])
            available_columns = set(selected)

    if filter_any_not_null_columns:
        not_null_columns = [column for column in filter_any_not_null_columns if column in available_columns]
        if not_null_columns:
            lazy_frame = lazy_frame.filter(pl.any_horizontal([pl.col(column).is_not_null() for column in not_null_columns]))

    if cast_utf8_columns:
        utf8_columns = []
        for column in cast_utf8_columns:
            if column in available_columns:
                utf8_columns.append(column)
                continue
            resolved = available_columns_map.get(column.lower())
            if resolved:
                utf8_columns.append(resolved)
        if utf8_columns:
            lazy_frame = lazy_frame.with_columns([pl.col(column).cast(pl.Utf8).alias(column) for column in utf8_columns])
    else:
        utf8_columns = []

    preserved_utf8_columns = set(utf8_columns)
    if preserve_utf8_columns:
        for column in preserve_utf8_columns:
            if column in available_columns:
                preserved_utf8_columns.add(column)
                continue
            resolved = available_columns_map.get(column.lower())
            if resolved:
                preserved_utf8_columns.add(resolved)

    schema = lazy_frame.collect_schema()
    downcast_exprs = []
    categorical_exprs = []

    for column_name, dtype in schema.items():
        if dtype == pl.Int64:
            downcast_exprs.append(pl.col(column_name).cast(pl.Int32).alias(column_name))
        elif dtype == pl.Float64:
            downcast_exprs.append(pl.col(column_name).cast(pl.Float32).alias(column_name))
        elif (
            use_categorical_for_utf8
            and dtype == pl.Utf8
            and column_name not in preserved_utf8_columns
        ):
            categorical_exprs.append(pl.col(column_name).cast(pl.Categorical).alias(column_name))

    if downcast_exprs:
        lazy_frame = lazy_frame.with_columns(downcast_exprs)

    if categorical_exprs:
        lazy_frame = lazy_frame.with_columns(categorical_exprs)

    return lazy_frame


SCENARIO_SQL_SAMPLE_ROWS = 5000   # Reduced from 20000 — only ~2000 samples are used for LLM
FREE_STYLE_SQL_SAMPLE_ROWS = 2000

db_credentials = {
        "EPDM": {
            "db_server": global_config.EPDM_SERVER,
            "db_username": global_config.EPDM_USERNAME,
            "db_password": global_config.EPDM_PASSWORD,
            "db_database": global_config.EPDM_DATABASE,
        },
        "EPDM_SITPDS": {
            "db_server": global_config.EPDM_SERVER_sitpds,
            "db_username": global_config.EPDM_USERNAME_sitpds,
            "db_password": global_config.EPDM_PASSWORD_sitpds,
            "db_database": global_config.EPDM_DATABASE_sitpds,
        },
        "EPDM_UATPDM": {
            "db_server": global_config.EPDM_SERVER_uatpdm,
            "db_username": global_config.EPDM_USERNAME_uatpdm,
            "db_password": global_config.EPDM_PASSWORD_uatpdm,
            "db_database": global_config.EPDM_DATABASE_uatpdm,
        },
        "EPDM_SITPDM": {
            "db_server": global_config.EPDM_SERVER_sitpdm,
            "db_username": global_config.EPDM_USERNAME_sitpdm,
            "db_password": global_config.EPDM_PASSWORD_sitpdm,
            "db_database": global_config.EPDM_DATABASE_sitpdm,
        }

    }


logger.info(f"DB Credentials loaded: {db_credentials.keys()}")



tenant_id = global_config.SHAREPOINT_TENANTID
client_id = global_config.SHAREPOINT_CLIENTID
thumbprint = global_config.SHAREPOINT_THUMBPRINT
private_key = global_config.SHAREPOINT_KEY
certificate = global_config.SHAREPOINT_CERT
site_url = 'https://sp-cloud.kp.org/sites/HPPDMProj.2-CR2654ProfessionalOnlineDirectories'


def process_key_string(key_string):
        if not key_string:
            return None
        return key_string.replace('\\n', '\n').strip()

private_key = process_key_string(private_key)
certificate = process_key_string(certificate)



# Initialize job store using Azure Blob Storage
job_store = AzureBlobJobStore(global_config.AZURE_BLOB_STRING)



# Dictionary to store active WebSocket connections by job_id
connected_clients: Dict[str, List[WebSocket]] = {}


# Startup event to initialize LLM early
@gendata_router.on_event("startup")
async def startup_event():
    """Initialize LLM when the router starts"""
    logger.info("=== Starting datagen_v3 router - initializing LLM ===")
    await init_llm()
    logger.info("=== Datagen_v3 router startup complete ===")


# Shutdown event for cleanup
@gendata_router.on_event("shutdown")
async def shutdown_event():
    """Cleanup on shutdown"""
    logger.info("=== Shutting down datagen_v3 router ===")
    global llm
    llm = None

# Setup memory tracking logger — attach a console handler directly so memory
# logs are always visible in stdout, regardless of the root logger's file-only config.
memory_logger = logging.getLogger('memory_tracker')
memory_logger.setLevel(logging.INFO)
if not memory_logger.handlers:
    _mem_handler = logging.StreamHandler()
    _mem_handler.setLevel(logging.INFO)
    _mem_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    memory_logger.addHandler(_mem_handler)
memory_logger.propagate = False  # don't double-log to root (file) handler

### 


async def parse_transformation_config(
    job_id: str,
    jira_defect_text: str,
    provider_npi_column: str,
    region: str,
    source_type: str,
    record_scope: str,
    notify_job_update_func
) -> dict:
    """
    Parse transformation details and create configuration object
    """
    await notify_job_update_func(job_id, JobStatus.PROCESSING, "Parsing transformation details")
    await asyncio.sleep(0)
    
    # Initialize LLM if not already done
    global llm
    if llm is None:
        await init_llm()
    
    # Parse transformation using LLM
    test_generation_transformation = PARSE_COLUMN_TRANSFORMATION | llm
    transformation_result = await test_generation_transformation.ainvoke({
        "jira": jira_defect_text,
        "provider_npi_column": provider_npi_column
    })
    
    # Extract transformation details
    transformation_details = extract_transformation_details(transformation_result)
    source_column = transformation_details.get("source_column")
    target_column = transformation_details.get("target_column")
    new_column_name = transformation_details.get("new_column_name")
    provider_npis = transformation_details.get("provider_npis")
    conditions = transformation_details.get("conditions")
    
    if not source_column or not (target_column or new_column_name):
        raise ValueError("Could not extract valid source and target columns for transformation")
    
    # Determine transformation type
    is_limited_transformation = provider_npis is not None and len(provider_npis) > 0
    is_sql_source = source_type.upper() == 'SQL'
    is_all_records = record_scope.upper() == 'ALL'
    
    column_config = {
        'source_column': source_column,
        'target_column': target_column,
        'new_column_name': new_column_name,
        'provider_npis': provider_npis,
        'conditions': conditions,
        'is_limited_transformation': is_limited_transformation,
        'is_sql_source': is_sql_source,
        'is_all_records': is_all_records,
        'region': region.upper().replace('KP', ''),
        'source_type': source_type,
        'record_scope': record_scope
    }
    
    # Log the configuration
    if is_limited_transformation:
        await notify_job_update_func(
            job_id,
            JobStatus.PROCESSING,
            f"Limited transformation: {len(provider_npis)} providers from {source_column} to {target_column or new_column_name}"
        )
    else:
        await notify_job_update_func(
            job_id,
            JobStatus.PROCESSING,
            f"Full transformation from {source_column} to {target_column or new_column_name}"
        )
    await asyncio.sleep(0)
    
    return column_config

async def execute_transformation(
    job_id: str,
    issue_key: str,
    file: str,
    transformation_config: dict,
    region_configs: dict,
    notify_job_update_func
) -> tuple:
    """
    Execute transformation based on configuration
    Returns: (file_metadata, total_rows_processed)
    """
    if transformation_config['is_limited_transformation']:
        return await execute_limited_transformation(
            job_id=job_id,
            issue_key=issue_key,
            file=file,
            transformation_config=transformation_config,
            region_configs=region_configs,
            notify_job_update_func=notify_job_update_func
        )
    else:
        return await execute_full_transformation(
            job_id=job_id,
            issue_key=issue_key,
            file=file,
            transformation_config=transformation_config,
            region_configs=region_configs,
            notify_job_update_func=notify_job_update_func
        )

async def execute_limited_transformation(
    job_id: str,
    issue_key: str,
    file: str,
    transformation_config: dict,
    region_configs: dict,
    notify_job_update_func
) -> tuple:
    """
    Execute transformation for limited set of provider NPIs
    """
    await notify_job_update_func(
        job_id,
        JobStatus.PROCESSING,
        f"Processing limited transformation for {len(transformation_config['provider_npis'])} providers"
    )
    await asyncio.sleep(0)
    
    if transformation_config['is_sql_source']:
        return await execute_limited_sql_transformation(
            job_id=job_id,
            issue_key=issue_key,
            transformation_config=transformation_config,
            region_configs=region_configs,
            notify_job_update_func=notify_job_update_func
        )
    else:
        return await execute_limited_file_transformation(
            job_id=job_id,
            issue_key=issue_key,
            file=file,
            transformation_config=transformation_config,
            region_configs=region_configs,
            notify_job_update_func=notify_job_update_func
        )

async def execute_full_transformation(
    job_id: str,
    issue_key: str,
    file: str,
    transformation_config: dict,
    region_configs: dict,
    db_name: str,
    notify_job_update_func
) -> tuple:
    """
    Execute transformation for all records
    """
    await notify_job_update_func(
        job_id,
        JobStatus.PROCESSING,
        "Processing full transformation for all records"
    )
    await asyncio.sleep(0)
    
    if transformation_config['is_sql_source']:
        return await execute_full_sql_transformation(
            job_id=job_id,
            issue_key=issue_key,
            transformation_config=transformation_config,
            region_configs=region_configs,
            notify_job_update_func=notify_job_update_func
        )
    else:
        return await execute_full_file_transformation(
            job_id=job_id,
            issue_key=issue_key,
            file=file,
            transformation_config=transformation_config,
            region_configs=region_configs,
            notify_job_update_func=notify_job_update_func
        )

async def execute_limited_sql_transformation(
    job_id: str,
    issue_key: str,
    transformation_config: dict,
    region_configs: dict,
    db_name: str,
    notify_job_update_func
) -> tuple:
    """
    Execute limited transformation using SQL source
    """
    region = transformation_config['region']
    provider_npis = transformation_config['provider_npis']
    source_column = transformation_config['source_column']
    target_column = transformation_config['target_column']
    new_column_name = transformation_config['new_column_name']
    
    # Create blob file
    unique_id = str(uuid.uuid4())
    blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_Defect_testdata_{issue_key}_{unique_id[:8]}.txt"
    separator = region_configs['known_separators'].get(region, '|')
    
    # Initialize Azure Blob
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client("hptsapis")
    
    try:
        container_client.get_container_properties()
    except ResourceNotFoundError:
        container_client.create_container()
    
    total_rows_processed = 0
    is_first_batch = True
    
    # Step 1: Process specific providers with transformation
    clean_npis = [str(npi).strip() for npi in provider_npis]
    provider_npis_str = '(' + ','.join([f"'{npi}'" for npi in clean_npis]) + ')'
    
    pvd_npi_sql = region_configs['sql_pvdnpi_column_region'].get(region, 'PVD_NPI')
    table_name = region_configs['table_region'].get(region)
    db_database = db_database
    
    
    # Transform specific providers
    specific_providers_query = f"""
        SELECT * FROM {db_database}.epdm.{table_name} 
        WHERE CAST({pvd_npi_sql} AS VARCHAR) IN {provider_npis_str}
        ORDER BY {pvd_npi_sql}
    """
    
    await notify_job_update_func(
        job_id, JobStatus.PROCESSING,
        f"Processing {len(clean_npis)} specific providers for transformation"
    )
    
    # Process in batches
    batch_size = 5000
    offset = 0
    
    while True:
        batch_sql = f"""
            {specific_providers_query}
            OFFSET {offset} ROWS FETCH NEXT {batch_size} ROWS ONLY
        """
        
        batch_data = await region_data_sql_db(
            region=region,
            sql_table_name=table_name,
            provider_npi_column=region_configs['provider_npi_column'],
            sql_query=batch_sql,
            db_name=db_name,
            db_credentials=db_credentials,
            return_format="polars"
        )
        
        if _is_failed_or_empty_batch(batch_data):
            break

        # Apply transformation
        batch_data = apply_transformation_to_batch(
            batch_data, source_column, target_column, new_column_name
        )
        
        # Write to blob
        batch_rows = len(batch_data)
        total_rows_processed += batch_rows
        
        # Drop first column in-place to save memory
        batch_data = _drop_first_column_if_present(batch_data)
        
        result = append_batch_to_azure_blob(
            batch_data=batch_data,
            connection_string=global_config.AZURE_BLOB_STRING,
            container_name="hptsapis",
            blob_name=blob_name,
            create_if_not_exists=is_first_batch,
            separator=separator,
            include_header=is_first_batch,
            log_progress=True
        )
        
        if not result:
            raise ValueError(f"Failed to write transformed batch at offset {offset}")
        
        is_first_batch = False
        offset += batch_size
        
        if batch_rows < batch_size:
            del batch_data
            break
        
        del batch_data
        gc.collect()
    
    # Step 2: Process remaining providers without transformation
    other_providers_query = f"""
        SELECT * FROM {db_database}.epdm.{table_name} 
        WHERE CAST({pvd_npi_sql} AS VARCHAR) NOT IN {provider_npis_str}
        ORDER BY {pvd_npi_sql}
    """
    
    await notify_job_update_func(
        job_id, JobStatus.PROCESSING,
        "Appending remaining providers without transformation"
    )
    
    offset = 0
    while True:
        batch_sql = f"""
            {other_providers_query}
            OFFSET {offset} ROWS FETCH NEXT {batch_size} ROWS ONLY
        """
        
        batch_data = await region_data_sql_db(
            region=region,
            sql_table_name=table_name,
            provider_npi_column=region_configs['provider_npi_column'],
            sql_query=batch_sql,
            db_name=db_name,
            db_credentials=db_credentials,
            return_format="polars"
        )
        
        if _is_failed_or_empty_batch(batch_data):
            break
        
        # No transformation for these records
        batch_rows = len(batch_data)
        total_rows_processed += batch_rows
        
        # Drop first column in-place to save memory
        batch_data = _drop_first_column_if_present(batch_data)
        
        result = append_batch_to_azure_blob(
            batch_data=batch_data,
            connection_string=global_config.AZURE_BLOB_STRING,
            container_name="hptsapis",
            blob_name=blob_name,
            create_if_not_exists=False,
            separator=separator,
            include_header=False,
            log_progress=True
        )
        
        if not result:
            raise ValueError(f"Failed to write untransformed batch at offset {offset}")
        
        offset += batch_size
        
        if batch_rows < batch_size:
            del batch_data
            break
        
        del batch_data
        gc.collect()
    
    # Create file metadata
    file_metadata = {
        "file_id": unique_id,
        "file_name": blob_name,
        "blob_url": f"https://hptsapis.blob.core.windows.net/hptsapis/{blob_name}",
        "container": "hptsapis",
        "created_at": datetime.now().isoformat(),
        "separator": separator,
        "encoding": region_configs['known_encodings'].get(region, 'utf-8'),
        "success": True,
        "region": region,
        "row_count": total_rows_processed,
        "issue_key": issue_key,
        "issue_type": "Transformation",
        "job_id": job_id
    }
    
    return file_metadata, total_rows_processed

async def execute_limited_file_transformation(
    job_id: str,
    issue_key: str,
    file: str,
    transformation_config: dict,
    region_configs: dict,
    notify_job_update_func
) -> tuple:
    """
    Execute limited transformation using file source
    """
    region = transformation_config['region']
    provider_npis = transformation_config['provider_npis']
    source_column = transformation_config['source_column']
    target_column = transformation_config['target_column']
    new_column_name = transformation_config['new_column_name']
    
    # Create blob file
    unique_id = str(uuid.uuid4())
    blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_Defect_testdata_{issue_key}_{unique_id[:8]}.txt"
    separator = region_configs['known_separators'].get(region, '|')
    encoding = region_configs['known_encodings'].get(region, 'utf-8')
    
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client("hptsapis")
    
    try:
        container_client.get_container_properties()
    except ResourceNotFoundError:
        container_client.create_container()
    
    total_rows_processed = 0
    is_first_batch = True
    
    # Clean provider NPIs
    clean_npis = [str(npi).strip() for npi in provider_npis]
    
    # Process file in batches
    blob_client = blob_service_client.get_blob_client(container="hptsapis", blob=file)
    content = HybridBlobReader(blob_client, encoding=encoding)
    
    batch_size = 5000
    for chunk in _iter_polars_csv_chunks(content, separator=separator, batch_size=batch_size):
        
        if source_column not in chunk.columns:
            raise ValueError(f"Source column '{source_column}' not found in uploaded file")
        
        if region_configs['provider_npi_column'] not in chunk.columns:
            raise ValueError(f"Provider NPI column '{region_configs['provider_npi_column']}' not found in uploaded file")
        
        # Clean provider NPI column for comparison
        chunk = chunk.with_columns(
            pl.col(region_configs['provider_npi_column']).cast(pl.Utf8).str.strip_chars().alias(region_configs['provider_npi_column'])
        )
        
        # Apply transformation only to specific NPIs
        mask = chunk.get_column(region_configs['provider_npi_column']).is_in(clean_npis)
        
        # Transform matching rows
        if mask.any():
            chunk = apply_transformation_to_batch(
                chunk, source_column, target_column, new_column_name, mask
            )
        
        # Write this batch to blob
        batch_rows = len(chunk)
        total_rows_processed += batch_rows
        
        result = append_batch_to_azure_blob(
            batch_data=chunk,
            connection_string=global_config.AZURE_BLOB_STRING,
            container_name="hptsapis",
            blob_name=blob_name,
            create_if_not_exists=is_first_batch,
            separator=separator,
            include_header=is_first_batch,
            log_progress=True
        )
        
        if not result:
            raise ValueError(f"Failed to write batch to blob")
        
        is_first_batch = False
        
        del chunk
        gc.collect()
    
    # Create file metadata
    file_metadata = {
        "file_id": unique_id,
        "file_name": blob_name,
        "blob_url": f"https://hptsapis.blob.core.windows.net/hptsapis/{blob_name}",
        "container": "hptsapis",
        "created_at": datetime.now().isoformat(),
        "separator": separator,
        "encoding": encoding,
        "success": True,
        "region": region,
        "row_count": total_rows_processed,
        "issue_key": issue_key,
        "issue_type": "Transformation",
        "job_id": job_id
    }
    
    return file_metadata, total_rows_processed

async def execute_full_sql_transformation(
    job_id: str,
    issue_key: str,
    transformation_config: dict,
    region_configs: dict,
    db_name: str,
    notify_job_update_func
) -> tuple:
    """
    Execute full transformation using SQL source
    """
    region = transformation_config['region']
    source_column = transformation_config['source_column']
    target_column = transformation_config['target_column']
    new_column_name = transformation_config['new_column_name']
    
    # Create blob file
    unique_id = str(uuid.uuid4())
    blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_Defect_testdata_{issue_key}_{unique_id[:8]}.txt"
    separator = region_configs['known_separators'].get(region, '|')
    
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client("hptsapis")
    
    try:
        container_client.get_container_properties()
    except ResourceNotFoundError:
        container_client.create_container()
    
    table_name = region_configs['table_region'].get(region)
    if not table_name:
        raise ValueError(f"No SQL table mapping found for region: {region}")
    
    total_rows_processed = 0
    is_first_batch = True
    batch_size = 10000
    offset = 0
    
    await notify_job_update_func(
        job_id,
        JobStatus.PROCESSING,
        f"Fetching data from SQL table {table_name} for region {region}"
    )
    
    db_database = db_database
    
    while True:
        track_memory_usage(f"Before processing batch at offset {offset}")
        
        await notify_job_update_func(
            job_id, 
            JobStatus.PROCESSING, 
            f"Processed {total_rows_processed} rows so far"
        )
        await asyncio.sleep(0)
        
        # SQL query for this batch
        stage_index = f"STAGE_{region}_ALL_IK"
        batch_sql = f"""
            SELECT * FROM {db_database}.epdm.{table_name} 
            ORDER BY {stage_index}
            OFFSET {offset} ROWS FETCH NEXT {batch_size} ROWS ONLY
        """
        
        # Get batch data
        batch_data = await region_data_sql_db(
            region=region,
            sql_table_name=table_name,
            provider_npi_column=region_configs['provider_npi_column'],
            sql_query=batch_sql,
            db_name=db_name,
            db_credentials=db_credentials,
            return_format="polars"
        )
        
        if _is_failed_or_empty_batch(batch_data):
            break

        # Apply transformation to this batch
        batch_data = apply_transformation_to_batch(
            batch_data, source_column, target_column, new_column_name
        )
        
        # Write this batch to blob
        batch_rows = len(batch_data)
        total_rows_processed += batch_rows
        
        # Drop first column in-place to save memory
        batch_data = _drop_first_column_if_present(batch_data)
        
        result = append_batch_to_azure_blob(
            batch_data=batch_data,
            connection_string=global_config.AZURE_BLOB_STRING,
            container_name="hptsapis",
            blob_name=blob_name,
            create_if_not_exists=is_first_batch,
            separator=separator,
            include_header=is_first_batch,
            log_progress=True
        )
        
        if not result:
            raise ValueError(f"Failed to write batch at offset {offset} to blob")
            
        is_first_batch = False
        offset += batch_size
        
        if batch_rows < batch_size:
            del batch_data
            break
        
        # Aggressive memory cleanup
        del batch_data
        
        # Clear internal caches and memory
        try:
            pass
        except Exception:
            pass
        
        # Multiple garbage collection passes
        for _ in range(3):
            gc.collect()
        
        track_memory_usage(f"After aggressive cleanup at offset {offset}", force_gc=True)
    
    # Create file metadata
    file_metadata = {
        "file_id": unique_id,
        "file_name": blob_name,
        "blob_url": f"https://hptsapis.blob.core.windows.net/hptsapis/{blob_name}",
        "container": "hptsapis",
        "created_at": datetime.now().isoformat(),
        "separator": separator,
        "encoding": region_configs['known_encodings'].get(region, 'utf-8'),
        "success": True,
        "region": region,
        "row_count": total_rows_processed,
        "issue_key": issue_key,
        "issue_type": "Transformation",
        "job_id": job_id
    }
    
    return file_metadata, total_rows_processed

async def execute_full_file_transformation(
    job_id: str,
    issue_key: str,
    file: str,
    transformation_config: dict,
    region_configs: dict,
    notify_job_update_func
) -> tuple:
    """
    Execute full transformation using file source
    """
    region = transformation_config['region']
    source_column = transformation_config['source_column']
    target_column = transformation_config['target_column']
    new_column_name = transformation_config['new_column_name']
    
    # Create blob file
    unique_id = str(uuid.uuid4())
    blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_Defect_testdata_{issue_key}_{unique_id[:8]}.txt"
    separator = region_configs['known_separators'].get(region, '|')
    encoding = region_configs['known_encodings'].get(region, 'utf-8')
    
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client("hptsapis")
    
    try:
        container_client.get_container_properties()
    except ResourceNotFoundError:
        container_client.create_container()
    
    total_rows_processed = 0
    is_first_batch = True
    batch_size = 10000
    offset = 0
    
    await notify_job_update_func(
        job_id, JobStatus.PROCESSING,
        f"Reading and transforming data from file"
    )
    await asyncio.sleep(0)
    
    blob_client = blob_service_client.get_blob_client(container="hptsapis", blob=file)
    content = HybridBlobReader(blob_client, encoding=encoding)
    
    for chunk in _iter_polars_csv_chunks(content, separator=separator, batch_size=batch_size):
        
        # Apply transformation
        chunk = apply_transformation_to_batch(
            chunk, source_column, target_column, new_column_name
        )
        
        batch_rows = len(chunk)
        total_rows_processed += batch_rows
        
        result = append_batch_to_azure_blob(
            batch_data=chunk,
            connection_string=global_config.AZURE_BLOB_STRING,
            container_name="hptsapis",
            blob_name=blob_name,
            create_if_not_exists=is_first_batch,
            separator=separator,
            include_header=is_first_batch,
            log_progress=True
        )
        
        if not result:
            raise ValueError(f"Failed to write batch at offset {offset} to blob")
        
        is_first_batch = False
        offset += batch_size
        
        if batch_rows < batch_size:
            del chunk
            break
        
        # Aggressive memory cleanup
        del chunk
        
        # Clear internal caches and memory
        try:
            pass
        except Exception:
            pass
        
        # Multiple garbage collection passes
        for _ in range(3):
            gc.collect()
        
        track_memory_usage(f"After aggressive cleanup at offset {offset}", force_gc=True)
    
    # Create file metadata
    file_metadata = {
        "file_id": unique_id,
        "file_name": blob_name,
        "blob_url": f"https://hptsapis.blob.core.windows.net/hptsapis/{blob_name}",
        "container": "hptsapis",
        "created_at": datetime.now().isoformat(),
        "separator": separator,
        "encoding": encoding,
        "success": True,
        "region": region,
        "row_count": total_rows_processed,
        "issue_key": issue_key,
        "issue_type": "Transformation",
        "job_id": job_id
    }
    
    return file_metadata, total_rows_processed


# ============================================================================
# Combine / collapse-rows transformation
#
# Triggered when the LLM parses transformation_type == "combine" from the
# Jira defect text. Group rows by (all-non-concat cols) by default and join
# the values of the concat columns with a separator (default "~").
#
# Implementation strategy (memory-bounded, AKS-safe):
#   1. Stream the source (blob or SQL) into a local temp CSV.
#   2. Run combine_utils.run_combine_on_local_csv (Polars scan_csv +
#      streaming sink_csv) over the temp file.
#   3. Upload the combined output blob, then delete both temp files.
# ============================================================================

import tempfile  # local import to keep the original import block intact

# Allow ops to point HPPDM_TEMP_DIR at a sized ephemeral volume in AKS
COMBINE_TEMP_DIR = os.environ.get("HPPDM_TEMP_DIR") or tempfile.gettempdir()


def _combine_temp_path(prefix: str, suffix: str = ".csv") -> str:
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=COMBINE_TEMP_DIR)
    os.close(fd)
    return path


def _safe_unlink(path: Optional[str]) -> None:
    if not path:
        return
    try:
        os.unlink(path)
    except OSError as cleanup_err:
        logger.warning(f"combine: failed to remove temp file {path}: {cleanup_err}")


def _build_combine_blob_name(region: str, issue_key: str) -> tuple:
    unique_id = str(uuid.uuid4())
    blob_name = (
        f"HPPDM_TESTDATA/TESTDATA/{region}_Defect_testdata_{issue_key}_"
        f"{unique_id[:8]}_combined.txt"
    )
    return blob_name, unique_id


def _resolve_combine_config(transformation_details: dict, transformations: list) -> dict:
    """Pull combine_config out of the LLM response, falling back to ``transformations``.

    Allows the LLM to emit either an explicit ``combine_config`` block or the
    legacy ``transformations`` list (in which case every entry's
    ``source_column`` becomes a ``concat_cols`` entry).
    """
    cfg = transformation_details.get("combine_config") or {}
    concat_cols = cfg.get("concat_cols") or []
    if not concat_cols and transformations:
        concat_cols = [
            t.get("source_column")
            for t in transformations
            if t.get("source_column")
        ]
    grouping_cols = cfg.get("grouping_cols")  # may be None -> "all others"
    separator = cfg.get("separator") or "~"
    drop_empty = cfg.get("drop_empty", True)
    return {
        "concat_cols": [c for c in concat_cols if c],
        "grouping_cols": grouping_cols,
        "concat_separator": separator,
        "drop_empty": bool(drop_empty),
    }


def _upload_local_file_to_blob(local_path: str, blob_name: str) -> None:
    """Upload a local file to the ``hptsapis`` container as a block blob."""
    blob_service_client = BlobServiceClient.from_connection_string(
        global_config.AZURE_BLOB_STRING
    )
    container_client = blob_service_client.get_container_client("hptsapis")
    try:
        container_client.get_container_properties()
    except ResourceNotFoundError:
        container_client.create_container()

    blob_client = container_client.get_blob_client(blob_name)
    # Stream-upload: open the file once, let azure-storage-blob chunk it.
    with open(local_path, "rb") as fh:
        blob_client.upload_blob(
            fh,
            overwrite=True,
            content_settings=ContentSettings(content_type="text/plain"),
        )


def _stream_blob_to_local(blob_name: str, local_path: str) -> None:
    """Stream-download a blob to a local file in fixed-size chunks."""
    blob_service_client = BlobServiceClient.from_connection_string(
        global_config.AZURE_BLOB_STRING
    )
    blob_client = blob_service_client.get_blob_client(
        container="hptsapis", blob=blob_name
    )
    downloader = blob_client.download_blob(max_concurrency=2)
    with open(local_path, "wb") as fh:
        downloader.readinto(fh)


async def execute_combine_file_transformation(
    job_id: str,
    issue_key: str,
    file: str,
    transformation_config: dict,
    region_configs: dict,
    notify_job_update_func,
) -> tuple:
    """Combine rows from a blob-resident source file."""
    region = transformation_config["region"]
    combine_cfg = transformation_config["combine_config"]
    separator = region_configs["known_separators"].get(region, "|")
    encoding = region_configs["known_encodings"].get(region, "utf-8")
    provider_npi_column = region_configs.get("provider_npi_column")

    output_blob_name, unique_id = _build_combine_blob_name(region, issue_key)

    tmp_in = _combine_temp_path(prefix=f"combine_in_{job_id}_", suffix=".csv")
    tmp_out = _combine_temp_path(prefix=f"combine_out_{job_id}_", suffix=".csv")

    try:
        await notify_job_update_func(
            job_id, JobStatus.PROCESSING,
            f"Combine: downloading source blob {file} to local temp"
        )
        await asyncio.sleep(0)
        track_memory_usage("combine: before blob download")
        _stream_blob_to_local(file, tmp_in)
        track_memory_usage("combine: after blob download")

        await notify_job_update_func(
            job_id, JobStatus.PROCESSING,
            f"Combine: collapsing rows by joining {combine_cfg['concat_cols']} "
            f"with '{combine_cfg['concat_separator']}'"
        )
        await asyncio.sleep(0)

        preserve_int_cols = (
            [provider_npi_column] if provider_npi_column else None
        )
        row_count = run_combine_on_local_csv(
            tmp_in,
            tmp_out,
            concat_cols=combine_cfg["concat_cols"],
            grouping_cols=combine_cfg["grouping_cols"],
            separator=separator,
            output_separator=separator,
            encoding=encoding,
            concat_separator=combine_cfg["concat_separator"],
            drop_empty=combine_cfg["drop_empty"],
            preserve_int_cols=preserve_int_cols,
        )
        track_memory_usage("combine: after sink_csv", force_gc=True)

        await notify_job_update_func(
            job_id, JobStatus.PROCESSING,
            f"Combine: uploading {row_count} combined rows to {output_blob_name}"
        )
        await asyncio.sleep(0)
        _upload_local_file_to_blob(tmp_out, output_blob_name)
        track_memory_usage("combine: after blob upload", force_gc=True)

        for _ in range(3):
            gc.collect()

        file_metadata = {
            "file_id": unique_id,
            "file_name": output_blob_name,
            "blob_url": f"https://hptsapis.blob.core.windows.net/hptsapis/{output_blob_name}",
            "container": "hptsapis",
            "created_at": datetime.now().isoformat(),
            "separator": separator,
            "encoding": encoding,
            "success": True,
            "region": region,
            "row_count": row_count,
            "issue_key": issue_key,
            "issue_type": "Transformation",
            "job_id": job_id,
        }
        return file_metadata, row_count
    finally:
        _safe_unlink(tmp_in)
        _safe_unlink(tmp_out)
        gc.collect()


async def execute_combine_sql_transformation(
    job_id: str,
    issue_key: str,
    transformation_config: dict,
    region_configs: dict,
    db_name: str,
    db_database: str,
    notify_job_update_func,
) -> tuple:
    """Combine rows fetched from a SQL table.

    Strategy: stream the entire ``SELECT *`` result to a local pipe-delimited
    CSV via ``query_sql_server_streaming``, then run the same Polars combine
    helper used for the file path.
    """
    region = transformation_config["region"]
    combine_cfg = transformation_config["combine_config"]
    table_name = region_configs["table_region"].get(region)
    if not table_name:
        raise ValueError(f"combine: no SQL table mapping for region {region}")

    output_separator = region_configs["known_separators"].get(region, "|")
    provider_npi_column = region_configs.get("provider_npi_column")
    output_blob_name, unique_id = _build_combine_blob_name(region, issue_key)

    creds = db_credentials.get(db_name)
    if not creds:
        raise ValueError(f"combine: no DB credentials configured for db_name={db_name}")

    tmp_in = _combine_temp_path(prefix=f"combine_sql_in_{job_id}_", suffix=".csv")
    tmp_out = _combine_temp_path(prefix=f"combine_sql_out_{job_id}_", suffix=".csv")

    try:
        await notify_job_update_func(
            job_id, JobStatus.PROCESSING,
            f"Combine: streaming SQL table {table_name} to local temp"
        )
        await asyncio.sleep(0)
        track_memory_usage("combine: before SQL stream")

        query = f"SELECT * FROM {db_database}.epdm.{table_name}"
        await query_sql_server_streaming(
            server=creds["db_server"],
            database=creds["db_database"],
            username=creds["db_username"],
            password=creds["db_password"],
            query=query,
            output_path=tmp_in,
        )
        track_memory_usage("combine: after SQL stream", force_gc=True)

        await notify_job_update_func(
            job_id, JobStatus.PROCESSING,
            f"Combine: collapsing rows by joining {combine_cfg['concat_cols']} "
            f"with '{combine_cfg['concat_separator']}'"
        )
        await asyncio.sleep(0)

        preserve_int_cols = (
            [provider_npi_column] if provider_npi_column else None
        )
        # query_sql_server_streaming always writes pipe-delimited UTF-8.
        row_count = run_combine_on_local_csv(
            tmp_in,
            tmp_out,
            concat_cols=combine_cfg["concat_cols"],
            grouping_cols=combine_cfg["grouping_cols"],
            separator="|",
            output_separator=output_separator,
            encoding="utf-8",
            concat_separator=combine_cfg["concat_separator"],
            drop_empty=combine_cfg["drop_empty"],
            preserve_int_cols=preserve_int_cols,
        )
        track_memory_usage("combine: after sink_csv (sql)", force_gc=True)

        await notify_job_update_func(
            job_id, JobStatus.PROCESSING,
            f"Combine: uploading {row_count} combined rows to {output_blob_name}"
        )
        await asyncio.sleep(0)
        _upload_local_file_to_blob(tmp_out, output_blob_name)
        track_memory_usage("combine: after blob upload (sql)", force_gc=True)

        for _ in range(3):
            gc.collect()

        file_metadata = {
            "file_id": unique_id,
            "file_name": output_blob_name,
            "blob_url": f"https://hptsapis.blob.core.windows.net/hptsapis/{output_blob_name}",
            "container": "hptsapis",
            "created_at": datetime.now().isoformat(),
            "separator": output_separator,
            "encoding": region_configs["known_encodings"].get(region, "utf-8"),
            "success": True,
            "region": region,
            "row_count": row_count,
            "issue_key": issue_key,
            "issue_type": "Transformation",
            "job_id": job_id,
        }
        return file_metadata, row_count
    finally:
        _safe_unlink(tmp_in)
        _safe_unlink(tmp_out)
        gc.collect()


async def execute_combine_transformation(
    job_id: str,
    issue_key: str,
    file: Optional[str],
    source_type: str,
    transformation_config: dict,
    region_configs: dict,
    db_name: str,
    db_database: str,
    notify_job_update_func,
) -> tuple:
    """Dispatch to the file vs SQL combine implementation."""
    combine_cfg = transformation_config.get("combine_config") or {}
    if not combine_cfg.get("concat_cols"):
        raise ValueError(
            "combine: combine_config.concat_cols is required - the LLM did "
            "not extract any columns to concatenate"
        )

    if source_type.upper() == "SQL":
        return await execute_combine_sql_transformation(
            job_id=job_id,
            issue_key=issue_key,
            transformation_config=transformation_config,
            region_configs=region_configs,
            db_name=db_name,
            db_database=db_database,
            notify_job_update_func=notify_job_update_func,
        )

    if not file:
        raise ValueError(
            "combine: source_type is FILE/LINK but no source blob path was provided"
        )
    return await execute_combine_file_transformation(
        job_id=job_id,
        issue_key=issue_key,
        file=file,
        transformation_config=transformation_config,
        region_configs=region_configs,
        notify_job_update_func=notify_job_update_func,
    )


async def process_limited_transformation(
    job_id: str,
    issue_key: str,
    region: str,
    source_type: str,
    file: str,
    transformations: list,  # Changed from individual column parameters
    provider_npis: list,
    provider_npi_column: str,
    table_region: dict,
    sql_pvdnpi_column_region: dict,
    known_separators: dict,
    db_database: str,
    db_name: str,
    notify_job_update_func,
    conditions: str = None
):
    """
    Process transformation for limited set of provider NPIs - only outputs transformed records
    Supports conditional filtering and multiple field transformations
    
    Args:
        transformations: List of transformation dictionaries in format:
                        [{"source_column": "...", "target_column": "...", "new_column_name": "..."}]
    """
    try:
        # Clean and prepare provider NPIs
        clean_npis = [str(npi).strip() for npi in provider_npis]
        
        # Create blob file with unique identifier
        unique_id = str(uuid.uuid4())
        blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_Defect_testdata_{issue_key}_{unique_id[:8]}.txt"
        separator = known_separators.get(region, '|')
        
        # Get region-specific encoding
        known_encodings = {
            'WA': 'utf8', 'CO': 'latin1', 'GA': 'latin-1',
            'HI': 'Windows-1252', 'MAS': 'ascii', 'NCAL': 'utf-8', 
            'NW': 'Windows-1252', 'SCAL': 'utf-8'
        }
        encoding = known_encodings.get(region, 'utf-8')
        
        # Initialize Azure Blob Storage
        blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        container_client = blob_service_client.get_container_client("hptsapis")
        
        try:
            container_client.get_container_properties()
        except ResourceNotFoundError:
            container_client.create_container()
        
        total_rows_processed = 0
        is_first_batch = True
        
        # Log transformation and condition information
        transformation_summary = []
        for t in transformations:
            if t.get('target_column'):
                transformation_summary.append(f"{t.get('source_column')} → {t.get('target_column')}")
            else:
                transformation_summary.append(f"{t.get('source_column')} → {t.get('new_column_name')}")
        
        await notify_job_update_func(
            job_id, JobStatus.PROCESSING,
            f"Processing {len(transformations)} transformations: {'; '.join(transformation_summary)}"
        )
        
        if conditions:
            await notify_job_update_func(
                job_id, JobStatus.PROCESSING,
                f"Applying conditions: {conditions}"
            )
            await asyncio.sleep(0)
        
        if source_type.upper() == 'SQL':
            # Get and transform specific provider records from SQL with conditions
            pvd_npi_sql = sql_pvdnpi_column_region.get(region, 'PVD_NPI')
            table_name = table_region.get(region)
            
            # SQL query for specific providers
            provider_npis_str = '(' + ','.join([f"'{npi}'" for npi in clean_npis]) + ')'
            specific_providers_query = f"""
                SELECT * FROM {db_database}.epdm.{table_name} 
                WHERE CAST({pvd_npi_sql} AS VARCHAR) IN {provider_npis_str}
                ORDER BY {pvd_npi_sql}
            """
            
            await notify_job_update_func(
                job_id, JobStatus.PROCESSING,
                f"Processing {len(clean_npis)} providers with multiple transformations from SQL"
            )
            
            # Process specific providers in batches
            batch_size = 5000
            offset = 0
            
            while True:
                track_memory_usage(f"Before processing SQL batch at offset {offset}")
                
                batch_sql = f"""
                    {specific_providers_query}
                    OFFSET {offset} ROWS FETCH NEXT {batch_size} ROWS ONLY
                """
                
                batch_data = await region_data_sql_db(
                    region=region,
                    sql_table_name=table_name,
                    provider_npi_column=provider_npi_column,
                    sql_query=batch_sql,
                    db_name=db_name,
                    db_credentials=db_credentials,
                    return_format="polars"
                )
                
                if _is_failed_or_empty_batch(batch_data):
                    break

                # Apply conditions if specified
                if conditions:
                    try:
                        # Filter data based on conditions
                        filtered_data = apply_conditions_to_data(
                            batch_data, 
                            conditions, 
                            llm=llm
                        )
                        
                        print(f"Filtered data {len(filtered_data)} rows vs original {len(batch_data)} rows")
                        if _is_dataframe_object(filtered_data):
                            print('Using filtered data')
                            batch_data = filtered_data
                        else:
                            await notify_job_update_func(
                                job_id, JobStatus.PROCESSING,
                                f"Warning: Condition filtering returned invalid result, using original data"
                            )
                    except Exception as e:
                        await notify_job_update_func(
                            job_id, JobStatus.PROCESSING,
                            f"Warning: Condition filtering failed: {str(e)}, using original data"
                        )
                
                # Apply multiple transformations to filtered batch
                if not _is_failed_or_empty_batch(batch_data):
                    # Validate that all source columns exist
                    missing_columns = []
                    for transformation in transformations:
                        source_col = transformation.get("source_column")
                        if source_col and source_col not in batch_data.columns:
                            missing_columns.append(source_col)
                    
                    if missing_columns:
                        await notify_job_update_func(
                            job_id, JobStatus.PROCESSING,
                            f"Warning: Missing source columns: {', '.join(missing_columns)}"
                        )
                    
                    # Apply multiple transformations using the enhanced function
                    batch_data = apply_transformation_to_batch(
                        batch_data, 
                        source_column=None,  # Not used for multiple transformations
                        transformations=transformations
                    )
                    
                    # Write this batch to blob
                    batch_rows = len(batch_data)
                    total_rows_processed += batch_rows
                    
                    # Drop first column in-place to save memory
                    batch_data = _drop_first_column_if_present(batch_data)
                    
                    result = append_batch_to_azure_blob(
                        batch_data=batch_data,
                        connection_string=global_config.AZURE_BLOB_STRING,
                        container_name="hptsapis",
                        blob_name=blob_name,
                        create_if_not_exists=is_first_batch,
                        separator=separator,
                        include_header=is_first_batch,
                        log_progress=True
                    )
                    
                    if not result:
                        raise ValueError(f"Failed to write transformed batch at offset {offset}")
                    
                    is_first_batch = False
                
                offset += batch_size
                
                if len(batch_data) < batch_size:
                    del batch_data
                    break
                
                del batch_data
                gc.collect()
                track_memory_usage(f"After processing SQL batch at offset {offset}", force_gc=True)
                
        else:
            # Get and transform specific provider records from file
            await notify_job_update_func(
                job_id, JobStatus.PROCESSING,
                f"Processing {len(clean_npis)} providers with multiple transformations from file"
            )
            
            # Get data for specific providers
            provider_data = await region_data_from_file(
                file_path=file,
                provider_npi_column=provider_npi_column,
                provider_npis=clean_npis,
                region=region,
                separator=separator,
                encoding=encoding,
                notify_job_update_func=notify_job_update_func,
                job_id=job_id,
                return_format="polars"
            )
            
            if _is_failed_or_empty_batch(provider_data):
                await notify_job_update_func(
                    job_id, JobStatus.PROCESSING,
                    "No matching providers found in the file"
                )
            else:
                # Apply conditions if specified
                if conditions:
                    try:
                        filtered_data = apply_conditions_to_data(
                            provider_data, 
                            conditions, 
                            llm=llm
                        )
                        
                        print(f"Filtered data: {len(filtered_data)} rows vs original: {len(provider_data)} rows")

                        if _is_dataframe_object(filtered_data):
                            provider_data = filtered_data
                            
                            if _is_failed_or_empty_batch(provider_data):
                                await notify_job_update_func(
                                    job_id, JobStatus.PROCESSING,
                                    "After applying conditions, no rows match both provider and conditions"
                                )
                        else:
                            await notify_job_update_func(
                                job_id, JobStatus.PROCESSING,
                                "Warning: Condition filtering returned invalid result, using original data"
                            )
                    except Exception as e:
                        await notify_job_update_func(
                            job_id, JobStatus.PROCESSING,
                            f"Warning: Condition filtering failed: {str(e)}, using original data"
                        )

                # Apply multiple transformations to filtered data
                if not _is_failed_or_empty_batch(provider_data):
                    # Validate that all source columns exist
                    missing_columns = []
                    for transformation in transformations:
                        source_col = transformation.get("source_column")
                        if source_col and source_col not in provider_data.columns:
                            missing_columns.append(source_col)
                    
                    if missing_columns:
                        await notify_job_update_func(
                            job_id, JobStatus.PROCESSING,
                            f"Warning: Missing source columns in file: {', '.join(missing_columns)}"
                        )
                    
                    # Apply multiple transformations
                    provider_data = apply_transformation_to_batch(
                        provider_data, 
                        source_column=None,  # Not used for multiple transformations
                        transformations=transformations
                    )
                    
                    # Write transformed data
                    result = append_batch_to_azure_blob(
                        batch_data=provider_data,
                        connection_string=global_config.AZURE_BLOB_STRING,
                        container_name="hptsapis",
                        blob_name=blob_name,
                        create_if_not_exists=True,
                        separator=separator,
                        include_header=True,
                        log_progress=True
                    )
                    
                    total_rows_processed = len(provider_data)
                    
                    # Free memory
                    del provider_data
                    gc.collect()
                    track_memory_usage("After writing transformed provider data", force_gc=True)
        
        # Create file metadata for the completed file
        file_metadata = {
            "file_id": unique_id,
            "file_name": blob_name,
            "blob_url": f"https://hptsapis.blob.core.windows.net/hptsapis/{blob_name}",
            "container": "hptsapis",
            "created_at": datetime.now().isoformat(),
            "separator": separator,
            "encoding": encoding,
            "success": True,
            "region": region,
            "row_count": total_rows_processed,
            "issue_key": issue_key,
            "issue_type": "Transformation",
            "job_id": job_id
        }
        
        # Create summary message
        condition_summary = f" with condition '{conditions}'" if conditions else ""
        transformation_count = len(transformations)
        
        if transformation_count == 1:
            t = transformations[0]
            summary_msg = f"Limited transformation ({t.get('source_column')} → {t.get('target_column') or t.get('new_column_name')}) applied to {len(clean_npis)} providers{condition_summary}"
        else:
            summary_msg = f"Limited transformations ({transformation_count} fields) applied to {len(clean_npis)} providers{condition_summary}: {'; '.join(transformation_summary)}"
        
        await notify_job_update_func(
            job_id,
            JobStatus.PROCESSING,
            f"Multiple transformations complete - processed {total_rows_processed} rows for {len(clean_npis)} providers{condition_summary}"
        )
        
        # Clean up memory after successful limited transformation
        try:
            if 'provider_data' in locals():
                del provider_data
            if 'batch_data' in locals():
                del batch_data
            gc.collect()
            track_memory_usage("Memory cleanup after successful limited transformation", force_gc=True)
        except Exception as cleanup_error:
            print(f"Warning: Memory cleanup after limited transformation failed: {str(cleanup_error)}")
        
        return file_metadata, total_rows_processed
        
    except Exception as e:
        error_message = f"Limited transformation failed: {str(e)}"
        logger.error(error_message)
        logger.error(traceback.format_exc())
        
        await notify_job_update_func(
            job_id, JobStatus.FAILED,
            error_message
        )
        
        # Force garbage collection
        gc.collect()
        track_memory_usage("Error in process_limited_transformation", force_gc=True)
        
        raise


downloader = SharePointDownloader(
    tenant_id=tenant_id,
    client_id=client_id,
    thumbprint=thumbprint,
    private_key=private_key,
    certificate=certificate,
    site_url=site_url
)

class TestRequest(BaseModel):
    query: str
    provider: Optional[str] = 5
    limit: Optional[bool] = False 
    fields: Optional[List[str]] = None
    sample: Optional[int] = 1

class TestResponse(BaseModel):
    response: Optional[str] = None

## ADDED 
class JiraRequest(BaseModel):
    issue: str

class JiraResponse(BaseModel):
    response: Optional[str] = None
    file_path: Optional[str] = None

####
class JiraRequestComplex(BaseModel):
    issue: str
    source_type: str      # e.g. "file", "sql", "link"
    record_scope: str  # e.g. "all", "changed"

class JiraResponseComplex(BaseModel):
    response: Optional[str] = None
    file_path: Optional[str] = None

class FileUploadResponse(BaseModel):
    job_id: str
    message: str
    status: str


class JobStatus(str, Enum):
    PENDING = "Initiating"
    PROCESSING = "Processing"
    COMPLETED = "Completed"
    FAILED = "Failed"

class JobResponseModel(BaseModel):
    job_id: str
    status: JobStatus
    issue_key: str
    message: str
    file_path: Optional[str] = None
    job_status: Optional[str] = None  # Add this field for status check URL




# WebSocket endpoint for job status updates
@gendata_router.websocket("/ws/{job_id}")
async def websocket_job_status(websocket: WebSocket, job_id: str):
    """WebSocket endpoint for real-time job status updates"""
    await websocket.accept()
    
    # Add client to the connected clients for this job
    if job_id not in connected_clients:
        connected_clients[job_id] = []
    connected_clients[job_id].append(websocket)
    
    try:
        # Send initial status
        job = job_store.find_one({"job_id": job_id})
        if job:
            status_data = {
                "job_id": job_id,
                "status": job.get("status", JobStatus.PENDING),
                "message": job.get("message", "Connected to status updates"),
                "timestamp": datetime.now().isoformat()
            }
            await websocket.send_json(status_data)
        
        # Keep connection alive and handle client messages
        while True:
            try:
                data = await asyncio.wait_for(websocket.receive_text(), timeout=30)
                if data == "ping":
                    await websocket.send_text("pong")
            except asyncio.TimeoutError:
                # Send a keep-alive ping every 30 seconds
                await websocket.send_text("ping")
    
    except WebSocketDisconnect:
        # Remove client when disconnected
        if job_id in connected_clients and websocket in connected_clients[job_id]:
            connected_clients[job_id].remove(websocket)
            # Clean up empty lists
            if not connected_clients[job_id]:
                del connected_clients[job_id]

# Helper function to send updates to all connected clients for a job
async def notify_job_update(job_id: str, status: str, message: str, file_path: Optional[str] = None, change_summary: Optional[str] = None):
    """
    Update job status in both database and send WebSocket notifications to all connected clients
    """
    try:
        # Update job store first
        update_data = {
            "status": status,
            "message": message,
            "updated_at": datetime.now()
        }
        
        if file_path:
            update_data["file_path"] = file_path

        if change_summary:
            update_data["message"] = f"{message} {change_summary}"    
            
        job_store.update_one(
            {"job_id": job_id},
            update_data
        )
        
        # Then send WebSocket notifications
        if job_id in connected_clients and connected_clients[job_id]:
            update_data_ws = {
                "job_id": job_id,
                "status": status,
                "message": update_data["message"],
                "timestamp": datetime.now().isoformat()
            }
            
            if file_path:
                update_data_ws["file_path"] = file_path
                
            # Send to all connected clients for this job with error handling
            for client in connected_clients[job_id].copy():  # Use copy() to avoid modification during iteration
                try:
                    await client.send_json(update_data_ws)
                except Exception as e:
                    # Remove disconnected clients
                    logger.error(f"Failed to send WebSocket message to client: {str(e)}")
                    try:
                        connected_clients[job_id].remove(client)
                    except ValueError:
                        pass  # Client already removed
            
            # Clean up empty client lists
            if not connected_clients[job_id]:
                del connected_clients[job_id]
                
    except Exception as e:
        # Log error but don't raise - we don't want job processing to fail due to notification issues
        logger.error(f"Error updating job {job_id}: {str(e)}")
        print(f"Error updating job {job_id}: {str(e)}")

def generate_change_summary(df_result, provider_npi_column: str) -> str:
    """
    Generate a simple summary of changes with provider NPI list.
    
    Args:
        df_result: DataFrame containing the corrected data
        provider_npi_column: Name of the provider NPI column
        
    Returns:
        String containing provider NPIs and basic change info
    """
    try:
        # Get unique provider NPIs that were changed
        if isinstance(df_result, pl.DataFrame):
            changed_providers = df_result.get_column(provider_npi_column).unique().to_list() if provider_npi_column in df_result.columns else []
            changed_provider_count = len(changed_providers)
            columns = df_result.columns
        else:
            changed_providers = df_result[provider_npi_column].unique() if provider_npi_column in df_result.columns else []
            changed_provider_count = len(changed_providers)
            columns = df_result.columns.tolist() if hasattr(df_result.columns, 'tolist') else list(df_result.columns)
        
        # Get the fields that were changed (exclude the provider NPI column)
        changed_fields = [col for col in columns if col != provider_npi_column and col != 'Region']
        
        # Create provider NPI list (convert to strings)
        #provider_npi_list = [str(npi) for npi in changed_providers]
        
        # Build summary
        summary_parts = []
        summary_parts.append(f"Changes applied to all the records for {changed_provider_count} providers,")
        
        # Add provider NPI list
        # if provider_npi_list:
        #     npi_text = ', '.join(provider_npi_list)
        #     summary_parts.append(f" {provider_npi_column}: {npi_text}.")

        if changed_fields:
            summary_parts.append(f"Modified fields are: {', '.join(changed_fields)}.")
        
        
        return " ".join(summary_parts)
        
    except Exception as e:
        return f"Error generating change summary: {str(e)}"


@gendata_router.post("/upload-trigger-file")
async def upload_trigger_file(
    file: UploadFile = File(...),
    issue_key: Optional[str] = Form(None),
    background_tasks: BackgroundTasks = BackgroundTasks()
):
    """
    Endpoint to upload a trigger file for processing.
    The file will be saved to Azure Blob storage as a temporary file in the background.
    """
    try:
        job_id = str(uuid.uuid4())
        job_store.insert_job({
            "job_id": job_id,
            "status": JobStatus.PENDING,
            "message": "Preparing file upload",
            "issue_key": issue_key or f"FILE-{job_id[:8]}",
            "created_at": datetime.now(),
            "updated_at": datetime.now(),
        })

        content = await file.read()
        file_size_mb = len(content) / (1024 * 1024)
        blob_name = f"HPPDM_TESTDATA/TEMP/{issue_key}_temp_{job_id}_{file.filename}"

        # Schedule background upload
        background_tasks.add_task(
            upload_to_azureblob,
            job_id,
            blob_name,
            content,
            file.filename,
            file_size_mb,
            issue_key or f"FILE-{job_id[:8]}"
        )

        return FileUploadResponse(
            job_id=job_id,
            message="File upload scheduled. Processing in background.",
            status=JobStatus.PENDING
        )

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to schedule file upload: {str(e)}"
        )

@gendata_router.get("/files/{file_id}/download")
def get_file_for_download(file_id: str):
    """
    Retrieves a file from Azure Blob Storage by its unique identifier and streams it efficiently
    with controlled memory usage (4MB chunks) to handle large files with ~50K rows per batch.
    """
    try:
        track_memory_usage("Starting file download request")
        print(f"[DEBUG] Starting download request for file ID: {file_id}")
        
        # Find job record by either file_id or job_id
        job = job_store.find_one({"file_id": file_id}) or job_store.find_one({"job_id": file_id})
        
        if not job or not (job.get("file_name") or job.get("file_id")):
            print(f"[DEBUG] No job found with ID: {file_id}")
            track_memory_usage("Download request failed - job not found")
            raise HTTPException(status_code=404, detail=f"File with ID {file_id} not found")
            
        # Extract blob information
        blob_name = job.get("file_name")
        container_name = job.get("container", "hptsapis")
        
        # If no blob name found, construct one
        if not blob_name:
            region = job.get("region", "CO")
            real_file_id = job.get("file_id", file_id)
            blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_Defect_testdata_{job.get('issue_key', 'unknown')}_{real_file_id}.txt"
            
        print(f"[DEBUG] Accessing blob: {blob_name} in container {container_name}")
        track_memory_usage(f"Before creating blob client for {blob_name}")
        
        # Create blob client with optimized settings
        blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
        blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_name)
        
        # Verify blob exists and get properties
        try:
            blob_properties = blob_client.get_blob_properties()
            total_size = blob_properties.size
            print(f"[DEBUG] Blob found: {blob_name}, Size: {total_size/1024/1024:.2f} MB")
            track_memory_usage(f"Blob found: {blob_name}, Size: {total_size/1024/1024:.2f} MB")
        except Exception as e:
            print(f"[DEBUG] Error accessing blob: {str(e)}")
            track_memory_usage("Download request failed - blob not found")
            raise HTTPException(status_code=404, detail=f"File not found in storage: {str(e)}")
        
        # Define memory-efficient streaming function
        def stream_blob_content():
            # Track total bytes streamed
            downloaded = 0
            chunk_index = 0
            
            # Fixed chunk size for memory control - 2MB per chunk
            chunk_size = 2 * 1024 * 1024
            
            try:
                track_memory_usage("Before starting download stream")
                # Calculate estimated row count for logging
                # Assuming average of 200 bytes per row (rough estimate)
                est_total_rows = total_size / 200
                est_rows_per_chunk = chunk_size / 200
                
                # Create download stream with optimized settings for large files
                download_stream = blob_client.download_blob(
                    max_concurrency=4,  # Reduced concurrency to control memory
                    timeout=3600        # 1 hour timeout for very large files
                )
                
                track_memory_usage("After creating download stream, before first chunk")
                
                # Stream in chunks using the built-in chunks method
                for data in download_stream.chunks():
                    # Track memory at regular intervals
                    if chunk_index % 20 == 0:
                        track_memory_usage(f"During download - chunk {chunk_index}, {downloaded/1024/1024:.2f}MB/{total_size/1024/1024:.2f}MB")
                        gc.collect()
                    
                    # Update progress tracking
                    read_bytes = len(data)
                    downloaded += read_bytes
                    progress = (downloaded / total_size) * 100 if total_size > 0 else 0
                    
                    # Log progress at reasonable intervals
                    if chunk_index % 20 == 0 or chunk_index < 2 or downloaded == total_size:
                        est_rows = int(downloaded / 200)
                        print(f"[DEBUG] Streaming chunk {chunk_index+1}: {read_bytes/1024/1024:.2f} MB. "
                              f"Progress: {progress:.1f}% (~{est_rows:,} of ~{int(est_total_rows):,} estimated rows)")
                    
                    chunk_index += 1
                    yield data
                    
                    # Release reference to data to help garbage collector
                    del data
                    # Force garbage collection periodically
                    if chunk_index % 20 == 0:
                        gc.collect()
                
                # Verify completeness
                if downloaded < total_size:
                    print(f"[WARNING] Download incomplete! Only received {downloaded}/{total_size} bytes ({(downloaded/total_size)*100:.1f}%)")
                    track_memory_usage(f"Warning: Download incomplete - {downloaded/1024/1024:.2f}MB/{total_size/1024/1024:.2f}MB")
                else:
                    print(f"[INFO] Download complete: {downloaded:,} bytes in {chunk_index} chunks")
                    track_memory_usage(f"Download complete: {downloaded/1024/1024:.2f}MB in {chunk_index} chunks")
                    
            except Exception as e:
                import traceback
                error_detail = traceback.format_exc()
                print(f"[ERROR] Stream error: {str(e)}\n{error_detail}")
                track_memory_usage(f"Error during streaming: {str(e)}")
                # Even in case of error, try to yield something to prevent response hanging
                yield f"Error during file streaming: {str(e)}".encode('utf-8')
            
            finally:
                # Ensure resources are properly cleaned up
                download_stream = None
                track_memory_usage("After download complete, cleaning up resources", force_gc=True)
        
        # Derive filename for download
        file_name = blob_name.split('/')[-1] if '/' in blob_name else f"{file_id}.txt"
        
        # Track memory before returning streaming response
        track_memory_usage("Before returning streaming response")
        
        # Return streaming response
        return StreamingResponse(
            stream_blob_content(),
            media_type="text/plain",
            headers={
                "Content-Disposition": f"attachment; filename={file_name}",
                "Content-Length": str(total_size)
            }
        )
                
    except HTTPException:
        raise
    except Exception as e:
        print(f"[ERROR] File download failed: {str(e)}")
        print(traceback.format_exc())
        track_memory_usage(f"File download failed with error: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Server error while retrieving file: {str(e)}")

@gendata_router.post("/generate-file", response_model=JiraResponseComplex)
def generate_file_endpoint(request: JiraRequestComplex, data: Dict[str, Any] = None):
    """
    Endpoint to generate a file from provided data and save it to Azure Blob Storage
    """
    try:
        # Verify input data exists
        if not data:
            raise ValueError("No data provided for file generation")
        
        # Get region and separator
        region = data.get("region", "CO") if isinstance(data, dict) else "CO"
        known_separators = {
            'WA': '|', 'CO': '|', 'GA': '|', 'HI': '|',
            'MAS': '|', 'NCAL': '|', 'SCAL': '|'
        }
        separator = known_separators.get(region, '|')

        # Convert data to DataFrame if needed
        if isinstance(data, dict):
            # Single dict case
            df = pl.DataFrame([data])
        elif isinstance(data, list):
            # List of dicts case
            df = pl.DataFrame(data)
        elif isinstance(data, pl.DataFrame):
            # Already a DataFrame
            df = data
        else:
            raise ValueError(f"Unsupported data type: {type(data)}")
        
        row_count = len(df)
        
        # Generate and save file using Azure Blob Storage
        file_metadata = generate_and_save_file_to_azure_blob(
            data=df,
            region=region,
            file_name_prefix=f'jira_{request.issue}',
            separator=separator,
            batch_size=10000,
            metadata={
                "issue_key": request.issue,
                "region": region,
                "row_count": row_count
            }
        )
        
        # Create download URL for the API response
        download_url = f"/api/v3/hppdm/files/{file_metadata['file_id']}/download"
        
        return JiraResponseComplex(
            response=f"File generated successfully. Contains {row_count} records.",
            file_path=download_url
        )
        
    except Exception as e:
        raise HTTPException(
            status_code=500, 
            detail=f"Error generating file: {str(e)}"
        )

async def process_defect_extraction(
    job_id: str,
    issue_key: str,
    file: str,
    source_type: str,
    record_scope: str,
    db_name: str
):
    """
    Background task to process Jira defect extraction and generate test data files
    with real-time WebSocket status updates
    """
    global llm
    track_memory_usage("Starting defect extraction process")

    #print('***********************************************', file)
    
    try:
        if source_type.upper() == 'SQL':
            if not db_name:
                raise Exception("db_name must be provided for SQL source.")
            creds = db_credentials.get(db_name)
            if not creds:
                raise Exception(f"No credentials found for database '{db_name}'.")
            db_database = creds['db_database']
            print(' ***********************************************', db_database, db_name)
        else:
            db_database = None       
        # Update job status to processing
        job_store.update_one(
            {"job_id": job_id},
            {"status": JobStatus.PROCESSING, 
             "message": "Starting defect extraction", 
             "updated_at": datetime.now()}
        )
        # Send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, "Starting defect extraction")
        await asyncio.sleep(0)
        # Get Jira defect
        await notify_job_update(job_id, JobStatus.PROCESSING, "Fetching Jira issue details")
        await asyncio.sleep(0)
        try:
            jira_defect = get_jira_defect(jira_key=issue_key)
            
            # Check if jira_defect contains an error
            if "error" in jira_defect:
                raise Exception(jira_defect["error"])
                
            jira_defect_text = f"Summary: {jira_defect['summary']} \nDescription: {jira_defect['description']}"
        except Exception as e:
            error_message = str(e)
            
            # Generate user-friendly error message using LLM
            # user_friendly_error = await make_error_user_friendly_with_llm(
            #     error_message, 
            #     issue_key, 
            #     "Jira",
            #     llm
            # )
            
            await notify_job_update(job_id, JobStatus.FAILED, error_message)
            # Update job store
            job_store.update_one(
                {"job_id": job_id},
                {"status": JobStatus.FAILED, 
                 "message": error_message, 
                 "updated_at": datetime.now(),
                 "error": error_message}
            )
            raise
          
        # Update job status with info
        job_store.update_one(
            {"job_id": job_id},
            {"message": "Analyzing Jira defect content", 
             "updated_at": datetime.now()}
        )
        # Send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, "Analyzing Jira defect content")
        await asyncio.sleep(0)
        
        # Initialize LLM if not already done
        if llm is None:
            await init_llm()
        
        # Process with LLM to extract structured data
        track_memory_usage("Before LLM processing")
        defect_chain = JIRA_DEFECT_Complex | llm
        defect_map = await defect_chain.ainvoke({"jira_extract": jira_defect_text})
        track_memory_usage("After LLM processing")

        logging.info(f"Defect map: {defect_map}")
        # Send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, "Structured data extracted successfully")
        await asyncio.sleep(0)
        # Parse the structured data
        parsed_json = json.loads(defect_map)
        extracted_data = [{key: value for key, value in item.items()} for item in parsed_json]
        extracted_keys = [list(item.keys()) for item in extracted_data]
        flattened_keys = list(set(key for sublist in extracted_keys for key in sublist))
        
        logging.info(f"Extracted keys: {flattened_keys}")
        
        # Add tracking for region data fetch which is likely memory intensive
        regions = [item.get("Region") for item in extracted_data if "Region" in item]
        region = regions[0] if regions else "CO"
        track_memory_usage(f"Before fetching data for region: {region}")

        # Region-specific configurations
        known_separators = {
            'WA': '|', 'CO': '|', 'GA': '|', 'HI': '|',
            'MAS': '|', 'NCAL': '|', 'SCAL': '|'
        }
        
        
        known_encodings = {
            'WA': 'utf8', 'CO': 'latin1', 'GA': 'latin-1',
            'HI': 'Windows-1252', 'MAS': 'ascii', 'NCAL': 'utf-8', 
            'NW': 'Windows-1252', 'SCAL': 'utf-8'
        }

        collection_region = {
            'WA': 'WA_batch', 'CO': 'CO_batch', 'GA': 'GA_batch',
            'HI': 'HI_batch', 'MAS': 'MAS_batch', 'NCAL': 'NCAL_batch',
            'NW': 'NW_batch', 'SCAL': 'SCAL_batch'
        }

        table_region = {
            'WA': 'STAGE_WA_ALL', 'CO': 'STAGE_CO_ALL', 'GA': 'STAGE_GA2_ALL',
            'HI': 'STAGE_HI_ALL', 'MAS': 'STAGE_MAS_ALL', 'NCAL': 'STAGE_NCAL_ALL',
            'NW': 'STAGE_NW_ALL', 'SCAL': 'STAGE_SCAL_ALL'
        }

        providernpi_column_region = {
            'WA': '96-Pvd_NPI', 'CO': '96-Pvd_NPI', 'GA': '96-Pvd_NPI',
            'HI': 'provnpi', 'MAS': 'ProvNPI', 'NCAL': '96-Pvd_NPI', 
            'SCAL': '96-Pvd_NPI', 'NW': 'Provider NPI'
        }

        identifier_column_region = {
            'WA': '0-Identifier', 'CO': '0-Identifier', 'GA': '0-Identifier',
            'HI': 'Identifier', 'MAS': 'Identifier', 'NCAL': '0-Identifier',
            'SCAL': '0-Identifier', 'NW': 'Identifier'
        }

        sql_identifier_column_region = {
            'WA': 'IDENTIFIER', 'CO': 'IDENTIFIER', 'GA': 'IDENTIFIER',
            'HI': 'IDENTIFIER', 'MAS': 'IDENTIFIER', 'NCAL': 'IDENTIFIER',
            'SCAL': 'IDENTIFIER', 'NW': 'IDENTIFIER'
        }

        sql_pvdnpi_column_region = {
            'WA': 'PVD_NPI', 'CO': 'PVD_NPI', 'GA': 'PVD_NPI',
            'HI': 'PROVNPI', 'MAS': 'PROVIDER_NPI', 'NCAL': 'PVD_NPI',
            'SCAL': 'PVD_NPI', 'NW': 'PROVIDER_NPI'
        }
        
        # Get region and send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, f"Processing data for region: {region}")
        await asyncio.sleep(0)
        # Get region-specific settings
        separator = known_separators.get(region, '|')
        encoding = known_encodings.get(region, 'utf-8')
        provider_npi_column = providernpi_column_region.get(region, '96-Pvd_NPI')
        identifier_column = identifier_column_region.get(region, '0-Identifier')

        job_store.update_one(
            {"job_id": job_id},
            {"message": "Determining region", "updated_at": datetime.now()}
        )
        
        # Get region and send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, f"Processing data for region: {region}")  
        await asyncio.sleep(0)
        # Get region-specific settings
        separator = known_separators.get(region, '|')
        encoding = known_encodings.get(region, 'utf-8')
        provider_npi_column = providernpi_column_region.get(region, '96-Pvd_NPI')
        identifier_column = identifier_column_region.get(region, '0-Identifier')

        # Determine issue type
        job_store.update_one(
            {"job_id": job_id},
            {"message": "Determining issue type", "updated_at": datetime.now()}
        )
        # Send WebSocket update
        await notify_job_update(job_id, JobStatus.PROCESSING, "Determining issue type")
        await asyncio.sleep(0)
        
        # Initialize LLM if not already done
        if llm is None:
            await init_llm()
        
        issue_type_chain = JIRA_ISSUE_TYPE | llm
        issue_type = await issue_type_chain.ainvoke({"jira_desc": jira_defect_text})

        logging.info(f"Issue type determined: {issue_type}")
        
        job_store.update_one(
            {"job_id": job_id},
            {"$set": {"message": f"Processing as {issue_type} issue", "updated_at": datetime.now()}}
        )
        await notify_job_update(job_id, JobStatus.PROCESSING, f"Processing as {issue_type} issue")
        await asyncio.sleep(0)
        # Process according to issue type
        _df_result_all_row_count = 0  # captured before df_result_all is released to avoid len(None)


        if issue_type == 'Data Correction':

            
            await notify_job_update(job_id, JobStatus.PROCESSING, "Starting data correction process")
            await asyncio.sleep(0)
            df_defect = pl.DataFrame(parsed_json)

            df_defect = df_defect.rename({col: str(col).strip() for col in df_defect.columns})
            df_defect = df_defect.with_columns(
                pl.col(provider_npi_column).cast(pl.Utf8).str.strip_chars().alias(provider_npi_column)
            )

            provider_npis = df_defect[provider_npi_column].to_list()


            logging.info(f"Provider NPIs extracted: {provider_npis}")

            await notify_job_update(job_id, JobStatus.PROCESSING, f"Fetching region data for {region}")
            await asyncio.sleep(0)
            region = region.upper().replace('KP','')

            #print('****************** REGION ******************', region)

            provider_npis_str = '(' + ','.join(map(str, provider_npis)) + ')'
            pvd_npi_sql = sql_pvdnpi_column_region.get(region, 'PVD_NPI')
            

            
            if source_type == 'SQL':
                try: 
                    sql_query =  f"SELECT * FROM {db_database}.epdm.{table_region.get(region)} WHERE {pvd_npi_sql} IN {provider_npis_str}"
                    print(sql_query)
                    df_csv = await region_data_sql_db(
                        region= region,
                        sql_table_name = table_region.get(region),
                        provider_npi_column= provider_npi_column,
                        sql_query = sql_query, 
                        db_name = db_name,
                        db_credentials=db_credentials,
                        return_format="polars"
                    ) 
                except Exception as e:
                    error_message = str(e)
                    
                    # Generate user-friendly error message using LLM
                    # user_friendly_error = await make_error_user_friendly_with_llm(
                    #     error_message, 
                    #     issue_key, 
                    #     "SQL",
                    #     llm
                    # )
                    
                    # Immediate failure notification
                    await notify_job_update(job_id, JobStatus.FAILED, error_message)
                    # Update job store
                    job_store.update_one(
                        {"job_id": job_id},
                        {"status": JobStatus.FAILED, 
                        "message": user_friendly_error, 
                        "updated_at": datetime.now(),
                        "error": error_message}
                    )
                    raise 

            else:
                try:
                    df_csv = await region_data_from_file(  file_path=file,
                        provider_npi_column= provider_npi_column,
                        provider_npis= provider_npis,
                        region= region,
                        notify_job_update_func=notify_job_update,
                        job_id=job_id,
                        return_format="polars"
                    ) 
                except Exception as e:

                    print('********************** Error reading file ***********************')
                    error_message = str(e)
                    
                    # Generate user-friendly error message using LLM
                    # user_friendly_error = await make_error_user_friendly_with_llm(
                    #     error_message, 
                    #     issue_key, 
                    #     "File"
                    # )
                    
                    # Immediate failure notification
                    await notify_job_update(job_id, JobStatus.FAILED, error_message)
                    # Update job store
                    job_store.update_one(
                        {"job_id": job_id},
                        {"status": JobStatus.FAILED, 
                        "message": error_message, 
                        "updated_at": datetime.now(),
                        "error": error_message}
                    )
                    raise     



            await notify_job_update(job_id, JobStatus.PROCESSING, "Processing data correction values")
            await asyncio.sleep(0)

            df_csv = df_csv.rename({col: str(col).strip() for col in df_csv.columns})
            all_columns = df_csv.columns

            df_defect = df_defect.with_columns(
                pl.col(provider_npi_column).cast(pl.Utf8).str.strip_chars().alias(provider_npi_column)
            )

            #logging.info(f"Defect data after trimming provider NPI column: {df_defect.head(3)}")

            non_key_columns = [col for col in df_defect.columns if col != provider_npi_column]
            agg_expressions = [
                pl.col(col)
                .cast(pl.Utf8)
                .filter(pl.col(col).cast(pl.Utf8).is_not_null() & (pl.col(col).cast(pl.Utf8) != ""))
                .first()
                .fill_null("")
                .alias(col)
                for col in non_key_columns
            ]


            if agg_expressions:
                df_defect = df_defect.group_by(provider_npi_column).agg(agg_expressions)
            else:
                df_defect = df_defect.unique(subset=[provider_npi_column])

            df_result = df_defect
            df_result = df_result.with_columns(
                pl.col(provider_npi_column)
                .map_elements(
                    lambda x: str(int(float(x))).strip() if x is not None and str(x).replace('.', '', 1).isdigit() else (str(x).strip() if x is not None else x),
                    return_dtype=pl.Utf8
                )
                .alias(provider_npi_column)
            )
            remaining_columns = [col for col in df_csv.columns if col not in df_defect.columns]

            if provider_npi_column not in remaining_columns:
                remaining_columns.append(provider_npi_column)

            strip_exprs = [
                pl.when(pl.col(col).is_not_null())
                .then(pl.col(col).cast(pl.Utf8).str.strip_chars())
                .otherwise(pl.lit(None))
                .alias(col)
                for col in df_csv.columns
            ]
            df_csv = df_csv.with_columns(strip_exprs)

            df_csv = df_csv.with_columns(
                pl.col(provider_npi_column)
                .map_elements(
                    lambda x: str(int(float(x))).strip() if x is not None and str(x).replace('.', '', 1).isdigit() else (str(x).strip() if x is not None else x),
                    return_dtype=pl.Utf8
                )
                .alias(provider_npi_column)
            )

           
            df_result_all = df_result.join(df_csv.select(remaining_columns), how='left', on=provider_npi_column)
            df_result_all = df_result_all.select(all_columns)

            #print('******************************************** df_result_all',df_result_all)

            change_summary = generate_change_summary(df_result, provider_npi_column)

            await notify_job_update(job_id, JobStatus.PROCESSING, "Data correction processing complete")
            await asyncio.sleep(0)
            # Generate and save the final file
            await notify_job_update(job_id, JobStatus.PROCESSING, "Preparing to save generated file")
            await asyncio.sleep(0)

            if source_type == 'SQL':
                df_result_all = _drop_first_column_if_present(df_result_all)
        
            file_metadata = generate_and_save_file_to_azure_blob(
                data=df_result_all,
                region=region,
                file_name_prefix=f"Defect_testdata_{issue_key}",
                batch_size=10000,
                metadata={
                    "issue_key": issue_key,
                    "issue_type": issue_type,
                    "job_id": job_id
                }
            )

            if  record_scope.upper() == 'ALL':
                if source_type == 'SQL': 
                   # print("************************************************** SQL_ALL")
                    await notify_job_update(job_id, JobStatus.PROCESSING, "Appending additional data from query")
                    await asyncio.sleep(0)
                    additional_data_query = f"SELECT * FROM {db_database}.epdm.{table_region.get(region)} WHERE CAST({pvd_npi_sql} AS VARCHAR) NOT IN {provider_npis_str}"
                    
                    track_memory_usage("After preparing SQL query, before executing append operation")
                    # Append the regional data to the same blob
                    append_result = await query_region_and_append_to_azure_blob(
                    connection_string=global_config.AZURE_BLOB_STRING,
                    container_name="hptsapis",
                    blob_name=file_metadata["file_name"],
                    region=region,
                    sql_query= additional_data_query,  # Optional custom query
                    db_name = db_name,
                    db_credentials=db_credentials,
                    batch_size=5000,  # Reduced from 10000 to lower peak memory
                    separator = separator,
                    include_header=False,  # Don't include header since the file already has one
                    log_progress=True,
                    notify_job_update_func=notify_job_update,
                    job_id=job_id,
                    track_memory_usage_func=track_memory_usage,
                    job_status_enum=JobStatus
                    )
                else:

                    await notify_job_update(job_id, JobStatus.PROCESSING, "Appending additional data from file")
                    await asyncio.sleep(0)
                    # Append the regional data to the same blob
                  #  print("************************************************** ALL_FILE")
                    append_result = await append_new_records_from_blob(
                                    connection_string=global_config.AZURE_BLOB_STRING,
                                    container_name="hptsapis",
                                    blob_name=file_metadata["file_name"],
                                    temp_blob_path=file,
                                    df_result_all=df_result_all,  # <-- must be available in your scope
                                    provider_npi_column=provider_npi_column,
                                    separator=separator,
                                    encoding=encoding,
                                    batch_size=10000,
                                    include_header= False,
                                    log_progress= True,
                                    notify_job_update_func= notify_job_update,
                                    job_id=job_id
                                )

            # Check if file metadata is valid
            if file_metadata and "file_id" in file_metadata and "file_name" in file_metadata:
                # Capture row count before cleanup may null df_result_all
                _df_result_all_row_count = len(df_result_all) if df_result_all is not None else 0
                # Release large frames now — append is done, no longer needed
                df_result_all = None
                df_result = None
                df_all = None
                gc.collect()
                track_memory_usage("After releasing large frames (Data Correction complete)", force_gc=True)
                await notify_job_update(
                    job_id,
                    JobStatus.COMPLETED,
                    "File processing completed successfully",
                    f"/api/v3/hppdm/files/{file_metadata['file_id']}/download"
                )
                await asyncio.sleep(0)
            else:
                raise ValueError("Failed to generate file metadata for blob storage")

            
        elif issue_type == 'Scenarios':

            
            await notify_job_update(job_id, JobStatus.PROCESSING, "Starting scenario processing")
            await asyncio.sleep(0)
            region = region.upper().replace('KP','')
            await notify_job_update(job_id, JobStatus.PROCESSING, f"Fetching sample data for region {region}")
            await asyncio.sleep(0)
            pvd_npi_sql = sql_pvdnpi_column_region.get(region, 'PVD_NPI')
            identifier_sql = sql_identifier_column_region.get(region, 'IDENTIFIER')

            
            if source_type == 'SQL':
                track_memory_usage(
                    f"Before scenario SQL sample fetch (TOP {SCENARIO_SQL_SAMPLE_ROWS})"
                )
                sql_query =  f"SELECT TOP {SCENARIO_SQL_SAMPLE_ROWS} * FROM {db_database}.epdm.{table_region.get(region)} WHERE {identifier_sql} = 'I' AND {pvd_npi_sql} IS NOT NULL"
                df_all = await region_data_sql_db(
                    region=region,
                    sql_table_name=table_region.get(region),
                    provider_npi_column=provider_npi_column,
                    sql_query=sql_query,
                    db_name=db_name,
                    db_credentials=db_credentials,
                    return_format="polars",
                    chunksize=500  # smaller chunks → lower peak per iteration
                )
                gc.collect()  # force GC to release lingering tuple/frame refs
                track_memory_usage(
                    f"After scenario SQL sample fetch (rows={len(df_all)})"
                )

            else:
                df_all = await region_data_from_file(  file_path=file,
                     provider_npi_column= provider_npi_column,
                     num_rows_to_get=2000,
                     region= region,
                     identifier_column_region = identifier_column_region.get(region, ''),
                     notify_job_update_func=notify_job_update,
                     job_id=job_id,
                     return_format="polars"
                )

            # Capture full column order for both SQL and file paths
            all_columns = df_all.columns

            resolved_identifier_column = _resolve_identifier_column_name(df_all, identifier_column)
            if resolved_identifier_column:
                sample_data = df_all.filter(pl.col(resolved_identifier_column).cast(pl.Utf8) == 'I')
            else:
                sample_data = df_all
                await notify_job_update(
                    job_id,
                    JobStatus.PROCESSING,
                    f"Warning: Identifier column '{identifier_column}' not found; using unfiltered sample data"
                )
                await asyncio.sleep(0)

            await notify_job_update(job_id, JobStatus.PROCESSING, "Preparing data for scenario generation")
            await asyncio.sleep(0)
            selected_columns = [col for col in flattened_keys if col in sample_data.columns]

            # ── Early narrowing: keep only columns needed for sampling + join ──
            # This sheds the bulk of wide-table column data (often 200+ cols → ~10)
            # before the heavy grouping/sampling operations.
            _needed_cols_set = set(selected_columns)
            _needed_cols_set.add(provider_npi_column)
            if resolved_identifier_column:
                _needed_cols_set.add(resolved_identifier_column)
            _narrow_cols = [c for c in sample_data.columns if c in _needed_cols_set]
            sample_data = sample_data.select(_narrow_cols)
            # If sample_data is a filtered view of df_all, the original df_all
            # is no longer needed for sampling — but we still need it for the
            # join later.  We do NOT release df_all here.
            gc.collect()
            track_memory_usage("After narrowing sample_data columns")
            
            # Check if provider_npi_column exists in the dataframe before selecting it
            if provider_npi_column in sample_data.columns:
                selected_columns.append(provider_npi_column)
                selected_columns = list(dict.fromkeys(selected_columns))
                
                lazy_sample_data = _optimize_lazyframe_for_memory(
                    sample_data.lazy(),
                    select_columns=selected_columns,
                    filter_any_not_null_columns=selected_columns,
                    cast_utf8_columns=[provider_npi_column],
                    use_categorical_for_utf8=True,
                )
                lazy_sample_data = lazy_sample_data.unique()

                try:
                    grouped_exprs = []
                    for col in selected_columns:
                        if col == provider_npi_column:
                            continue
                        grouped_exprs.append(
                            pl.col(col)
                            .cast(pl.Utf8)
                            .drop_nulls()
                            .unique()
                            .sort()
                            .str.concat('||')
                            .alias(col)
                        )

                    grouped_lazy = lazy_sample_data.group_by(provider_npi_column).agg(grouped_exprs)
                    sample_data = _collect_lazy_safe(grouped_lazy).rechunk()
                    sample_values = sample_data.filter(pl.col(provider_npi_column).is_not_null()).sample(n=2000, with_replacement=True)
                except Exception as e:
                    await notify_job_update(job_id, JobStatus.PROCESSING, f"Warning: Grouping failed - {str(e)}")
                    await asyncio.sleep(0)
                    sample_data = _collect_lazy_safe(lazy_sample_data).rechunk()
                    sample_values = sample_data.sample(n=2000, with_replacement=True)
            else:
                await notify_job_update(job_id, JobStatus.PROCESSING, f"Warning: Provider NPI column '{provider_npi_column}' not found")
                await asyncio.sleep(0)
                lazy_sample_data = _optimize_lazyframe_for_memory(
                    sample_data.lazy(),
                    select_columns=selected_columns,
                    filter_any_not_null_columns=selected_columns,
                    use_categorical_for_utf8=True,
                )
                sample_data = _collect_lazy_safe(lazy_sample_data.unique()).rechunk()
                sample_values = sample_data.sample(n=2000, with_replacement=True)

            await notify_job_update(job_id, JobStatus.PROCESSING, "Generating test mappings")
            await asyncio.sleep(0)
            
            # Initialize LLM if not already done
            if llm is None:
                await init_llm()
            
            test_generation = GENERATE_TEST_MAP_COMPLEX | llm
            user_query = "Generate test data as for all the scenario mapping only for the fileds that are mentioned in the sample values. DO NOT INCLUDE ANY OTHER columns."
            scenario_mapping = extracted_data
            complete_map_test_data = await test_generation.ainvoke({
                "data_mapping": scenario_mapping, 
                "user_query": user_query, 
                "sample_value": sample_values, 
                "sel_columns": selected_columns, 
                "provider_npi_column": provider_npi_column
            })

            await notify_job_update(job_id, JobStatus.PROCESSING, "Generating test data")
            await asyncio.sleep(0)
            
            # Initialize LLM if not already done
            if llm is None:
                await init_llm()
            
            test_generation_data = GENERATE_TEST_DATA_COMPLEX | llm
            complete_test_data = await test_generation_data.ainvoke({
                "data_mapping_row": complete_map_test_data, 
                "sample_value": sample_values.to_dicts(), 
                "provider_npi_column": provider_npi_column
            })

            logging.info(f"Test data generation complete{complete_test_data}")

            # Release sampling intermediates — they are no longer needed
            sample_values = None
            sample_data = None
            try:
                lazy_sample_data = None
            except NameError:
                pass
            # Also release LLM chain intermediates
            complete_map_test_data = None
            gc.collect()
            track_memory_usage("After releasing sampling intermediates")


            await notify_job_update(job_id, JobStatus.PROCESSING, "Processing generated test data")
            await asyncio.sleep(0)

            parsed_json = extract_json(complete_test_data)
            # Release the raw LLM text now that JSON is extracted
            complete_test_data = None
            parsed_json = map_json_records_split(parsed_json)

            logging.info(f"Parsed JSON records: {parsed_json}")
            
            df_result = pl.DataFrame(parsed_json)
            # Release parsed JSON — DataFrame owns the data now
            parsed_json = None

            change_summary = generate_change_summary(df_result, provider_npi_column)

            remaining_columns = [col for col in all_columns if col not in df_result.columns] + [provider_npi_column]

            # ── Narrow df_all to only the remaining columns needed for the join ──
            # This releases the wide columns before the join materializes.
            _df_all_columns = df_all.columns  # capture full column order before narrowing
            _join_cols_available = [c for c in remaining_columns if c in df_all.columns]
            df_all_narrow = df_all.select(_join_cols_available)
            del df_all  # release the full-width frame
            df_all = None
            gc.collect()
            track_memory_usage("After narrowing df_all for join")

            join_right_lazy = _optimize_lazyframe_for_memory(
                df_all_narrow.lazy(),
                select_columns=_join_cols_available,
                cast_utf8_columns=[provider_npi_column],
                preserve_utf8_columns=[provider_npi_column],
                use_categorical_for_utf8=True,
            ).with_columns(pl.col(provider_npi_column).cast(pl.Utf8).alias(provider_npi_column))

            df_result_all = _collect_lazy_safe(
                df_result.lazy()
                .with_columns(pl.col(provider_npi_column).cast(pl.Utf8).alias(provider_npi_column))
                .join(join_right_lazy, on=provider_npi_column, how='left')
                .select(_df_all_columns)
            ).rechunk()

            # Release join intermediates immediately
            del df_all_narrow
            df_all_narrow = None
            join_right_lazy = None
            gc.collect()
            track_memory_usage("After join — released intermediates")

            # Add memory tracking before creating the file
            track_memory_usage("Before creating new Azure blob file")

            #print('**************************************************',df_result_all[df_result.columns].head())
            #Create a new file
            if source_type == 'SQL':

                stage_index_str = df_result_all.get_column('STAGE_Index').unique().to_list()
                stage_index_str = '(' + ','.join(map(str, stage_index_str)) + ')'
                additional_data_query = f"""
                    SELECT * FROM {db_database}.epdm.{table_region.get(region)} 
                    WHERE STAGE_{region}_ALL_IK NOT IN {stage_index_str}
                """
                df_result_all = _drop_first_column_if_present(df_result_all)

            file_metadata = generate_and_save_file_to_azure_blob(
            data = df_result_all,
            region=region,
            file_name_prefix=f"Defect_testdata_{issue_key}",
            metadata={
             "issue_key": issue_key,
             "issue_type": issue_type,
             "job_id": job_id
            }
            )

            track_memory_usage("After creating new Azure blob file")

            # ── Save lightweight NPI filter before releasing df_result_all ──
            # For file-source ALL scope, append_new_records_from_blob needs a
            # DataFrame with provider NPIs to know which records to exclude.
            if record_scope.upper() == 'ALL' and source_type != 'SQL' and df_result_all is not None:
                _scenario_npi_filter_df = df_result_all.select([provider_npi_column]).unique()
            else:
                _scenario_npi_filter_df = None

            # Check if file metadata is valid
            if file_metadata and "file_id" in file_metadata and "file_name" in file_metadata:
                # Always capture row count and release large frames NOW —
                # they have been written to blob and are no longer needed.
                # Releasing before the append (ALL scope) prevents df_result_all
                # and the SQL cursor data from coexisting in memory.
                _df_result_all_row_count = len(df_result_all) if df_result_all is not None else 0
                df_result_all = None
                df_result = None
                df_all = None
                gc.collect()
                track_memory_usage("After releasing large frames (Scenarios — before append)", force_gc=True)
                await notify_job_update(
                    job_id,
                    JobStatus.COMPLETED,
                    "File processing completed successfully",
                    f"/api/v3/hppdm/files/{file_metadata['file_id']}/download"
                )
                await asyncio.sleep(0)
            else:
                raise ValueError("Failed to generate file metadata for blob storage")
            await asyncio.sleep(0)

          

            if record_scope.upper() == 'ALL':
                if source_type == 'SQL':
                   
                    track_memory_usage("After preparing SQL query, before executing append operation")
                    # Append the regional data to the same blob
                    append_result = await query_region_and_append_to_azure_blob(
                    connection_string=global_config.AZURE_BLOB_STRING,
                    container_name="hptsapis",
                    blob_name=file_metadata["file_name"],
                    region=region,
                    sql_query= additional_data_query,  # Optional custom query
                    db_name = db_name,
                    db_credentials=db_credentials,
                    batch_size=5000,  # Reduced from 10000 to lower peak memory
                    separator = separator,
                    include_header=False,  # Don't include header since the file already has one
                    log_progress=True,
                    notify_job_update_func=notify_job_update,
                    job_id=job_id,
                    track_memory_usage_func=track_memory_usage,
                    job_status_enum=JobStatus
                    )

                    track_memory_usage("After writting additional data to Azure blob")
                    _append_ok = bool(append_result)
                    del append_result
                else:    
                    # Append the regional data to the same blob
                    append_result = await append_new_records_from_blob(
                        connection_string=global_config.AZURE_BLOB_STRING,
                        container_name="hptsapis",
                        blob_name=file_metadata["file_name"],
                        temp_blob_path=file,
                        df_result_all=_scenario_npi_filter_df,  # lightweight NPI-only filter
                        provider_npi_column=provider_npi_column,
                        separator=separator,
                        encoding=encoding,
                        batch_size=10000,
                        include_header=False,  # Don't include header since the file already has one
                        log_progress=True,
                        notify_job_update_func=notify_job_update,
                        job_id=job_id
                    )
                    track_memory_usage("After writting additional data to Azure blob")
                    _append_ok = bool(append_result)
                    del append_result
                    _scenario_npi_filter_df = None

                gc.collect()
                track_memory_usage("After append complete")

                if not _append_ok:
                    raise ValueError("Failed to append regional data to Azure blob")

        elif issue_type == 'Transformation':

            logging.info("Processing as Transformation issue")
            await notify_job_update(job_id, JobStatus.PROCESSING, "Starting transformation processing")
            await asyncio.sleep(0)
            region = region.upper().replace('KP','')
            
            
            # Parse transformation details first (this is lightweight)
            await notify_job_update(job_id, JobStatus.PROCESSING, "Parsing transformation details")
            await asyncio.sleep(0)
            
            # Initialize LLM if not already done
            if llm is None:
                await init_llm()
            
            test_generation_transformation = PARSE_COLUMN_TRANSFORMATION | llm
            transformation_result = await test_generation_transformation.ainvoke({
                "jira": jira_defect_text, 
                "provider_npi_column": provider_npi_column
            })
            
            # Extract transformation details
            transformation_details = extract_transformation_details(transformation_result)
            transformations = transformation_details.get("transformations", [])
            provider_npis = transformation_details.get("provider_npis")  
            conditions = transformation_details.get("conditions")
            transformation_type = transformation_details.get("transformation_type", "rename")

            # ── Combine / collapse-rows branch ─────────────────────────────
            # Triggered when the LLM identifies a row-merge intent. Skips the
            # normal rename/copy pipeline below and runs the streaming Polars
            # combine helper instead.
            combine_config_raw = transformation_details.get("combine_config")
            is_combine = (
                transformation_type == "combine"
                or (
                    isinstance(combine_config_raw, dict)
                    and combine_config_raw.get("concat_cols")
                )
            )
            if is_combine:
                combine_config = _resolve_combine_config(
                    transformation_details, transformations
                )
                if not combine_config["concat_cols"]:
                    raise ValueError(
                        "Combine transformation requested but no concat_cols "
                        "could be extracted from the Jira description"
                    )

                await notify_job_update(
                    job_id,
                    JobStatus.PROCESSING,
                    f"Combine transformation: joining "
                    f"{combine_config['concat_cols']} with "
                    f"'{combine_config['concat_separator']}' "
                    f"(grouping_cols={combine_config['grouping_cols'] or 'ALL_OTHERS'})",
                )
                await asyncio.sleep(0)

                combine_transformation_config = {
                    "region": region,
                    "combine_config": combine_config,
                }
                combine_region_configs = {
                    "known_separators": known_separators,
                    "known_encodings": {
                        "WA": "utf8", "CO": "latin1", "GA": "latin-1",
                        "HI": "Windows-1252", "MAS": "ascii", "NCAL": "utf-8",
                        "NW": "Windows-1252", "SCAL": "utf-8",
                    },
                    "table_region": table_region,
                    "provider_npi_column": provider_npi_column,
                }

                file_metadata, total_rows_processed = await execute_combine_transformation(
                    job_id=job_id,
                    issue_key=issue_key,
                    file=file,
                    source_type=source_type,
                    transformation_config=combine_transformation_config,
                    region_configs=combine_region_configs,
                    db_name=db_name,
                    db_database=db_database,
                    notify_job_update_func=notify_job_update,
                )

                change_summary = (
                    f"Combined {total_rows_processed} rows by joining "
                    f"{combine_config['concat_cols']} with "
                    f"'{combine_config['concat_separator']}'"
                )

                # ── Inline completion (mirrors the shared completion block
                # below). We short-circuit here because the combine flow has
                # no transformations / provider_npis to feed into the
                # limited/full transformation pipeline.
                await notify_job_update(
                    job_id,
                    JobStatus.PROCESSING,
                    f"File generated with {total_rows_processed} records",
                    change_summary,
                )
                await asyncio.sleep(0)

                try:
                    job_store.update_one(
                        {"job_id": job_id},
                        {
                            "status": JobStatus.COMPLETED,
                            "message": "File generation completed successfully.",
                            "updated_at": datetime.now(),
                            "completed_at": datetime.now(),
                            "file_id": file_metadata["file_id"],
                            "file_name": file_metadata["file_name"],
                            "blob_url": file_metadata.get("blob_url"),
                            "container": file_metadata.get("container", "hptsapis"),
                            "file_path": f"/api/v3/hppdm/files/{file_metadata['file_id']}/download",
                            "row_count": total_rows_processed,
                        },
                    )
                    logger.info(f"Job {job_id} (combine) marked as COMPLETED in job store")
                except Exception as job_update_error:
                    logger.error(
                        f"Failed to update combine job {job_id} to COMPLETED: {str(job_update_error)}"
                    )

                await notify_job_update(
                    job_id,
                    JobStatus.COMPLETED,
                    "File generation completed successfully.",
                    f"/api/v3/hppdm/files/{file_metadata['file_id']}/download",
                    change_summary,
                )
                await asyncio.sleep(0)

                try:
                    cleanup_request_memory(locals())
                    for _ in range(3):
                        gc.collect()
                    track_memory_usage("combine: post-completion cleanup", force_gc=True)
                except Exception as cleanup_error:
                    logger.warning(f"combine: post-completion cleanup failed: {cleanup_error}")
                return file_metadata
            # ── end combine branch ────────────────────────────────────────

            # Handle both old single transformation format and new multiple format
            if not transformations:
                # Fallback to single transformation format for backward compatibility
                source_column = transformation_details.get("source_column")
                target_column = transformation_details.get("target_column")
                new_column_name = transformation_details.get("new_column_name")
                
                if source_column and (target_column or new_column_name):
                    transformations = [{
                        "source_column": source_column,
                        "target_column": target_column,
                        "new_column_name": new_column_name,
                        "values": None  # No values for legacy format
                    }]

            if not transformations:
                raise ValueError("Could not extract valid transformation details")

            # Log the transformations with value information
            transformation_summary = []
            track_memory_usage(f"Transformations extracted")
            for t in transformations:
                base_transform = ""
                if transformation_type in ["rename", "rename_with_values"]:
                    base_transform = f"{t.get('source_column')} → {t.get('new_column_name')}"
                else:
                    base_transform = f"{t.get('source_column')} → {t.get('target_column') or t.get('new_column_name')}"
                
                # Add value information if present
                if t.get('values'):
                    values_str = ", ".join([str(v) if v is not None else "Null" for v in t.get('values')])
                    base_transform += f" (values: {values_str})"
                
                transformation_summary.append(base_transform)

            await notify_job_update(
                job_id,
                JobStatus.PROCESSING,
                f"{transformation_type.title()} transformation: {'; '.join(transformation_summary)}"
            )
            await asyncio.sleep(0)

            # Determine if this is a limited transformation
            is_limited_transformation = (provider_npis is not None and len(provider_npis) > 0) 
            
            if is_limited_transformation:
                print(f"Limited transformation for: {provider_npis},{conditions}")
                await notify_job_update(
                    job_id,
                    JobStatus.PROCESSING,
                    f"Limited transformation: {len(provider_npis)} providers - {'; '.join(transformation_summary)}"
                )
                await asyncio.sleep(0)
                
                # Process limited transformation with multiple transformations
                
                file_metadata, total_rows_processed = await process_limited_transformation(
                    job_id=job_id,
                    issue_key=issue_key,
                    region=region,
                    source_type=source_type,
                    file=file,
                    transformations=transformations,
                    provider_npis=provider_npis,
                    provider_npi_column=provider_npi_column,
                    table_region=table_region,
                    sql_pvdnpi_column_region=sql_pvdnpi_column_region,
                    known_separators=known_separators,
                    db_database= db_database,
                    db_name=db_name,
                    notify_job_update_func=notify_job_update,
                    conditions=conditions
                )
                
                if len(transformations) == 1:
                    t = transformations[0]
                    change_summary = f"Limited transformation ({t.get('source_column')} → {t.get('target_column') or t.get('new_column_name')}) applied to {len(provider_npis)} providers"
                else:
                    change_summary = f"Limited transformations ({len(transformations)} fields) applied to {len(provider_npis)} providers: {'; '.join(transformation_summary)}"
                
                print('Total rows processed in limited transformation:', total_rows_processed)
                
                # Add additional records if record scope is ALL
                if record_scope.upper() == 'ALL':
                    await notify_job_update(job_id, JobStatus.PROCESSING, "Adding all remaining records to the output file")
                    await asyncio.sleep(0)
                    
                    # Format the provider NPI list for queries
                    provider_npis_str = '(' + ','.join([f"'{npi}'" for npi in provider_npis]) + ')'
                    
                    if source_type == 'SQL':
                        # Create query for all records EXCEPT the ones with the specific provider NPIs
                        pvd_npi_sql = sql_pvdnpi_column_region.get(region, 'PVD_NPI')
                        additional_data_query = f"""
                            SELECT * FROM {db_database}.epdm.{table_region.get(region)} 
                            WHERE CAST({pvd_npi_sql} AS VARCHAR) NOT IN {provider_npis_str}
                        """
                        
                        track_memory_usage("After preparing SQL query, before executing append operation")
                        # Append the regional data to the same blob
                        append_result = await query_region_and_append_to_azure_blob(
                            connection_string=global_config.AZURE_BLOB_STRING,
                            container_name="hptsapis",
                            blob_name=file_metadata["file_name"],
                            region=region,
                            sql_query=additional_data_query,
                            db_name=db_name,
                            db_credentials=db_credentials,
                            batch_size=5000,  # Reduced from 10000 to lower peak memory
                            separator=separator,
                            include_header=False,  # Don't include header since the file already has one
                            log_progress=True,
                            notify_job_update_func=notify_job_update,
                            job_id=job_id,
                            track_memory_usage_func=track_memory_usage,
                            job_status_enum=JobStatus
                        )
                        
                        track_memory_usage("After writing additional data to Azure blob")
                    else:
                        # Append remaining records from the file source
                        await notify_job_update(
                            job_id, 
                            JobStatus.PROCESSING,
                            "Appending remaining records from source file"
                        )
                        
                        # For file/link sources, use append_new_records_from_blob
                        # Here we need to create a DataFrame with just the transformed NPIs to filter against
                        df_transformed = pl.DataFrame({provider_npi_column: provider_npis})
                        
                        append_result = await append_new_records_from_blob(
                            connection_string=global_config.AZURE_BLOB_STRING,
                            container_name="hptsapis",
                            blob_name=file_metadata["file_name"],
                            temp_blob_path=file,
                            df_result_all=df_transformed,  # Only contains provider NPIs that were transformed
                            provider_npi_column=provider_npi_column,
                            separator=separator,
                            encoding=encoding,
                            batch_size=10000,
                            include_header=False,
                            log_progress=True,
                            notify_job_update_func=notify_job_update,
                            job_id=job_id
                        )
                        
                        track_memory_usage("After appending additional records from source file")
                    
                    if append_result and append_result.get("total_appended"):
                        total_rows_processed += append_result.get("total_appended", 0)
                        change_summary += f" plus {append_result.get('total_appended', 0)} additional records"
                        await notify_job_update(
                            job_id,
                            JobStatus.PROCESSING,
                            f"Added {append_result.get('total_appended', 0)} additional records to output file"
                        )
                        await asyncio.sleep(0)
                
            else:
                # Full transformation with multiple transformations support
                await notify_job_update(
                    job_id,
                    JobStatus.PROCESSING,
                    f"Full transformation: {'; '.join(transformation_summary)}"
                )
                await asyncio.sleep(0)
                
                # Create blob file with unique identifier
                unique_id = str(uuid.uuid4())
                timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
                blob_name = f"HPPDM_TESTDATA/TESTDATA/{region}_Defect_testdata_{issue_key}_{unique_id[:8]}.txt"
                
                # Create blob service client
                blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
                container_client = blob_service_client.get_container_client("hptsapis")
                
                # Ensure container exists
                try:
                    container_client.get_container_properties()
                except ResourceNotFoundError:
                    container_client.create_container()
                
                table_name = table_region.get(region)
                if not table_name:
                    raise ValueError(f"No SQL table mapping found for region: {region}")
                
                separator = known_separators.get(region, '|')
                
                # Process in batches to minimize memory usage
                batch_size = 5000  # Reduced from 10k to lower peak memory for wide tables
                offset = 0
                total_rows_processed = 0
                is_first_batch = True
                
                if source_type == 'SQL':
                    await notify_job_update(
                        job_id,
                        JobStatus.PROCESSING,
                        f"Fetching data from SQL table {table_name} for region {region}"
                    )
                    await asyncio.sleep(0)
                    
                    # ── Pre-create the append blob handle once ──
                    # Reused across ALL batches to avoid per-batch BlobServiceClient overhead
                    from azure.storage.blob import ContentSettings
                    transform_blob_client = container_client.get_blob_client(blob_name)
                    
                    while True:
                        track_memory_usage(f"Before processing batch at offset {offset}")
                        
                        # Update job status
                        await notify_job_update(
                            job_id, 
                            JobStatus.PROCESSING, 
                            f"Processed {total_rows_processed} rows so far"
                        )
                        await asyncio.sleep(0)
                        
                        # SQL query for this batch
                        stage_index = f"STAGE_{region}_ALL_IK"
                        batch_sql = f"""
                            SELECT * FROM {db_database}.epdm.{table_name} 
                            ORDER BY {stage_index}
                            OFFSET {offset} ROWS FETCH NEXT {batch_size} ROWS ONLY
                        """
                        
                        # Get batch data — chunksize=0 disables internal chunking since
                        # the SQL already limits rows via OFFSET/FETCH
                        batch_data = await region_data_sql_db(
                            region=region,
                            sql_table_name=table_name,
                            provider_npi_column=provider_npi_column,
                            sql_query=batch_sql,
                            db_name=db_name,
                            db_credentials=db_credentials,
                            return_format="polars",
                            chunksize=batch_size,  # Match SQL FETCH size
                        )
                        
                        # Check if we got data
                        if _is_failed_or_empty_batch(batch_data):
                            break

                        # Apply multiple transformations to this batch
                        batch_data = apply_transformation_to_batch(
                            batch_data, 
                            source_column=None,  # Not used for multiple transformations
                            transformations=transformations
                        )
                        
                        batch_rows = len(batch_data)
                        total_rows_processed += batch_rows
                        
                        # Drop first column in-place to save memory
                        batch_data = _drop_first_column_if_present(batch_data)
                        
                        # ── Convert DataFrame → bytes eagerly, then release DataFrame ──
                        # This prevents the DataFrame and its CSV bytes from co-existing
                        # in memory, cutting peak memory by ~50% for wide tables.
                        use_header = is_first_batch
                        csv_buf = io.BytesIO()
                        if use_header:
                            header_line = separator.join(batch_data.columns) + '\n'
                            csv_buf.write(header_line.encode('utf-8'))
                        
                        batch_data.write_csv(
                            csv_buf,
                            separator=separator,
                            include_header=False,
                            quote_style="never"
                        )
                        csv_bytes = csv_buf.getvalue()
                        csv_buf.close()
                        del csv_buf
                        
                        # ── Release DataFrame BEFORE uploading to blob ──
                        del batch_data
                        gc.collect()
                        
                        # ── Append bytes to pre-existing blob client ──
                        if is_first_batch:
                            transform_blob_client.create_append_blob(
                                content_settings=ContentSettings(content_type='text/plain')
                            )
                            print(f"Created append blob: {blob_name}")
                        
                        transform_blob_client.append_block(csv_bytes)
                        print(f"Appended {len(csv_bytes) / 1024:.2f} KB to blob {blob_name}")
                        del csv_bytes
                        
                        # No longer first batch after the first write
                        is_first_batch = False
                        
                        # Update offset for next batch
                        offset += batch_size
                        
                        # Check if this was the last batch (less than requested rows)
                        if batch_rows < batch_size:
                            break
                        
                        gc.collect()
                        track_memory_usage(f"After processing batch at offset {offset}", force_gc=True)
                else:
                    # BLOB/FILE: Read in batches, transform, write in batches
                    track_memory_usage(f"Transformations blob reading")
                    await notify_job_update(
                        job_id, JobStatus.PROCESSING,
                        f"Reading and transforming data from blob file {file}"
                    )
                    await asyncio.sleep(0)
                    blob_client = blob_service_client.get_blob_client(container="hptsapis", blob=file)
                    content = HybridBlobReader(blob_client, encoding=encoding)
                    
                    # ── Pre-create the append blob handle once for file source ──
                    from azure.storage.blob import ContentSettings as CS2
                    transform_blob_client_file = container_client.get_blob_client(blob_name)
                    
                    for chunk in _iter_polars_csv_chunks(content, separator=separator, batch_size=batch_size):
                        
                        # Apply multiple transformations to this batch
                        chunk = apply_transformation_to_batch(
                            chunk, 
                            source_column=None,  # Not used for multiple transformations
                            transformations=transformations
                        )
                        
                        track_memory_usage(f"After apply_transformation_to_batch")

                        batch_rows = len(chunk)
                        total_rows_processed += batch_rows
                        
                        # ── Convert DataFrame → bytes eagerly, then release ──
                        csv_buf = io.BytesIO()
                        if is_first_batch:
                            header_line = separator.join(chunk.columns) + '\n'
                            csv_buf.write(header_line.encode('utf-8'))
                        chunk.write_csv(
                            csv_buf,
                            separator=separator,
                            include_header=False,
                            quote_style="never"
                        )
                        csv_bytes = csv_buf.getvalue()
                        csv_buf.close()
                        del csv_buf, chunk
                        gc.collect()
                        
                        # ── Append bytes to pre-existing blob client ──
                        if is_first_batch:
                            transform_blob_client_file.create_append_blob(
                                content_settings=CS2(content_type='text/plain')
                            )
                            print(f"Created append blob: {blob_name}")
                        
                        transform_blob_client_file.append_block(csv_bytes)
                        print(f"Appended {len(csv_bytes) / 1024:.2f} KB to blob {blob_name}")
                        del csv_bytes
                        
                        is_first_batch = False
                        offset += batch_size
                        if batch_rows < batch_size:
                            break
                        gc.collect()
                        track_memory_usage(f"After append_batch_to_azure_blob in transformation", force_gc=True)

                # Create file metadata for the completed file
                file_metadata = {
                    "file_id": unique_id,
                    "file_name": blob_name,
                    "blob_url": f"https://hptsapis.blob.core.windows.net/hptsapis/{blob_name}",
                    "container": "hptsapis",
                    "created_at": datetime.now().isoformat(),
                    "separator": separator,
                    "encoding": encoding,
                    "success": True,
                    "region": region,
                    "row_count": total_rows_processed,
                    "issue_key": issue_key,
                    "issue_type": issue_type,
                    "job_id": job_id
                }

                if len(transformations) == 1:
                    t = transformations[0]
                    change_summary = f"Transformed {t.get('source_column')} to {t.get('target_column') or t.get('new_column_name')} for {total_rows_processed} rows"
                else:
                    change_summary = f"Applied {len(transformations)} field transformations to {total_rows_processed} rows: {'; '.join(transformation_summary)}"

                # ── Close the reusable BlobServiceClient to release HTTP connections ──
                try:
                    blob_service_client.close()
                except Exception:
                    pass
                blob_service_client = None
                gc.collect()

            await notify_job_update(
                job_id,
                JobStatus.PROCESSING,
                f"Transformation complete - processed {total_rows_processed} total rows"
            )
            await asyncio.sleep(0)
            
        elif issue_type == 'Free Style':
            await notify_job_update(job_id, JobStatus.PROCESSING, "Starting free style processing")
            await asyncio.sleep(0)
            region = region.upper().replace('KP','')
            await notify_job_update(job_id, JobStatus.PROCESSING, f"Fetching sample data for region {region}")
            await asyncio.sleep(0)
            
            # Handle different source types for sample data collection
            if source_type.upper() == 'SQL':
                sql_query =  f"SELECT TOP {FREE_STYLE_SQL_SAMPLE_ROWS} * FROM {db_database}.epdm.{table_region.get(region)}"
                
                sample_data = await region_data_sql_db(
                    region=region,
                    sql_table_name=table_region.get(region),
                    provider_npi_column=provider_npi_column,
                    sql_query=sql_query,
                    db_name=db_name,
                    db_credentials=db_credentials,
                    return_format="polars"
                ) 
            else:
                # For file or link sources
                sample_data = await region_data_from_file(
                    file_path=file,
                    provider_npi_column=provider_npi_column,
                    num_rows_to_get=2000,
                    region=region,
                    identifier_column_region=identifier_column_region.get(region, ''),
                    notify_job_update_func=notify_job_update,
                    job_id=job_id,
                    return_format="polars"
                )
            
            all_columns = sample_data.columns
            selected_columns = [col for col in flattened_keys if col in sample_data.columns]
            
            # Ensure provider_npi_column is included in selected columns
            if provider_npi_column not in selected_columns and provider_npi_column in sample_data.columns:
                selected_columns.append(provider_npi_column)
            
            # Initialize LLM if not already done
            if llm is None:
                await init_llm()
            
            test_generation_free = GENERATE_TEST_FREE | llm
            optimized_sample_data = _collect_lazy_safe(
                _optimize_lazyframe_for_memory(
                    sample_data.lazy(),
                    select_columns=selected_columns,
                    filter_any_not_null_columns=selected_columns,
                    cast_utf8_columns=[provider_npi_column] if provider_npi_column in selected_columns else None,
                    use_categorical_for_utf8=True,
                ).unique()
            ).rechunk()
            sample_values_dict = optimized_sample_data.sample(n=1000, with_replacement=True).to_dicts()

            await notify_job_update(job_id, JobStatus.PROCESSING, "Generating custom test data")
            await asyncio.sleep(0)
            complete_test_data = await test_generation_free.ainvoke({
                "freescenario": jira_defect_text, 
                "sample_value": sample_values_dict, 
                "sel_columns": [col.strip() for col in selected_columns], 
                "provider_npi_column": provider_npi_column
            })

            await notify_job_update(job_id, JobStatus.PROCESSING, "Processing generated test data")
            await asyncio.sleep(0)
            parsed_json = extract_json(complete_test_data)
            if parsed_json:
                df_result = pl.DataFrame(parsed_json)
                remaining_columns = [col for col in all_columns if col not in df_result.columns]
                
                # Ensure provider_npi_column is included for merging
                if provider_npi_column not in remaining_columns:
                    remaining_columns.append(provider_npi_column)

                join_right_lazy = _optimize_lazyframe_for_memory(
                    sample_data.lazy(),
                    select_columns=remaining_columns,
                    cast_utf8_columns=[provider_npi_column],
                    preserve_utf8_columns=[provider_npi_column],
                    use_categorical_for_utf8=True,
                ).with_columns(pl.col(provider_npi_column).cast(pl.Utf8).alias(provider_npi_column))

                df_result_all = _collect_lazy_safe(
                    df_result.lazy()
                    .with_columns(pl.col(provider_npi_column).cast(pl.Utf8).alias(provider_npi_column))
                    .join(join_right_lazy, on=provider_npi_column, how='left')
                    .select(sample_data.columns)
                ).rechunk()
            else:
                df_result_all = pl.DataFrame()

            change_summary = generate_change_summary(df_result_all, provider_npi_column)    

            # Generate and save the file
            if source_type.upper() == 'SQL' and 'STAGE_Index' in df_result_all.columns:
                df_result_all = _drop_first_column_if_present(df_result_all)
                
            file_metadata = generate_and_save_file_to_azure_blob(
                data=df_result_all,
                region=region,
                file_name_prefix=f"Defect_testdata_{issue_key}",
                batch_size=10000,
                metadata={
                    "issue_key": issue_key,
                    "issue_type": issue_type,
                    "job_id": job_id
                }
            )
            
            # Append additional records if requested
            if record_scope.upper() == 'ALL':
                if source_type.upper() == 'SQL':
                    # Get list of provider NPIs to exclude
                    if provider_npi_column in df_result_all.columns:
                        provider_npis = (
                            df_result_all
                            .get_column(provider_npi_column)
                            .cast(pl.Utf8)
                            .drop_nulls()
                            .unique()
                            .to_list()
                        )
                        pvd_npi_sql = sql_pvdnpi_column_region.get(region, 'PVD_NPI')
                        
                        # Format the NPI list for SQL
                        provider_npis_str = '(' + ','.join([f"'{npi}'" for npi in provider_npis]) + ')'
                        additional_data_query = f"SELECT * FROM {db_database}.epdm.{table_region.get(region)} WHERE CAST({pvd_npi_sql} AS VARCHAR) NOT IN {provider_npis_str}"
                    else:
                        # If no provider NPIs available, use stage_index if possible
                        stage_index_str = '(0)'  # Default empty list
                        if 'STAGE_Index' in sample_data.columns:
                            stage_indices = sample_data.get_column('STAGE_Index').unique().to_list()
                            if stage_indices:
                                stage_index_str = '(' + ','.join(map(str, stage_indices)) + ')'
                                
                        additional_data_query = f"""
                            SELECT * FROM {db_database}.epdm.{table_region.get(region)} 
                            WHERE STAGE_{region}_ALL_IK NOT IN {stage_index_str}
                        """
                        
                    await notify_job_update(job_id, JobStatus.PROCESSING, "Appending additional data from query")
                    await asyncio.sleep(0)
                    
                    append_result = await query_region_and_append_to_azure_blob(
                        connection_string=global_config.AZURE_BLOB_STRING,
                        container_name="hptsapis",
                        blob_name=file_metadata["file_name"],
                        region=region,
                        sql_query=additional_data_query,
                        db_name=db_name,
                        db_credentials=db_credentials,
                        batch_size=5000,  # Reduced from 10000 to lower peak memory
                        separator=separator,
                        include_header=False,
                        log_progress=True,
                        notify_job_update_func=notify_job_update,
                        job_id=job_id,
                        track_memory_usage_func=track_memory_usage,
                        job_status_enum=JobStatus
                    )
                else:
                    # For file/link sources
                    await notify_job_update(job_id, JobStatus.PROCESSING, "Appending additional data from file")
                    await asyncio.sleep(0)
                    
                    append_result = await append_new_records_from_blob(
                        connection_string=global_config.AZURE_BLOB_STRING,
                        container_name="hptsapis",
                        blob_name=file_metadata["file_name"],
                        temp_blob_path=file,
                        df_result_all=df_result_all,
                        provider_npi_column=provider_npi_column,
                        separator=separator,
                        encoding=encoding,
                        batch_size=10000,
                        include_header=False,
                        log_progress=True,
                        notify_job_update_func=notify_job_update,
                        job_id=job_id
                    )
                    
            await notify_job_update(job_id, JobStatus.PROCESSING, "Free style processing complete")
            # Capture row count before df_result_all may be cleared by cleanup
            _df_result_all_row_count = len(df_result_all) if df_result_all is not None else 0
            await asyncio.sleep(0)

        if issue_type == 'Transformation':
            # For transformation, we already have total_rows_processed
            await notify_job_update(
                job_id, 
                JobStatus.PROCESSING, 
                f"File generated with {total_rows_processed} records",
                change_summary
            )
            await asyncio.sleep(0)
        else:
            # Use pre-captured row count (df_result_all may have been nulled to free memory)
            _row_count = _df_result_all_row_count if df_result_all is None else len(df_result_all)
            await notify_job_update(
                job_id, 
                JobStatus.PROCESSING, 
                f"File generated with {_row_count} records",
                change_summary
            )
            await asyncio.sleep(0)

        # Update job status to completed
        try:
    # Direct job store update to ensure completion is recorded
            #print(f"Change Summary: {change_summary}")
            job_store.update_one(
                {"job_id": job_id},
                {
                    "status": JobStatus.COMPLETED, 
                    "message": f"File generation completed successfully.",
                    "updated_at": datetime.now(),
                    "completed_at": datetime.now(),
                    "file_id": file_metadata["file_id"],
                    "file_name": file_metadata["file_name"],
                    "blob_url": file_metadata.get("blob_url"),
                    "container": file_metadata.get("container", "hptsapis"),
                    "file_path": f"/api/v3/hppdm/files/{file_metadata['file_id']}/download",
                    "row_count": total_rows_processed if issue_type == 'Transformation' else (
                        _df_result_all_row_count if df_result_all is None else len(df_result_all)
                    )
                }
            )
            logger.info(f"Job {job_id} marked as COMPLETED in job store")
        except Exception as job_update_error:
            logger.error(f"Failed to update job {job_id} to COMPLETED: {str(job_update_error)}")
                
        # Send final completion notification with file path
        await notify_job_update(
            job_id,
            JobStatus.COMPLETED,
            f"File generation completed successfully.",
            f"/api/v3/hppdm/files/{file_metadata['file_id']}/download",
            change_summary
        )
        await asyncio.sleep(0)
        print(f"Job completed successfully.")
        
        # Clean up memory after successful completion
        try:
            # Clean up large DataFrames and blob clients
            cleanup_request_memory(locals())
            
            # Force multiple garbage collection cycles
            for _ in range(5):
                gc.collect()
            track_memory_usage("Memory cleanup after successful completion", force_gc=True)
        except Exception as cleanup_error:
            print(f"Warning: Memory cleanup failed: {str(cleanup_error)}")
        
        # Perform global memory cleanup with thread safety
        try:
            if cleanup_lock.acquire(timeout=5.0):
                try:
                    global_memory_cleanup()
                    track_memory_usage("GLOBAL MEMORY CLEANUP", force_gc=True)
                finally:
                    cleanup_lock.release()
            else:
                memory_logger.warning("Could not acquire cleanup lock for successful completion")
                gc.collect()
        except Exception as e:
            memory_logger.warning(f"Thread-safe cleanup failed: {str(e)}")
            gc.collect()
            
    except Exception as e:
        error_message = str(e)
        
        # Generate user-friendly error message using LLM
        # user_friendly_error = await make_error_user_friendly_with_llm(
        #     error_message, 
        #     issue_key, 
        #     source_type
        # )
        
        print(f"Error in background processing: {error_message}")
        
        # Update job status to failed with user-friendly message
        job_store.update_one(
            {"job_id": job_id},
            {
                    "status": JobStatus.FAILED, 
                    "message": error_message,
                    "updated_at": datetime.now(),
                    "error": error_message  # Keep original error for debugging
            }
        )
        
        # Send failure notification with user-friendly message
        try:
            await notify_job_update(job_id, JobStatus.FAILED, error_message)
            await asyncio.sleep(0)
        except:
            pass  # If WebSocket notification fails during error handling, continue

        # Clean up memory after failure
        try:
            # Clean up large DataFrames and blob clients
            cleanup_request_memory(locals())
            track_memory_usage("Memory cleanup after failure", force_gc=True)
        except Exception as cleanup_error:
            print(f"Warning: Memory cleanup after failure failed: {str(cleanup_error)}")

        # Perform global memory cleanup even on failure with thread safety
        try:
            if cleanup_lock.acquire(timeout=5.0):
                try:
                    global_memory_cleanup()
                    track_memory_usage("GLOBAL MEMORY CLEANUP", force_gc=True)
                finally:
                    cleanup_lock.release()
            else:
                memory_logger.warning("Could not acquire cleanup lock for failure cleanup")
                gc.collect()
        except Exception as e:
            memory_logger.warning(f"Thread-safe cleanup after failure failed: {str(e)}")
            gc.collect()
        return

@gendata_router.post("/reqcomplex", response_model=JobResponseModel)
async def defect_extract_async(
    issue: str = Form(...),
    source_type: str = Form(...),
    record_scope: str = Form(...),
    file: UploadFile = File(None),
    sharepointlink: str = Form(None), 
    db_name: str = Form(None),
    background_tasks: BackgroundTasks = BackgroundTasks(),
    authorization: str = Header(None)
):
    """
    Start asynchronous Jira defect extraction with file upload to Azure Blob
    """
    start_time = time.time()

    
    print("Received request for issue reqcomplex:", issue.strip(), "Source type:", source_type, "Record scope:", record_scope, "DB Name:", db_name)

    track_memory_usage("Baseline memory at request start")
    print_memory_stats()
    try:
        issue_key = issue.strip()
        job_id = str(uuid.uuid4())
        job_record = {
            "job_id": job_id,
            "status": JobStatus.PENDING,
            "message": "Job created. Awaiting processing.",
            "issue_key": issue_key,
            "created_at": datetime.now(),
            "updated_at": datetime.now()
        }
        # 1. Immediate response: Job created
        job_store.insert_job(job_record)

        await notify_job_update(
            job_id,
            JobStatus.PENDING,
            "Job created. Awaiting processing."
        )
        await asyncio.sleep(0)

        status_url = f"/api/v3/hppdm/reqcomplex/status/{job_id}"

        # Prepare parameters for background processing
        blob_name = None
        if source_type.lower() == "file" and file is not None:
            print(f"File processing")
            db_name = None
            blob_name = f"HPPDM_TESTDATA/TEMP/temp_{issue_key}_{job_id}_{file.filename}"
        # Upload to Azure Blob Storage immediately (while file is open)
            # Upload to Azure Blob Storage immediately (while file is open)
            upload_success = await upload_to_azureblob(
                job_id=job_id,
                blob_name=blob_name,
                file=file,
                job_store=job_store,
                notify_job_update_func=notify_job_update
            )
            
            # Check if upload was successful
            if not upload_success:
                # Return early with failure response - the upload_to_azureblob function
                # has already updated the job status to FAILED
                return JobResponseModel(
                    job_id=job_id,
                    status=JobStatus.FAILED,
                    issue_key=issue_key,
                    message="File upload failed. Check job status for details.",
                    job_status=status_url
                )
        elif source_type.lower() == "link" and sharepointlink:
            blob_name = f"HPPDM_TESTDATA/TEMP/temp_{issue_key}_{job_id}_sharepointfile.txt"
            print(blob_name)
            db_name = None  # No DB name needed for SharePoint link
        
        elif source_type.lower() == "sql" and db_name is not None:
            blob_name = None  # No file needed for SQL source 
            print('DB NAME PROVIDED:', db_name)  
        else:
            print('Invalid parameters provided')
            raise HTTPException(
                status_code=400,
                detail="Invalid parameters: For 'file' source_type, a file must be uploaded. For 'link', a SharePoint link must be provided. For 'sql', a db_name must be specified."
            )    

           

        # Schedule all heavy work as background tasks
        print("Received request for issue:", issue.strip(), "Source type:", source_type, "Record scope:", record_scope, "DB Name:", db_name)

        background_tasks.add_task(
            defect_extract_background,
            job_id=job_id,
            issue_key=issue_key,
            sharepointlink=sharepointlink,
            source_type=source_type,
            record_scope=record_scope,
            blob_name=blob_name,
            db_name=db_name
            )
        
        #Add cleanup task to run after main processing completes
        background_tasks.add_task(
            cleanup_after_request_completion,
            job_id=job_id,
            issue_key=issue_key
        )

        # Return immediately so client gets instant feedback
        return JobResponseModel(
            job_id=job_id,
            status=JobStatus.PENDING,
            issue_key=issue_key,
            message="Job created. Awaiting processing.",
            job_status=status_url
        )

    except Exception as e:
        error_msg = f"[ERROR] Failed : {str(e)}"
        print(f"[ERROR] Failed : {str(e)}")
        print(traceback.format_exc())
        job_store.update_one(
                    {"job_id": job_id},
                    {"status": JobStatus.FAILED, 
                    "message": error_msg, 
                    "updated_at": datetime.now(),
                    "error": str(e)}
                )
        await notify_job_update(
                    job_id,
                    JobStatus.FAILED,
                    error_msg
                )
        await asyncio.sleep(0)
        raise HTTPException(
            status_code=500,
            detail=f"Failed: {str(e)}"
        )
        

# Helper function for background processing
async def defect_extract_background(
    job_id: str,
    issue_key: str,
    blob_name: str,
    sharepointlink: str,
    source_type: str,
    record_scope: str,
    db_name: str,
):
    try:
        # SharePoint download (if present)
        if source_type.lower() == "link" and sharepointlink:
            try:
                print(f"defect_extract Starting SharePoint download to blob_name {blob_name}")
                job_store.update_one(
                    
                    {"job_id": job_id},
                    {"status": JobStatus.PROCESSING, 
                     "message": f"Downloading file from SharePoint link"}
                )
                await notify_job_update(
                    job_id,
                    JobStatus.PROCESSING,
                    "Downloading file from SharePoint link"
                )
                await asyncio.sleep(0)
                await downloader.download_file_from_sharepoint(
                    sharepoint_link=sharepointlink,
                    blob_name=blob_name,
                    azure_connection_string=global_config.AZURE_BLOB_STRING
                )
                await notify_job_update(
                    job_id,
                    JobStatus.PROCESSING,
                    "SharePoint file uploaded to Azure Blob"
                )
                await asyncio.sleep(0)
            except Exception as e:
                error_message = str(e)
                
                # Generate user-friendly error message using LLM
                user_friendly_error = await make_error_user_friendly_with_llm(
                    error_message, 
                    issue_key, 
                    "SharePoint",
                    llm
                )
                
                # Update job status to Failed for SharePoint link errors
                job_store.update_one(
                    {"job_id": job_id},
                    {"status": JobStatus.FAILED, 
                    "message": user_friendly_error, 
                    "updated_at": datetime.now(),
                    "error": error_message}
                )
                await notify_job_update(
                    job_id,
                    JobStatus.FAILED,
                    user_friendly_error
                )
                
                # Clean up memory after SharePoint failure
                try:
                    gc.collect()
                    track_memory_usage("Memory cleanup after SharePoint failure", force_gc=True)
                except Exception as cleanup_error:
                    print(f"Warning: Memory cleanup after SharePoint failure failed: {str(cleanup_error)}")
                
                return  # Exit early, don't proceed with further processing

        # SQL source (just status update)
        if source_type.upper() == "SQL" and db_name:
            print(f" process_defect_extraction {db_name}")
            await notify_job_update(
                job_id,
                JobStatus.PROCESSING,
                f"Processing with SQL data source {db_name}"
            )
            await asyncio.sleep(0)

        # Start main processing
        await process_defect_extraction(
            job_id=job_id,
            issue_key=issue_key,
            file=blob_name,
            source_type=source_type,
            record_scope=record_scope,
            db_name=db_name
        )

    except Exception as e:
        print(f"[ERROR] Background defect extraction failed: {str(e)}")
        try:
            await notify_job_update(
                job_id,
                JobStatus.FAILED,
                f"Failed in background processing: {str(e)}"
            )
            await asyncio.sleep(0)
        except:
            pass
        
        # Clean up memory after background task failure
        try:
            gc.collect()
            track_memory_usage("Memory cleanup after background task failure", force_gc=True)
        except Exception as cleanup_error:
            print(f"Warning: Memory cleanup after background task failure failed: {str(cleanup_error)}")
    finally:
        # Final memory cleanup regardless of success or failure
        try:
            gc.collect()
            track_memory_usage("Final memory cleanup for background task", force_gc=True)
        except Exception as cleanup_error:
            print(f"Warning: Final memory cleanup failed: {str(cleanup_error)}")

@gendata_router.get("/reqcomplex/status/{job_id}", response_model=JobResponseModel)
def check_job_status(job_id: str):
    """
    Check the status of a defect extraction job
    """
    try:
        # Find job in database
        logger.info("[check_job_status] Looking up job_id=%s", job_id)
        job = job_store.find_one({"job_id": job_id})
        logger.info("[check_job_status] job_store lookup result for %s: %s", job_id, "found" if job else "NOT FOUND")
        
        if not job:
            logger.warning("[check_job_status] Job '%s' not found in blob store. It may have expired, never been created, or a blob store error occurred.", job_id)
            raise HTTPException(
                status_code=404,
                detail=f"Job with ID '{job_id}' not found. The job may have expired, the ID may be incorrect, or a storage error occurred. Check server logs for details."
            )
        
        # Prepare response based on job status
        response = JobResponseModel(
            job_id=job_id,
            status=JobStatus(job["status"]),
            issue_key=job.get("issue_key", ""),
            message=job.get("message", f"Job is {job['status']}"),
            job_status=f"/api/v3/hppdm/reqcomplex/status/{job_id}" 
        )
        
        # If job is completed, include file download path
        if job.get("status") == JobStatus.COMPLETED:
            # Use stored file_path directly if available
            if job.get("file_path"):
                response.file_path = job.get("file_path")
            # Fallback to constructing it from file_id if needed
            elif job.get("file_id"):
                response.file_path = f"/api/v3/hppdm/files/{job['file_id']}/download"
                
            # response.message = "File is ready for download"
            if not response.message or response.message == f"Job is {job['status']}":
                response.message = "File is ready for download *******************************"
        
        # If job failed, include error message
        if job.get("status") == JobStatus.FAILED and job.get("error"):
            response.message = f"Job failed: {job['error']}"
        
        return response
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error checking job status: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to check job status: {str(e)}"
        )

@gendata_router.get("/status/{job_id}")
async def get_job_status(job_id: str):
    """
    Get job status and download link after completion.
    """
    job = job_store.find_one({"job_id": job_id})
    
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    
    status = job.get("status", "unknown")
    
    # Return download URL if completed
    if status == "COMPLETED":
        file_id = job.get("file_id")
        if file_id:
            download_url = f"/api/v3/hppdm/files/{file_id}/download"
            return {
                "job_id": job_id,
                "status": status,
                "message": job.get("message", ""),
                "download_url": download_url,
                "file_id": file_id,
                "filename": job.get("filename", ""),
                "row_count": job.get("row_count", 0),
                "completed_at": job.get("completed_at"),
            }
    
    # Return status update for in-progress/failed
    return {
        "job_id": job_id,
        "status": status,
        "message": job.get("message", ""),
        "updated_at": job.get("updated_at"),
    }
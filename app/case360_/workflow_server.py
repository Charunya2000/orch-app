import json
import requests
import os
import asyncio
import re
import time
import traceback
import xmltodict
import httpx

import threading
from contextlib import contextmanager

# Use thread-local storage for Oracle connections
_thread_local = threading.local()
_pool_lock = threading.Lock()

from mcp.server.fastmcp import FastMCP
#from azure.core.exceptions import ResourceNotFoundError
#from azure.storage.blob import BlobServiceClient
from typing import List, Dict, Any
from requests.auth import _basic_auth_str

import sys
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging

# Configure logging to write to both stderr and a dedicated file
log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "app", "log")
os.makedirs(log_dir, exist_ok=True)
log_file = os.path.join(log_dir, "mcp_premium_subprocess.log")

# Create formatters and handlers
formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")

# File handler - append mode with UTF-8 encoding
file_handler = logging.FileHandler(log_file, mode='a', encoding='utf-8')
file_handler.setLevel(logging.INFO)
file_handler.setFormatter(formatter)

# Stream handler for stderr
stream_handler = logging.StreamHandler(sys.stderr)
stream_handler.setLevel(logging.INFO)
stream_handler.setFormatter(formatter)

# Configure root logger
logger = logging.getLogger()
logger.setLevel(logging.INFO)
logger.addHandler(file_handler)
logger.addHandler(stream_handler)

logging.info("="*70)
logging.info(f"[WORKFLOW_SERVER] MCP subprocess started, logging to {log_file}")
logging.info("="*70)

try:
    import oracledb
except ImportError as e:
    logging.info(f"oracledb module not found: {e}")
    logging.info("Please ensure that the oracledb package is installed.")
# Oracle client initialization for both local and Docker environments
try:
    # Check if running in Docker container
    if os.path.exists('/opt/oracle/instantclient'):
        # Docker environment
        instant_client_path = '/opt/oracle/instantclient'
    else:
        # Local environment
        instant_client_path = os.path.expanduser(r"C:\Users\Y768745\oracle\instantclient_23_9")
        
    # # Only initialize if the path exists
    if os.path.exists(instant_client_path):
        oracledb.init_oracle_client(lib_dir=instant_client_path)
        logging.info("Oracle client initialized successfully")
    else:
        logging.info(f"Warning: Oracle client path not found")
        logging.info("Assuming Oracle client is already initialized in the environment")
        
except Exception as e:
    logging.info(f"Error initializing Oracle Client: {e}")
    logging.info("Continuing without explicit Oracle client initialization")

from app.config import Config
global_config = Config()

# MongoDB helper function to retrieve SQL queries
def get_sql_query_from_mongodb(query_name: str) -> str:
    """Retrieve SQL query from MongoDB collection."""
    from pymongo import MongoClient
    
    try:
        mongodb_uri = global_config.AZURE_COSMOS_STRING
        db_name = global_config.MONGODB_DB_NAME
        collection_name = global_config.MONGODB_COLLECTION_NAME
        
        client = MongoClient(mongodb_uri, serverSelectionTimeoutMS=5000)
        db = client[db_name]
        collection = db[collection_name]
        
        doc = collection.find_one({"name": query_name})
        client.close()
        
        if doc and "query" in doc:
            logging.info(f"Retrieved {query_name} from MongoDB")
            return doc["query"]
        else:
            logging.error(f"Query {query_name} not found in MongoDB")
            raise ValueError(f"Query {query_name} not found in MongoDB")
    except Exception as e:
        logging.error(f"Error retrieving {query_name} from MongoDB: {e}")
        raise

mcp= FastMCP("eligibility")

requested_data_env = (os.environ.get("DATA_ENV") or "").strip().lower()
current_env = (getattr(global_config, "ENV", "") or "").strip().lower()
allow_perf_data_env = requested_data_env == "perf" and current_env == "dev"

if requested_data_env == "perf" and not allow_perf_data_env:
    logging.info("[CASE360] DATA_ENV=perf ignored because ENV=%s. Default data source keys will be used.", current_env or "unknown")

if allow_perf_data_env:
    oracle_username = global_config.ORACLE_USER_PERF or global_config.ORACLE_USER
    oracle_password = global_config.ORACLE_PASS_PERF or global_config.ORACLE_PASS
    oracle_hostname = global_config.HOSTNAME_PERF or global_config.HOSTNAME
    oracle_servicename = global_config.SERVICENAME_PERF or global_config.SERVICENAME

    db_oracle_username = global_config.ORMB_DB_USER_PERF or global_config.ORMB_DB_USER
    db_oracle_password = global_config.ORMB_DB_PASSWORD_PERF or global_config.ORMB_DB_PASSWORD
    ormb_hostname = global_config.ORMB_HOSTNAME_PERF or global_config.ORMB_HOSTNAME
    ormb_servicename = global_config.ORMB_SERVICENAME_PERF or global_config.ORMB_SERVICENAME

    di_username_default = global_config.DI_USER_PERF or global_config.DI_USER
    di_password_default = global_config.DI_PASS_PERF or global_config.DI_PASS
    di_api_url_default = global_config.DI_API_URL_PERF or global_config.DI_API_URL
    di_envlbl = global_config.ENVLBL_PERF or global_config.ENVLBL

    ormb_mqv_basicurl = global_config.ORMB_MQV_BASICURL_PERF or global_config.ORMB_MQV_BASICURL
    logging.info("[CASE360] DATA_ENV=perf enabled in ENV=dev. Using PERF data source keys with default fallback.")
else:
    oracle_username = global_config.ORACLE_USER
    oracle_password = global_config.ORACLE_PASS
    oracle_hostname = global_config.HOSTNAME
    oracle_servicename = global_config.SERVICENAME

    db_oracle_username = global_config.ORMB_DB_USER
    db_oracle_password = global_config.ORMB_DB_PASSWORD
    ormb_hostname = global_config.ORMB_HOSTNAME
    ormb_servicename = global_config.ORMB_SERVICENAME

    di_username_default = global_config.DI_USER
    di_password_default = global_config.DI_PASS
    di_api_url_default = global_config.DI_API_URL
    di_envlbl = global_config.ENVLBL

    ormb_mqv_basicurl = global_config.ORMB_MQV_BASICURL

    ods_username = global_config.ODS_USER
    ods_password = global_config.ODS_PASSWORD
    ods_hostname = global_config. ODS_HOSTNAME
    ods_servicename = global_config.ODS_SERVICENAME

    logging.info("[CASE360] DATA_ENV default routing enabled.")


def get_ods_connection():
    """Get or create a thread-local ODS connection, reconnecting if the session is stale."""
    conn = getattr(_thread_local, 'ods_connection', None)
    if conn is not None:
        try:
            # Lightweight ping: execute a no-op to confirm the session is alive.
            conn.ping()
        except Exception:
            logging.warning("ODS connection is stale — reconnecting.")
            try:
                conn.close()
            except Exception:
                pass
            _thread_local.ods_connection = None
            conn = None

    if conn is None:
        try:
            ods_dsn = f"(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST={ods_hostname})(PORT=1521))(CONNECT_DATA=(SERVICE_NAME={ods_servicename})))"
            _thread_local.ods_connection = oracledb.connect(
                user=ods_username,
                password=ods_password,
                dsn=ods_dsn
            )
            logging.info("Created new Oracle ODS connection.")
            conn = _thread_local.ods_connection
        except Exception as e:
            logging.error(f"Failed to create Oracle ODS connection: {e}")
            raise

    return conn

def get_oracle_connection():
    """Get or create a thread-local DataHub Oracle connection."""
    # Check if this thread already has a connection
    if not hasattr(_thread_local, 'connection') or _thread_local.connection is None:
        try:
            hostname = oracle_hostname
            servicename = oracle_servicename
            oracle_dsn_ = f"(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST={hostname})(PORT=1521))(CONNECT_DATA=(SERVICE_NAME={servicename})))"
            
            _thread_local.connection = oracledb.connect(
                user=oracle_username,
                password=oracle_password,
                dsn=oracle_dsn_
            )
            logging.info(f"Created new Oracle DataHub connection.")
        except Exception as e:
            logging.error(f"Failed to create Oracle DataHub connection: {e}")
            raise
    
    return _thread_local.connection

def close_oracle_connection():
    """Close thread-local Oracle DataHub connection."""
    if hasattr(_thread_local, 'connection') and _thread_local.connection is not None:
        try:
            _thread_local.connection.close()
            _thread_local.connection = None
            logging.info(f"Closed Oracle DataHub connection.")
        except Exception as e:
            logging.error(f"Error closing Oracle DataHub connection: {e}")


def get_current_balance_connection():
    """Get or create a thread-local Oracle connection for ORMB DB."""
    if not hasattr(_thread_local, 'cb_connection') or _thread_local.cb_connection is None:
        try:
            cb_hostname = ormb_hostname
            cb_servicename = ormb_servicename
            cb_dsn = f"(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST={cb_hostname})(PORT=1521))(CONNECT_DATA=(SERVICE_NAME={cb_servicename})))"
            
            _thread_local.cb_connection = oracledb.connect(
                user=db_oracle_username,
                password=db_oracle_password,
                dsn=cb_dsn
            )
            logging.info("Created new ORMB DB connection.")
        except Exception as e:
            logging.error(f"Failed to create ORMB DB connection: {e}")
            raise

    return _thread_local.cb_connection

def _json_safe_row(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in row.items():
        if hasattr(v, "isoformat"):  # date/datetime
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


DB_CALL_TIMEOUT_MS = 120000


def _binds_for_log(binds: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for key, value in binds.items():
        if isinstance(value, (list, tuple, set)):
            out[key] = list(value)
        else:
            out[key] = value
    return out


def run_sql_with_binds(background_id: str, sql_name: str, binds: Dict[str, Any]) -> List[Dict[str, Any]]:
    started_at = time.perf_counter()
    try:
        sql_text = get_sql_query_from_mongodb(sql_name)
        conn = get_ods_connection()
        conn.callTimeout = DB_CALL_TIMEOUT_MS
        logging.info(
            "[EPDS] Executing %s with background_id=%s binds=%s timeout_ms=%s",
            sql_name,
            background_id,
            _binds_for_log(binds),
            DB_CALL_TIMEOUT_MS,
        )
        with conn.cursor() as cursor:
            cursor.execute(sql_text, binds)
            columns = [col[0] for col in cursor.description]
            rows = cursor.fetchall()
            result = [_json_safe_row(dict(zip(columns, row))) for row in rows]
            elapsed_ms = round((time.perf_counter() - started_at) * 1000, 2)
            logging.info("[EPDS] %s with background_id=%s returned %s rows in %s ms", sql_name, background_id, len(result), elapsed_ms)
            return result
    except Exception as e:
        elapsed_ms = round((time.perf_counter() - started_at) * 1000, 2)
        logging.error(
            "[EPDS] %s failed with background_id=%s binds=%s timeout_ms=%s elapsed_ms=%s error=%s",
            sql_name,
            background_id,
            _binds_for_log(binds),
            DB_CALL_TIMEOUT_MS,
            elapsed_ms,
            str(e),
            exc_info=True,
        )
        # Invalidate the thread-local connection so the next call reconnects.
        try:
            if hasattr(_thread_local, 'ods_connection') and _thread_local.ods_connection is not None:
                _thread_local.ods_connection.close()
        except Exception:
            pass
        _thread_local.ods_connection = None
        return []

@mcp.tool()
async def epds_base_data(
    background_id: str = "",
    exchange_subscriber_id: str = "",
    policy_id: str = "",
    exchange: str = "",
    coverage_year: str = "",
    start_file_receive_date: str = "",
    end_file_receive_date: str = "",
    file_types: str = "",
) -> List[Dict[str, Any]]:
    binds = {        
        "p_exchange_subscriber_id": exchange_subscriber_id or None,
        "p_exchange_policy_id": policy_id or None,
        "p_region_code": exchange or None,
        "p_coverage_year": coverage_year or None,
        "p_file_received_start_date": start_file_receive_date or None,
        "p_file_received_end_date": end_file_receive_date or None,     
        "p_file_types": file_types or None,
    }
    return await asyncio.to_thread(run_sql_with_binds, background_id, "EPDS_BASE_QUERY", binds)

@mcp.tool()
async def epds_demographics_data(
    background_id: str = "",
    exchange_subscriber_id: str = "",
    policy_id: str = "",
    exchange: str = "",
    coverage_year: str = "",
    start_file_receive_date: str = "",
    end_file_receive_date: str = "",
    file_types: str = "",
) -> List[Dict[str, Any]]:
    binds = {        
        "p_exchange_subscriber_id": exchange_subscriber_id or None,
        "p_exchange_policy_id": policy_id or None,
        "p_region_code": exchange or None,
        "p_coverage_year": coverage_year or None,
        "p_file_received_start_date": start_file_receive_date or None,
        "p_file_received_end_date": end_file_receive_date or None,     
        "p_file_types": file_types or None,
    }
    return await asyncio.to_thread(run_sql_with_binds, background_id, "EPDS_DEMOGRAPHICS_QUERY", binds)

@mcp.tool()
async def epds_financial_data(
    background_id: str = "",
    exchange_subscriber_id: str = "",
    policy_id: str = "",
    exchange: str = "",
    coverage_year: str = "",
    start_file_receive_date: str = "",
    end_file_receive_date: str = "",
    file_types: str = "",
) -> List[Dict[str, Any]]:
    binds = {       
        "p_exchange_subscriber_id": exchange_subscriber_id or None,
        "p_exchange_policy_id": policy_id or None,
        "p_region_code": exchange or None,
        "p_coverage_year": coverage_year or None,
        "p_file_received_start_date": start_file_receive_date or None,
        "p_file_received_end_date": end_file_receive_date or None,     
        "p_file_types": file_types or None,
    }
    return await asyncio.to_thread(run_sql_with_binds, background_id, "EPDS_FINANCIAL_QUERY", binds)

@mcp.tool()
async def epds_find_mrn_data(
    background_id: str = "",
    exchange_subscriber_id: str = "",
    policy_id: str = "",      
) -> List[Dict[str, Any]]:
    """
    Retrieve find MRN data with cached connection.
    
    Args:
        exchange_subscriber_id (str): Exchange subscriber ID
        policy_id (str): Policy ID
    Returns:
        List[Dict[str, Any]]: Find MRN data rows from Oracle
    """
    try:
        EPDS_FIND_MRN_QUERY = get_sql_query_from_mongodb("EPDS_FIND_MRN_QUERY")
    except Exception as e:
        logging.error(f"background_id={background_id} Failed to load EPDS_FIND_MRN_QUERY: {e}", exc_info=True)
        return []

    def run_query_blocking(exchange_subscriber_id: str, policy_id: str) -> List[Dict[str, Any]]:
            try:
                conn = get_oracle_connection()
                logging.info(f"Retrieved EPDS_FIND_MRN_QUERY from MongoDB for find mrn query")

                bind_values = {
                    "p_exchange_subscriber_id": exchange_subscriber_id or None,
                    "p_exchange_policy_id": policy_id or None,
                }
                query_bind_names = {
                    m.group(1)
                    for m in re.finditer(r":([A-Za-z_][A-Za-z0-9_]*)", EPDS_FIND_MRN_QUERY or "")
                }
                bind_values = {k: v for k, v in bind_values.items() if k in query_bind_names}
                
                with conn.cursor() as cursor:
                    cursor.execute(EPDS_FIND_MRN_QUERY, bind_values)
                    columns = [col[0] for col in cursor.description]
                    rows = cursor.fetchall()
                    result = []
                    for row in rows:
                        row_dict = {}
                        for col, val in zip(columns, row):
                            if hasattr(val, "isoformat"):
                                val = val.isoformat()
                            row_dict[col] = val
                        result.append(row_dict)
                    logging.info(f"background_id={background_id} Find MRN query returned {len(result)} rows")
                    return result
            except Exception as e:
                logging.error(f"background_id={background_id} Error running SQL for find mrn query: {e}", exc_info=True)
                return []
    
    try:
        # Run the blocking query in a background thread
        results = await asyncio.to_thread(run_query_blocking, exchange_subscriber_id, policy_id)
        logging.info(f"background_id={background_id} Successfully queried find mrn data from ORMB DB...")
        return results
    except Exception as e:
        logging.error(f"background_id={background_id} Unexpected error in epds_find_mrn_data: {e}", exc_info=True)
        return []

@mcp.tool()
async def eligibility_data(rmrn: str):
    '''
    Retrieve eligibility and plan data.

    Inputs: rmrn
    ''' 

    ELGB_QUERY = get_sql_query_from_mongodb("ELGB_QUERY")

    hostname = oracle_hostname
    servicename = oracle_servicename

    logging.info("="*70)
    logging.info(f"[ELGB_QUERY] Starting eligibility data query")
    logging.info("="*70)

    def run_query_blocking(rmrn: str) -> List[Dict[str, Any]]:
        try:
            logging.info(f"[ELGB_QUERY] Retrieved ELGB_QUERY from MongoDB")
            oracle_dsn_ = f"(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST={hostname})(PORT=1521))(CONNECT_DATA=(SERVICE_NAME={servicename})))"
            logging.info(f"[ELGB_QUERY] Connecting to Oracle TapMem DB at {hostname}/{servicename}")
            
            with oracledb.connect(user=oracle_username, password=oracle_password, dsn=oracle_dsn_) as conn:
                logging.info(f"[ELGB_QUERY] Oracle Connection Version: {conn.version}")
                
                with conn.cursor() as cursor:
                    logging.info(f"[ELGB_QUERY] Executing query")
                    cursor.execute(ELGB_QUERY, {"rmrn": rmrn})
                    
                    logging.info(f"[ELGB_QUERY] Query executed, fetching columns...")
                    columns = [col[0] for col in cursor.description]
                    logging.info(f"[ELGB_QUERY] Columns: {len(columns)}")
                    
                    logging.info(f"[ELGB_QUERY] Fetching rows...")
                    rows = cursor.fetchall()
                    logging.info(f"[ELGB_QUERY] Rows fetched: {len(rows)}")
                    
                    logging.info(f"[ELGB_QUERY] Converting to dict...")
                    results = [dict(zip(columns, row)) for row in rows]
                    
                    logging.info(f"[ELGB_QUERY] ✓ Query returned {len(results)} rows")
                    
                    if results:
                        # Log unique subgroup IDs found
                        subgroup_ids = set()
                        plan_group_ids = set()
                        for r in results:
                            sg = r.get("ELIGIBILITY_SUBGROUP_ID")
                            pg = r.get("PLAN_GROUP_ID")
                            if sg:
                                subgroup_ids.add(str(sg))
                            if pg:
                                plan_group_ids.add(str(pg))
                        
                        logging.info(f"[ELGB_QUERY] Unique PLAN_GROUP_IDs: {sorted(plan_group_ids)}")
                        logging.info(f"[ELGB_QUERY] Unique ELIGIBILITY_SUBGROUP_IDs: {sorted(subgroup_ids)}")
                        
                        # Log first row keys
                        logging.info(f"[ELGB_QUERY] First row keys: {list(results[0].keys())}")
                    else:
                        logging.warning(f"[ELGB_QUERY] ⚠️ NO ROWS RETURNED")
                    
                    logging.info("="*70)
                    return results
                    
        except Exception as e:
            logging.error(f"[ELGB_QUERY] ❌ QUERY FAILED with exception: {e}", exc_info=True)
            logging.error(f"[ELGB_QUERY] Parameters: hostname={hostname}, service={servicename}")
            logging.info("="*70)
            return []

    # loop = asyncio.get_running_loop()
    results = run_query_blocking(rmrn)
    return results



@mcp.tool()
async def billing_data(mrn, region, toDate, fromDate):
    '''
    Retrieve billing data for member using external API that returns XML.

    Inputs: mrn, region, fromDate, toDate
    '''
    logging.info("Starting billing_data server...")

    di_username = di_username_default
    di_password = di_password_default
    api_url = di_api_url_default

    # Payload to send in POST request
    payload = {
        "subscriberIDType": region,
        "subscriberID": mrn,
        "summaryvsDetailFlag": global_config.DI_SUMMARYVSDETAILFLG,
        "paymentTenderDetailFlag": global_config.DI_PYMTTNDRDTLFLG,
        "membershipActivityDetailFlag": global_config.DI_MEMBERSHIPACTIVITYDTLFLG,
        "adjustmentDetailFlag": global_config.DI_ADJDTLFLG,
        "vwCoveragePeriodvsInvoicePeriods": global_config.DI_VWCOVPERIODVSINVPERIODS,
        "dateFrom": fromDate,
        "dateTo": toDate
    }

    headers = {
        "Authorization": _basic_auth_str(di_username, di_password),
        "Content-Type": global_config.DI_CONTENT_TYPE,
        "requestorTransactionId": global_config.DI_REQUESTORTRANSACTIONID,
        "requestingApplicationIdType": global_config.DI_REQUESTINGAPPLICATIONIDTYPE,
        "requestingApplicationId": global_config.DI_REQUESTINGAPPLICATIONID,
        "requestingApplicationName": global_config.DI_REQUESTINGAPPLICATIONNAME,
        "environmentCode": global_config.DI_ENVCODE,
        "esb-envlbl": di_envlbl
    }


    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            # Make the API call with basic auth and JSON payload
            response = await client.post(
                api_url,
                headers=headers,
                json=payload
            )

            if response.status_code != 200:
                return f"API call failed. Status: {response.status_code} - {response.text}"

            if not response.text.strip():
                return f"No billing data found for MRN"

            try:
                # data_dict = xmltodict.parse(response.text)
                logging.info("Workflow Server sending billing Data to _billing.py...")
                return json.dumps(response.json())
            except Exception as e:
                traceback.print_exc()
                return f"Error parsing XML: {str(e)}"

    except httpx.RequestError as e:
        traceback.print_exc()
        return f"Network or API error: {str(e)}"

    


@mcp.tool()
async def invoice_data(rmrn: str):
    '''
    Retrieve member invoice data.

    Inputs: rmrn
    ''' 

    INV_QUERY = get_sql_query_from_mongodb("INV_QUERY")

    def run_query_blocking(rmrn: str) -> List[Dict[str, Any]]:
        try:
            conn = get_oracle_connection()
            logging.info(f"Retrieved INV_QUERY from MongoDB, executing on Oracle connection")
            
            with conn.cursor() as cursor:
                cursor.execute(INV_QUERY, {"rmrn": rmrn})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                result = [dict(zip(columns, row)) for row in rows]
                logging.info(f"Invoice query returned {len(result)} rows")
                return result
        except Exception as e:
            logging.error(f"Invoice query error: {e}", exc_info=True)
            return []

    results = await asyncio.to_thread(run_query_blocking, rmrn)
    return results


@mcp.tool()
async def pymnt_adj_data(rmrn: str):
    '''Retrieve member payments/adj data with cached connection.'''
    PAYMNT_ADJ_QUERY = get_sql_query_from_mongodb("PAYMNT_ADJ_QUERY")

    def run_query_blocking(rmrn: str) -> List[Dict[str, Any]]:
        try:
            conn = get_oracle_connection()
            with conn.cursor() as cursor:
                logging.info(f"Retrieved PAYMNT_ADJ_QUERY from MongoDB, executing on Oracle connection")
                cursor.execute(PAYMNT_ADJ_QUERY, {"rmrn": rmrn})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                result = [dict(zip(columns, row)) for row in rows]
                logging.info(f"Payment/Adjustment query returned {len(result)} rows")
                return result
        except Exception as e:
            logging.error(f"Payment/Adjustment query error: {e}", exc_info=True)
            return []

    results = await asyncio.to_thread(run_query_blocking, rmrn)
    return results


@mcp.tool()
async def adj_data(rmrn: str):
    '''Retrieve adjustment data with cached connection.'''
    ADJ_QUERY = get_sql_query_from_mongodb("ADJ_QUERY")

    def run_query_blocking(rmrn: str) -> List[Dict[str, Any]]:
        try:
            conn = get_oracle_connection()
            with conn.cursor() as cursor:
                logging.info(f"Retrieved ADJ_QUERY from MongoDB, executing on Oracle connection")
                cursor.execute(ADJ_QUERY, {"rmrn": rmrn})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                result = [dict(zip(columns, row)) for row in rows]
                logging.info(f"Adjustment query returned {len(result)} rows")
                return result
        except Exception as e:
            logging.error(f"Adjustment query error: {e}", exc_info=True)
            return []

    results = await asyncio.to_thread(run_query_blocking, rmrn)
    return results


@mcp.tool()
async def invoice_data_indoff(rmrn: str):
    '''
    Retrieve member invoice data.

    Inputs: rmrn
    ''' 

    INV_QUERY_INDOFF = get_sql_query_from_mongodb("INV_QUERY_INDOFF")

    def run_query_blocking(rmrn: str) -> List[Dict[str, Any]]:
        try:
            conn = get_oracle_connection()
            logging.info(f"Retrieved INV_QUERY_INDOFF from MongoDB for thread {threading.current_thread().name}")
            
            with conn.cursor() as cursor:
                cursor.execute(INV_QUERY_INDOFF, {"rmrn": rmrn})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                result = [dict(zip(columns, row)) for row in rows]
                logging.info(f"Invoice query returned {len(result)} rows")
                return result
        except Exception as e:
            logging.error(f"Invoice query error: {e}", exc_info=True)
            return []

    results = await asyncio.to_thread(run_query_blocking, rmrn)
    return results


@mcp.tool()
async def pymnt_adj_data_indoff(rmrn: str):
    '''Retrieve member payments/adj data with cached connection.'''
    PAYMNT_ADJ_QUERY_INDOFF = get_sql_query_from_mongodb("PAYMNT_ADJ_QUERY_INDOFF")

    def run_query_blocking(rmrn: str) -> List[Dict[str, Any]]:
        try:
            conn = get_oracle_connection()
            with conn.cursor() as cursor:
                logging.info(f"Retrieved PAYMNT_ADJ_QUERY_INDOFF from MongoDB, executing on Oracle connection")
                cursor.execute(PAYMNT_ADJ_QUERY_INDOFF, {"rmrn": rmrn})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                result = [dict(zip(columns, row)) for row in rows]
                logging.info(f"Payment/Adjustment query returned {len(result)} rows")
                return result
        except Exception as e:
            logging.error(f"Payment/Adjustment query error: {e}", exc_info=True)
            return []

    results = await asyncio.to_thread(run_query_blocking, rmrn)
    return results


@mcp.tool()
async def adj_data_indoff(rmrn: str):
    '''Retrieve adjustment data with cached connection.'''
    ADJ_QUERY_INDOFF = get_sql_query_from_mongodb("ADJ_QUERY_INDOFF")

    def run_query_blocking(rmrn: str) -> List[Dict[str, Any]]:
        try:
            conn = get_oracle_connection()
            with conn.cursor() as cursor:
                logging.info(f"Retrieved ADJ_QUERY_INDOFF from MongoDB, executing on Oracle connection")
                cursor.execute(ADJ_QUERY_INDOFF, {"rmrn": rmrn})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                result = [dict(zip(columns, row)) for row in rows]
                logging.info(f"Adjustment query returned {len(result)} rows")
                return result
        except Exception as e:
            logging.error(f"Adjustment query error: {e}", exc_info=True)
            return []

    results = await asyncio.to_thread(run_query_blocking, rmrn)
    return results


@mcp.tool()
async def term_data(rmrn: str):
    '''
    Retrieve member term data.

    Inputs: rmrn
    ''' 

    TERM_QUERY = get_sql_query_from_mongodb("TERM_QUERY")

    hostname = oracle_hostname
    servicename = oracle_servicename

    def run_query_blocking(rmrn: str) -> List[Dict[str, Any]]:
        oracle_dsn_ = f"(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST={hostname})(PORT=1521))(CONNECT_DATA=(SERVICE_NAME={servicename})))"
        logging.info(f"\nRetrieved TERM_QUERY from MongoDB, connecting to Oracle with DSN\n")
        with oracledb.connect(user=oracle_username, password=oracle_password, dsn=oracle_dsn_) as conn:
            logging.info(f"Oracle Connection Version: {conn.version}\n")
            with conn.cursor() as cursor:
                cursor.execute(TERM_QUERY, {"rmrn": rmrn})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                return [dict(zip(columns, row)) for row in rows]

    # loop = asyncio.get_running_loop()
    results =run_query_blocking(rmrn)
    return results



@mcp.tool()
def refund_data(mrn, region):
    '''
    Retrieve refund data for member using external API that returns XML.

    Inputs: mrnID, regionCode

    Outputs: 
        subscriberId
        subscriberIdType
        regionCode
        status
        statusDescription
        refundType
        refundTypeDescription
        dateRequested
        dateApproved
        refundAmount
    '''
    basic_url = ormb_mqv_basicurl
    login_url = f"{basic_url}/j_security_check"
    api_url = f"{basic_url}/rest/ouaf/api/iws/Cm-GetAcctRefundDetailService/readData" 

    credentials = {
        "j_username": global_config.ORMB_ZQ_USERNAME,           
        "j_password": global_config.ORMB_ZQ_PASSWORD          
    }

    payload = {
        "CmGetAcctRefundDetailService": {
            "regionCode": region,
            "mrnID": mrn,
            "transactionId": None
        }
    }

    try:
        with requests.Session() as session:
            # Session login
            login_response = session.post(login_url, data=credentials, timeout=20)
            logging.info(f"Login response status: {login_response.status_code}")
 
            if login_response.status_code != 200:
                return f"Login failed. Status: {login_response.status_code}"
 
            # Call API
            response = session.post(api_url, json=payload, timeout=20)

            if not response.text.strip():
                return f"No Refund data found"
            
            # Parse XML to dict
            try:
                data_dict = xmltodict.parse(response.text)
                if not data_dict or (isinstance(data_dict, dict) and not any(data_dict.values())):
                    dump_json = json.dumps({}, indent=2)
                    return dump_json
                else:
                    dump_json = json.dumps(data_dict, indent=2)
                logging.info(f"Workflow Server sending refund Data to _refund.py")
                return dump_json  #json.dumps(data_dict, indent=2)
                # return json.dumps(data_dict, indent=2)  
            except Exception as e:
                logging.error(f"Workflow Server Error parsing XML: {str(e)}")
                return json.dumps({}, indent=2)
            
    except requests.exceptions.RequestException as e:
        return f"Network or API error: {str(e)}"



@mcp.tool()
async def premium_data(mrn, region):
    '''
    Retrieve monthly premium data for member using external API that returns XML.

    Inputs: mrnID, region
    '''

    logging.info("Starting monthly premium data server...")
    basic_url = ormb_mqv_basicurl
    login_url = f"{basic_url}/j_security_check"
    api_url = f"{basic_url}/rest/ouaf/api/iws/Cm-GetMemberPersonMonthlyPremiumDetailService/readData"


    credentials = {
        "j_username": global_config.ORMB_ZQ_USERNAME,           
        "j_password": global_config.ORMB_ZQ_PASSWORD          
    }

    payload = {
    "Cm-GetMemberPersonMonthlyPremiumDetailService": {
        "region": region,
        "mrnID": mrn,
    }
}
    
    logging.info(f"[PREMIUM] Starting API call")
    
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            # Login
            login_response = await client.post(login_url, data=credentials)
            if login_response.status_code != 200:
                logging.error(f"[PREMIUM] Login failed. Status: {login_response.status_code}")
                return f"Login failed. Status: {login_response.status_code}"
            
            logging.info(f"[PREMIUM] Login successful, proceeding with API request")

            # API request
            api_response = await client.post(api_url, json=payload)
            
            if not api_response.text.strip():
                logging.warning(f"[PREMIUM] No data returned from API")
                return json.dumps({"message": "No premium data available"}, indent=2)

            try:
                # Convert XML to dict then JSON
                data_dict = xmltodict.parse(api_response.text)
                
                if data_dict and "Fault" in data_dict:
                    fault = data_dict.get("Fault", {})
                    fault_code = fault.get("faultstring", "Unknown error")
                    logging.error(f"[PREMIUM] API returned Fault: {fault_code}")
                    return f"API error: {fault_code}. Falling back to SQL."
                
                logging.info(f"[PREMIUM] XML parsed successfully, converting to JSON")
                logging.info("Workflow Server sending premium Data to _premium.py...")
                return json.dumps(data_dict, indent=2)
            except Exception as e:
                logging.error(f"[PREMIUM] Error parsing XML: {str(e)}", exc_info=True)
                traceback.print_exc()
                return f"Error parsing XML: {str(e)}"

    except httpx.RequestError as e:
        logging.error(f"[PREMIUM] Network/API error: {str(e)}", exc_info=True)
        traceback.print_exc()
        return f"Network or API error: {str(e)}"
    

@mcp.tool()
async def fallback_sql_for_premium(mrn: str, region_code: str) -> List[Dict[str, Any]]:
    """
    Retrieve member premium data for all coverages with cached connection.
    
    Args:
        mrn (str): Member MRN
        region_code (str): Region code
    Returns:
        List[Dict]: Premium data rows from Oracle
    """
    PREM_QUERY_INDON = get_sql_query_from_mongodb("PREM_QUERY_INDON")

    def run_query_blocking(mrn: str, region_code: str) -> List[Dict[str, Any]]:
        try:
            conn = get_oracle_connection()
            logging.info(f"Retrieved PREM_QUERY_INDON from MongoDB for premium query")
            
            with conn.cursor() as cursor:
                cursor.execute(PREM_QUERY_INDON, {"mrn": mrn, "region_code": region_code})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                result = []
                for row in rows:
                    row_dict = {}
                    for col, val in zip(columns, row):
                        if hasattr(val, "isoformat"):
                            val = val.isoformat()
                        row_dict[col] = val
                    result.append(row_dict)
                logging.info(f"Premium query returned {len(result)} rows")
                return result
        except Exception as e:
            logging.error(f"Error running fallback SQL for premium: {e}", exc_info=True)
            return []

    # Run the blocking query in a background thread
    results = await asyncio.to_thread(run_query_blocking, mrn, region_code)
    logging.info("Successfully queried premium data from ORMB DB...")
    return results


@mcp.tool()
async def fallback_sql_for_premium_ca_indoff(rmrn: str) -> List[Dict[str, Any]]:
    """
    Retrieve CA Off-Exchange premium data (NCR/SCR) using region-prefixed MRN.

    Args:
        rmrn (str): Region-prefixed MRN 
    Returns:
        List[Dict]: Premium data rows from Oracle
    """
    PREM_QUERY_INDOFF = get_sql_query_from_mongodb("PREM_QUERY_INDOFF")

    def run_query_blocking(rmrn: str) -> List[Dict[str, Any]]:
        try:
            conn = get_oracle_connection()
            logging.info("Retrieved PREM_QUERY_INDOFF from MongoDB for INDOFF premium query")

            with conn.cursor() as cursor:
                cursor.execute(PREM_QUERY_INDOFF, {"rmrn": rmrn})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                result = []
                for row in rows:
                    row_dict = {}
                    for col, val in zip(columns, row):
                        if hasattr(val, "isoformat"):
                            val = val.isoformat()
                        row_dict[col] = val
                    result.append(row_dict)
                logging.info(f"INDOFF premium query returned {len(result)} rows")
                return result
        except Exception as e:
            logging.error(f"Error running INDOFF premium query: {e}", exc_info=True)
            return []

    results = await asyncio.to_thread(run_query_blocking, rmrn)
    logging.info("Successfully queried INDOFF premium data from ORMB DB...")
    return results


@mcp.tool()
async def total_current_balance(acct_id: str) -> List[Dict[str, Any]]:
    """
    Retrieve current balance from the Current Balance DB.
    """
    CURRENT_BALANCE_QUERY = get_sql_query_from_mongodb("CURRENT_BALANCE_QUERY")

    def run_query_blocking(acct_id: str) -> List[Dict[str, Any]]:
        try:
            conn = get_current_balance_connection()
            logging.info("Retrieved CURRENT_BALANCE_QUERY from MongoDB for current balance query")
            
            with conn.cursor() as cursor:
                cursor.execute(CURRENT_BALANCE_QUERY, {"acct_id": acct_id})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                result = [dict(zip(columns, row)) for row in rows]
                logging.info("Successfully queried current balance data from Current Balance DB...")
                logging.info(f"Current balance query returned {len(result)} rows")
                return result
        except Exception as e:
            logging.error(f"Error running current balance query: {e}", exc_info=True)
            return []

    results = await asyncio.to_thread(run_query_blocking, acct_id)
    return results


@mcp.tool()
async def member_inquiry_data(
    region_code: str,
    person_id: str,
    id_partition: str,
    date_of_service: str
):
    '''
    Retrieve off-exchange member inquiry data via SOAP API.
    Returns eligibility, membership, contact, medicaid, and medicare information.

    Inputs:
        region_code: Region code (e.g., "NCR", "SCR", "COL")
        person_id: Member person ID / MRN
        id_partition: ID partition value
        date_of_service: Date of service in format YYYY-MM-DD (e.g., "2026-03-03")
    '''
    logging.info(f"[MEMBER_INQUIRY] Starting SOAP request for member inquiry data...")

    soap_user = global_config.DI_USER
    soap_pass = global_config.DI_PASS
    env_code = global_config.MEMBER_INQUIRY_ENV_CODE
    api_url = global_config.MEMBER_INQUIRY_API_URL

    # Build the SOAP envelope
    soap_body = f"""<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:v2m1="http://svc.kp.org/info/hp_admn/mbr_admn/memberinfo/v2m1"
                  xmlns:v2="http://org.kp.svc/schema/commonTypes/TransactionHeaderTypes/v2">
   <soapenv:Header>
      <wsse:Security xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">
         <wsse:UsernameToken wsu:Id="UsernameToken-1"
                             xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">
            <wsse:Username>{soap_user}</wsse:Username>
            <wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordText">{soap_pass}</wsse:Password>
            <wsu:Created>2011-06-07T17:15:41.776Z</wsu:Created>
         </wsse:UsernameToken>
      </wsse:Security>
   </soapenv:Header>
   <soapenv:Body>
      <v2m1:memberInfoRequest>
         <v2m1:header>
            <v2:MessageDateTime>2012-08-07T00:00:00.000Z</v2:MessageDateTime>
            <v2:SenderTrnsDetails>
               <v2:Name>Member Lookup</v2:Name>
               <v2:TransactionId>0003</v2:TransactionId>
            </v2:SenderTrnsDetails>
            <v2:ReceiverTrnsDetails>
               <v2:Name>Member Lookup</v2:Name>
               <v2:TransactionId>0003</v2:TransactionId>
               <v2:AdditionalDetails>
                  <v2:AddDetailName>EnvironmentCode</v2:AddDetailName>
                  <v2:AddDetailValue>{env_code}</v2:AddDetailValue>
               </v2:AdditionalDetails>
            </v2:ReceiverTrnsDetails>
         </v2m1:header>
         <v2m1:region>
            <code>{region_code}</code>
         </v2m1:region>
         <v2m1:needMembershipInfo>1</v2m1:needMembershipInfo>
         <v2m1:needContact>1</v2m1:needContact>
         <v2m1:needComments>1</v2m1:needComments>
         <v2m1:needMedicaid>1</v2m1:needMedicaid>
         <v2m1:needMedicare>1</v2m1:needMedicare>
         <v2m1:dateOfService>{date_of_service}</v2m1:dateOfService>
         <v2m1:personId>
            <assigningOrganization>
               <code>{region_code}</code>
            </assigningOrganization>
            <id>{person_id}</id>
            <idPartition>{id_partition}</idPartition>
         </v2m1:personId>
      </v2m1:memberInfoRequest>
   </soapenv:Body>
</soapenv:Envelope>"""

    headers = {
        "Authorization": _basic_auth_str(soap_user, soap_pass),
        "Content-Type": "text/xml",
        "SOAPAction": "",
    }

    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True, verify=True) as client:
            logging.info(f"[MEMBER_INQUIRY] Sending SOAP request member inquiry API")

            response = await client.post(
                api_url,
                content=soap_body,
                headers=headers,
            )

            logging.info(f"[MEMBER_INQUIRY] Response status: {response.status_code}")

            if response.status_code != 200:
                logging.error(f"[MEMBER_INQUIRY] API call failed. Status: {response.status_code}")
                return f"Eligibility (Member Inquiry) API call failed. Status: {response.status_code}"

            if not response.text.strip():
                logging.warning(f"[MEMBER_INQUIRY] Empty response from API")
                return json.dumps({"message": "No eligibility data found"}, indent=2)

            try:
                # Parse SOAP XML response to dict
                data_dict = xmltodict.parse(response.text)

                # Check for SOAP fault
                envelope = data_dict.get("soapenv:Envelope", data_dict.get("soap:Envelope", data_dict))
                body = envelope.get("soapenv:Body", envelope.get("soap:Body", envelope))

                if "soapenv:Fault" in body or "soap:Fault" in body:
                    fault = body.get("soapenv:Fault", body.get("soap:Fault", {}))
                    fault_string = fault.get("faultstring", "Unknown SOAP fault")
                    logging.error(f"[MEMBER_INQUIRY] SOAP Fault: {fault_string}")
                    return f"SOAP Fault: {fault_string}"

                logging.info(f"[MEMBER_INQUIRY] XML parsed successfully, converting to JSON")
                logging.info("Workflow Server sending member inquiry data...")
                return json.dumps(data_dict, indent=2)

            except Exception as e:
                logging.error(f"[MEMBER_INQUIRY] Error parsing XML response: {str(e)}", exc_info=True)
                return f"Error parsing Eligibility (Member Inquiry) XML: {str(e)}"

    except httpx.RequestError as e:
        logging.error(f"[MEMBER_INQUIRY] Network/API error: {str(e)}", exc_info=True)
        return f"Network or API error: {str(e)}"


@mcp.tool()
async def membership_plan_data(fs_mrn: str, partition_id: str) -> List[Dict[str, Any]]:
    """
    Retrieve membership (subscriber and family) and benefit plan data for a member.

    Inputs:
        fs_mrn (str): Member MRN excluding leading 0s or 1s
        partition_id (str): Partition ID for the member (00 for SCA, 11 for NCA)
    Returns:
        List[Dict]: Membership plan rows 
    """
    FS_CAOFF_MBR_QUERY = get_sql_query_from_mongodb("FS_CAOFF_MBR_QUERY")

    def run_query_blocking(fs_mrn: str, partition_id: str) -> List[Dict[str, Any]]:
        try:
            conn = get_oracle_connection()
            with conn.cursor() as cursor:
                cursor.execute(FS_CAOFF_MBR_QUERY, {"fs_mrn": fs_mrn, "partition_id": partition_id})
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                result = []
                for row in rows:
                    row_dict = {}
                    for col, val in zip(columns, row):
                        # Convert Oracle date/datetime to ISO string so json.dumps doesn't fail
                        if hasattr(val, "isoformat"):
                            val = val.isoformat()
                        row_dict[col] = val
                    result.append(row_dict)
                logging.info(f"FS_CAOFF_MBR_QUERY returned {len(result)} rows")
                return result
        except Exception as e:
            logging.error(f"FS_CAOFF_MBR_QUERY error: {e}", exc_info=True)
            return []

    results = await asyncio.to_thread(run_query_blocking, fs_mrn, partition_id)
    return results


if __name__ =="__main__":
   try:
       logging.info("="*70)
       logging.info("[WORKFLOW_SERVER] Starting MCP Server for premium workflow...")
       logging.info(f"[WORKFLOW_SERVER] Log file: {log_file}")
       logging.info("="*70)
       mcp.run(transport="stdio")
   except Exception as e:
       logging.error(f"[WORKFLOW_SERVER] MCP Server crashed: {e}", exc_info=True)
       raise
   finally:
       logging.info("[WORKFLOW_SERVER] MCP Server shutdown")

# app/pts/pts_analyze_lr.py

import io
from io import BytesIO
import gc
import json
from typing import List, Dict, Any, Optional

import pandas as pd
import numpy as np
import re
import json
from azure.storage.blob.aio import BlobServiceClient

import openpyxl
from openpyxl import load_workbook

from app.config import Config

import logging
logger = logging.getLogger(__name__)

FILE_FORMAT_HINT = "Seems there is an issue with file format, check with the templates."


def _friendly_file_format_error(file_name: str, details: str | None = None) -> str:
    message = f"{file_name}: {FILE_FORMAT_HINT}"
    if details:
        message = f"{message} ({details})"
    return message


def _parse_percentage(value: Any) -> Optional[float]:
    """Parse a percentage value as 0-100, including Excel fractions such as 0.95."""
    if value is None or pd.isna(value):
        return None
    try:
        value_text = str(value).strip()
        numeric_value = float(value_text.rstrip("%").strip())
    except (TypeError, ValueError):
        return None
    if "%" in str(value) or abs(numeric_value) > 1:
        return numeric_value
    return numeric_value * 100


def aggregate_errors_per_second(df_errors: pd.DataFrame) -> pd.DataFrame:
    """
    Aggregate ErrorsPerSecond file data by Parent Transaction only (not by error message).
    Groups all errors per transaction with detailed metrics including:
    - First and last error messages (at min/max elapsed time)
    - Unique hosts, scripts, actions, line numbers
    - Min/Max elapsed time (time window when errors occurred)
    - Error count per transaction
    
    Returns a DataFrame with aggregated error details for reporting and LLM analysis.
    """
    if df_errors is None or not hasattr(df_errors, 'columns'):
        logger.error("Input to aggregate_errors_per_second is not a valid DataFrame")
        return pd.DataFrame(columns=[
            "Parent Transaction", "Error Count", "Unique Hosts", "Unique Scripts", 
            "Unique Actions", "Unique Line Numbers",
            "Min Elapsed Time", "Max Elapsed Time", "Time Window",
            "First Error Message", "Last Error Message"
        ])

    # Log actual columns for debugging
    logger.info(f"[ErrorPerSecond] DataFrame has {len(df_errors)} rows and columns: {df_errors.columns.tolist()}")
    
    if df_errors.empty:
        logger.info("[ErrorPerSecond] DataFrame is empty - no error records found")
        return pd.DataFrame([
            {
                "Parent Transaction": "-",
                "Error Count": 0,
                "Unique Hosts": "-",
                "Unique Scripts": "-",
                "Unique Actions": "-",
                "Unique Line Numbers": "-",
                "Min Elapsed Time": "-",
                "Max Elapsed Time": "-",
                "Time Window": "-",
                "First Error Message": "No errors found",
                "Last Error Message": "No errors found"
            }
        ])
    
    # Flexible column mapping - try to find the right columns
    col_map = {}
    
    # Map Parent Transaction
    for col in df_errors.columns:
        if 'parent' in col.lower() and 'transaction' in col.lower():
            col_map['Parent Transaction'] = col
            break
    
    # Map Error Message (prefer detailed message over generic error type)
    for col in df_errors.columns:
        if 'error' in col.lower() and 'message' in col.lower():
            col_map['Error Message'] = col
            break
    
    # If Error Message not found, try Error Type
    if 'Error Message' not in col_map:
        for col in df_errors.columns:
            if 'error' in col.lower() and 'type' in col.lower():
                col_map['Error Message'] = col
                break
    
    # Map Script Name
    for col in df_errors.columns:
        if 'script' in col.lower() and 'name' in col.lower():
            col_map['Script Name'] = col
            break
    
    # Map Action Name
    for col in df_errors.columns:
        if 'action' in col.lower() and 'name' in col.lower():
            col_map['Action Name'] = col
            break
    
    # Map Host Name
    for col in df_errors.columns:
        if 'host' in col.lower() and 'name' in col.lower():
            col_map['Host Name'] = col
            break
    
    # Map Line Number In Script
    for col in df_errors.columns:
        if 'line' in col.lower() and 'number' in col.lower():
            col_map['Line Number'] = col
            break
    
    # Map Scenario Elapsed Time
    for col in df_errors.columns:
        if 'elapsed' in col.lower() or ('scenario' in col.lower() and 'time' in col.lower()):
            col_map['Scenario Elapsed Time'] = col
            break
    
    required_mappings = ["Parent Transaction", "Error Message", "Script Name", "Host Name", "Scenario Elapsed Time"]
    missing_mappings = [req for req in required_mappings if req not in col_map]
    
    if missing_mappings:
        logger.error(f"[ErrorPerSecond] Could not map required columns: {missing_mappings}")
        logger.error(f"[ErrorPerSecond] Available columns: {df_errors.columns.tolist()}")
        logger.error(f"[ErrorPerSecond] Found mappings: {col_map}")
        return pd.DataFrame(columns=["Parent Transaction", "Error Message", "Error Count", "Unique Hosts", 
                                     "Unique Scripts", "Unique Actions", "Unique Line Numbers", 
                                     "Min Elapsed Time", "Max Elapsed Time", "Time Window",
                                     "First Error Message", "Last Error Message"])

    logger.info(f"[ErrorPerSecond] Column mappings: {col_map}")
    
    try:
        logger.info(f"[ErrorPerSecond] Starting aggregation on {len(df_errors)} rows")
        
        # Use mapped column names
        transaction_col = col_map['Parent Transaction']
        error_col = col_map['Error Message']
        script_col = col_map['Script Name']
        host_col = col_map['Host Name']
        time_col = col_map['Scenario Elapsed Time']
        action_col = col_map.get('Action Name')
        line_col = col_map.get('Line Number')
        
        # Convert elapsed time to numeric for min/max calculations
        df_errors['_elapsed_numeric'] = pd.to_numeric(df_errors[time_col], errors='coerce')
        
        # Create aggregation dictionary
        agg_dict = {
            host_col: lambda x: ", ".join(sorted(set(str(val) for val in x if pd.notna(val)))),
            script_col: lambda x: ", ".join(sorted(set(str(val) for val in x if pd.notna(val)))),
            '_elapsed_numeric': ['min', 'max', 'count']
        }
        
        # Add optional columns if they exist
        if action_col:
            agg_dict[action_col] = lambda x: ", ".join(sorted(set(str(val) for val in x if pd.notna(val))))
        if line_col:
            agg_dict[line_col] = lambda x: ", ".join(sorted(set(str(val) for val in x if pd.notna(val))))
        
        # Group by Parent Transaction (only - not by error message to reduce groups)
        grouped = df_errors.groupby([transaction_col], as_index=False).agg(agg_dict)
        
        # Flatten multi-level columns - pandas creates tuples like ('col', 'agg_func')
        # We need to map them correctly
        flat_columns = []
        for col in grouped.columns:
            if isinstance(col, tuple):
                # Multi-level column from aggregation
                if col[1] == 'min':
                    flat_columns.append('Min Elapsed Time Numeric')
                elif col[1] == 'max':
                    flat_columns.append('Max Elapsed Time Numeric')
                elif col[1] == 'count':
                    flat_columns.append('Error Count')
                elif col[0] == host_col:
                    flat_columns.append('Unique Hosts')
                elif col[0] == script_col:
                    flat_columns.append('Unique Scripts')
                elif action_col and col[0] == action_col:
                    flat_columns.append('Unique Actions')
                elif line_col and col[0] == line_col:
                    flat_columns.append('Unique Line Numbers')
                else:
                    flat_columns.append(col[0])  # Keep original if unknown
            else:
                # Single-level column (the groupby key)
                flat_columns.append(col)
        
        grouped.columns = flat_columns
        
        # Ensure min/max elapsed times are float
        grouped['Min Elapsed Time Numeric'] = pd.to_numeric(grouped['Min Elapsed Time Numeric'], errors='coerce')
        grouped['Max Elapsed Time Numeric'] = pd.to_numeric(grouped['Max Elapsed Time Numeric'], errors='coerce')
        
        # For each transaction group, get the error message at min and max time
        def get_error_at_time(trans_name, time_type='min'):
            """Get error message at min or max elapsed time for a transaction"""
            trans_errors = df_errors[df_errors[transaction_col] == trans_name]
            if time_type == 'min':
                idx = trans_errors['_elapsed_numeric'].idxmin()
            else:
                idx = trans_errors['_elapsed_numeric'].idxmax()
            return trans_errors.loc[idx, error_col] if pd.notna(idx) else "N/A"
        
        grouped['First Error Message'] = grouped[transaction_col].apply(lambda x: get_error_at_time(x, 'min'))
        grouped['Last Error Message'] = grouped[transaction_col].apply(lambda x: get_error_at_time(x, 'max'))
        
        # Calculate time window (difference between min and max) - now working with float columns
        grouped['Time Window'] = grouped.apply(
            lambda row: f"{float(row['Max Elapsed Time Numeric']) - float(row['Min Elapsed Time Numeric']):.2f}s" 
            if pd.notna(row['Min Elapsed Time Numeric']) and pd.notna(row['Max Elapsed Time Numeric']) 
            else "-", 
            axis=1
        )
        
        # Format elapsed times as strings for display
        grouped['Min Elapsed Time'] = grouped['Min Elapsed Time Numeric'].apply(
            lambda x: f"{float(x):.2f}s" if pd.notna(x) else "-"
        )
        grouped['Max Elapsed Time'] = grouped['Max Elapsed Time Numeric'].apply(
            lambda x: f"{float(x):.2f}s" if pd.notna(x) else "-"
        )
        
        # Drop the numeric columns as we don't need them in the output
        grouped.drop(columns=['Min Elapsed Time Numeric', 'Max Elapsed Time Numeric'], inplace=True)
        
        # Rename transaction column to standard name
        grouped.rename(columns={
            transaction_col: "Parent Transaction"
        }, inplace=True)
        
        # Reorder columns for better readability
        column_order = [
            "Parent Transaction", "Error Count", 
            "Unique Hosts", "Unique Scripts"
        ]
        if 'Unique Actions' in grouped.columns:
            column_order.append("Unique Actions")
        if 'Unique Line Numbers' in grouped.columns:
            column_order.append("Unique Line Numbers")
        column_order.extend([
            "Min Elapsed Time", "Max Elapsed Time", "Time Window",
            "First Error Message", "Last Error Message"
        ])
        
        grouped = grouped[column_order]
        
        # Convert Error Count to native Python int to avoid type issues in JSON/dict conversion
        grouped['Error Count'] = grouped['Error Count'].astype(int)
        
        # Sort by error count descending
        grouped = grouped.sort_values(by="Error Count", ascending=False)
        
        logger.info(f"[ErrorPerSecond] Aggregated {len(df_errors)} error records into {len(grouped)} transaction groups")
        logger.info(f"[ErrorPerSecond] Final columns: {grouped.columns.tolist()}")
        
        return grouped
    except Exception as e:
        logger.error(f"[ErrorPerSecond] Error during error aggregation: {e}", exc_info=True)
        return pd.DataFrame(columns=["Parent Transaction", "Error Message", "Error Count", "Unique Hosts", 
                                     "Unique Scripts", "Min Elapsed Time", "Max Elapsed Time", "Time Window"])

global_config = Config()


async def load_http_responses_from_blob(
    blob_connection_string: str,
    container_name: str,
    blob_name: str,
) -> pd.DataFrame:
    """
    Load HTTPResponsesperSecond.csv from Azure Blob Storage and filter for 4xx and 5xx error codes.
    
    Expected file structure:
    - Scenario Elapsed Time: Timestamp of the measurement
    - Web Server Resource Value: The actual HTTP response code or count value
    - Web Server Resource Name: Name/description of the metric (contains response code)
    - Vuser ID, Group Name, Location Name, Script Name, Host Name: Metadata columns
    - Aggregated Maximum, Aggregated Minimum, Aggregated Sum of Squares, Count: Statistical columns
    
    Returns:
        DataFrame with columns filtered for 4xx and 5xx HTTP response codes
    """
    blob_service_client = BlobServiceClient.from_connection_string(blob_connection_string)
    try:
        blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_name)

        stream = io.BytesIO()
        downloader = await blob_client.download_blob()
        data = await downloader.readall()
        stream.write(data)
        stream.seek(0)

        # Read CSV file
        logger.info(f"Loading HTTP responses from {blob_name}")
        df = pd.read_csv(stream, encoding='utf-8', on_bad_lines='skip', engine='python')
        
        # Strip whitespace from column names
        df.columns = df.columns.str.strip()
        
        logger.info(f"Loaded {len(df)} rows from HTTPResponsesperSecond.csv")
        logger.info(f"Columns: {df.columns.tolist()}")
        
        # Filter for 4xx and 5xx error codes
        # The "Web Server Resource Name" column likely contains the HTTP response code description
        # Examples: "HTTP 400", "HTTP 404", "HTTP 500", "HTTP 502", etc.
        if "Web Server Resource Name" in df.columns:
            # Filter rows where Resource Name contains 4xx or 5xx codes
            error_pattern = r'(4\d{2}|5\d{2})'  # Matches 400-499 or 500-599
            
            df_errors = df[df["Web Server Resource Name"].str.contains(error_pattern, case=False, na=False, regex=True)]
            
            logger.info(f"Filtered to {len(df_errors)} rows containing 4xx or 5xx error codes")
            
            # Log unique error codes found
            if not df_errors.empty:
                unique_errors = df_errors["Web Server Resource Name"].unique()
                logger.info(f"Found error codes: {unique_errors.tolist()}")
            
            return df_errors
        else:
            logger.warning("'Web Server Resource Name' column not found. Returning empty DataFrame.")
            logger.warning(f"Available columns: {df.columns.tolist()}")
            return pd.DataFrame()
            
    except Exception as e:
        logger.error(_friendly_file_format_error("HTTPResponsesperSecond.csv", str(e)))
        raise
    finally:
        await blob_service_client.close()


def aggregate_http_errors(df_errors: pd.DataFrame) -> pd.DataFrame:
    """
    Aggregate HTTP error data by Script Name and error type.
    
    Groups error records by Script Name and HTTP error code, then:
    - Lists all unique Host Names (comma-separated)
    - Lists all unique Scenario Elapsed Times (comma-separated)
    - Counts total occurrences
    
    Parameters
    ----------
    df_errors : pd.DataFrame
        Filtered DataFrame containing 4xx and 5xx HTTP errors from load_http_responses_from_blob()
        
    Returns
    -------
    pd.DataFrame
        Aggregated results with columns:
        - Script Name: The script that generated the errors
        - Error Type: HTTP error code (e.g., "HTTP 400", "HTTP 500")
        - Host Names: Comma-separated list of all hosts where error occurred
        - Elapsed Times: Comma-separated list of all timestamps when error occurred
        - Error Count: Total number of occurrences
    """
    # Check required columns exist first
    required_cols = ["Script Name", "Web Server Resource Name", "Host Name", "Scenario Elapsed Time"]
    if df_errors is None or not hasattr(df_errors, 'columns'):
        logger.error("Input to aggregate_http_errors is not a valid DataFrame")
        return pd.DataFrame(columns=["Script Name", "Error Type", "Host Names", "Elapsed Times", "Error Count"])

    missing_cols = [col for col in required_cols if col not in df_errors.columns]
    if missing_cols:
        logger.error(f"Missing required columns for aggregation: {missing_cols}")
        return pd.DataFrame(columns=["Script Name", "Error Type", "Host Names", "Elapsed Times", "Error Count"])

    if df_errors.empty:
        logger.info("No 4xx or 5xx HTTP errors found in provided DataFrame")
        # Return a single row indicating no errors detected
        return pd.DataFrame([
            {
                "Script Name": "-",
                "Error Type": "No 4xx or 5xx HTTP errors found",
                "Host Names": "-",
                "Elapsed Times": "-",
                "Error Count": 0
            }
        ], columns=["Script Name", "Error Type", "Host Names", "Elapsed Times", "Error Count"])
    
    # Check required columns exist
    required_cols = ["Script Name", "Web Server Resource Name", "Host Name", "Scenario Elapsed Time"]
    missing_cols = [col for col in required_cols if col not in df_errors.columns]
    
    if missing_cols:
        logger.error(f"Missing required columns for aggregation: {missing_cols}")
        return pd.DataFrame(columns=["Script Name", "Error Type", "Host Names", "Elapsed Times", "Error Count"])
    
    try:
        # Group by Script Name and Error Type (Web Server Resource Name)
        grouped = df_errors.groupby(["Script Name", "Web Server Resource Name"], as_index=False).agg({
            "Host Name": lambda x: ", ".join(sorted(set(str(val) for val in x if pd.notna(val)))),
            "Scenario Elapsed Time": lambda x: ", ".join(sorted(set(str(val) for val in x if pd.notna(val)))),
            "Web Server Resource Value": "count"  # Count occurrences
        })
        
        # Rename columns for clarity
        grouped.rename(columns={
            "Web Server Resource Name": "Error Type",
            "Host Name": "Host Names",
            "Scenario Elapsed Time": "Elapsed Times",
            "Web Server Resource Value": "Error Count"
        }, inplace=True)
        
        # Sort by Script Name, then by Error Count (descending)
        grouped = grouped.sort_values(by=["Script Name", "Error Count"], ascending=[True, False])
        
        logger.info(f"Aggregated {len(df_errors)} error records into {len(grouped)} groups")
        logger.info(f"Scripts with errors: {grouped['Script Name'].nunique()}")
        logger.info(f"Unique error types: {grouped['Error Type'].nunique()}")
        
        return grouped
        
    except Exception as e:
        logger.error(f"Error during HTTP error aggregation: {e}")
        return pd.DataFrame(columns=["Script Name", "Error Type", "Host Names", "Elapsed Times", "Error Count"])


def _find_matching_column(columns: List[str], include_terms: List[str], exclude_terms: Optional[List[str]] = None) -> Optional[str]:
    exclude_terms = exclude_terms or []
    for column in columns:
        lower_column = column.lower()
        if all(term in lower_column for term in include_terms) and not any(term in lower_column for term in exclude_terms):
            return column
    return None


def _to_numeric(df: pd.DataFrame, column_name: Optional[str]) -> pd.Series:
    if not column_name or column_name not in df.columns:
        return pd.Series(dtype=float)
    return pd.to_numeric(df[column_name], errors='coerce')


def _convert_memory_series_to_mb(series: pd.Series, column_name: str) -> pd.Series:
    if series.empty:
        return series

    lower_column = column_name.lower()
    if 'byte' in lower_column:
        return series / (1024 * 1024)
    if 'gb' in lower_column:
        return series * 1024
    if 'kb' in lower_column:
        return series / 1024
    return series


def _max_sustained_duration_seconds(
    elapsed_series: pd.Series,
    metric_series: pd.Series,
    threshold: float,
    max_gap_seconds: float = 30.0
) -> float:
    """Return max continuous duration (seconds) where metric is above threshold."""
    if elapsed_series is None or metric_series is None:
        return 0.0

    elapsed = pd.to_numeric(elapsed_series, errors='coerce')
    metric = pd.to_numeric(metric_series, errors='coerce')
    valid_mask = elapsed.notna() & metric.notna()
    if not valid_mask.any():
        return 0.0

    data = pd.DataFrame({
        "elapsed": elapsed[valid_mask],
        "metric": metric[valid_mask]
    }).sort_values("elapsed")

    if data.empty:
        return 0.0

    max_duration = 0.0
    start_time = None
    last_time = None

    for _, row in data.iterrows():
        current_time = float(row["elapsed"])
        above = float(row["metric"]) > threshold

        if above:
            if start_time is None:
                start_time = current_time
            elif last_time is not None and (current_time - last_time) > max_gap_seconds:
                segment_duration = max(0.0, last_time - start_time)
                max_duration = max(max_duration, segment_duration)
                start_time = current_time
            last_time = current_time
        else:
            if start_time is not None and last_time is not None:
                segment_duration = max(0.0, last_time - start_time)
                max_duration = max(max_duration, segment_duration)
            start_time = None
            last_time = None

    if start_time is not None and last_time is not None:
        segment_duration = max(0.0, last_time - start_time)
        max_duration = max(max_duration, segment_duration)

    return round(float(max_duration), 2)


def analyze_connection_control_data(df_connections: pd.DataFrame, df_controller_resources: pd.DataFrame) -> Dict[str, Any]:
    connection_result: Dict[str, Any] = {
        "rows": len(df_connections) if isinstance(df_connections, pd.DataFrame) else 0,
        "event_column": None,
        "metric_column": None,
        "script_column": None,
        "host_column": None,
        "elapsed_time_column": None,
        "filtered_rows": 0,
        "total_new_connections": 0.0,
        "total_connection_shutdowns": 0.0,
        "new_to_shutdown_ratio": None,
        "peak_new_connections_per_sec": None,
        "avg_new_connections_per_sec": None,
        "p95_new_connections_per_sec": None,
        "event_summary_table": [],
        "script_summary_table": []
    }

    resource_result: Dict[str, Any] = {
        "rows": len(df_controller_resources) if isinstance(df_controller_resources, pd.DataFrame) else 0,
        "resource_name_column": None,
        "resource_value_column": None,
        "host_column": None,
        "elapsed_time_column": None,
        "filtered_rows": 0,
        "cpu_avg_percent": None,
        "cpu_peak_percent": None,
        "cpu_p95_percent": None,
        "memory_avg_percent": None,
        "memory_peak_percent": None,
        "memory_p95_percent": None,
        "disk_avg_percent": None,
        "disk_peak_percent": None,
        "disk_p95_percent": None,
        "high_cpu_hosts": [],
        "high_memory_hosts": [],
        "critical_disk_hosts": [],
        "sustained_cpu_warning_hosts": [],
        "sustained_memory_warning_hosts": [],
        "resource_summary_table": []
    }

    resource_table: List[Dict[str, Any]] = []
    observations: List[str] = []

    if isinstance(df_connections, pd.DataFrame) and not df_connections.empty:
        connection_columns = df_connections.columns.tolist()

        event_col = _find_matching_column(connection_columns, ["web", "resource", "name"]) or _find_matching_column(connection_columns, ["resource", "name"])
        metric_col = "Count" if "Count" in df_connections.columns else (_find_matching_column(connection_columns, ["web", "resource", "value"]) or _find_matching_column(connection_columns, ["resource", "value"]))
        script_col = _find_matching_column(connection_columns, ["script", "name"]) or _find_matching_column(connection_columns, ["group", "name"])
        host_col = _find_matching_column(connection_columns, ["host", "name"])
        elapsed_col = _find_matching_column(connection_columns, ["scenario", "elapsed", "time"]) or _find_matching_column(connection_columns, ["elapsed", "time"])

        connection_result["event_column"] = event_col
        connection_result["metric_column"] = metric_col
        connection_result["script_column"] = script_col
        connection_result["host_column"] = host_col
        connection_result["elapsed_time_column"] = elapsed_col

        if event_col and metric_col:
            connection_work = df_connections.copy()
            connection_work[event_col] = connection_work[event_col].astype(str).str.strip()
            connection_work["_event_lower"] = connection_work[event_col].str.lower()
            connection_work["_metric"] = pd.to_numeric(connection_work[metric_col], errors='coerce').fillna(0)

            filtered = connection_work[
                connection_work["_event_lower"].isin(["new connections", "connection shutdowns"]) |
                connection_work["_event_lower"].str.contains("connection", na=False)
            ].copy()

            connection_result["filtered_rows"] = int(len(filtered))

            if not filtered.empty:
                filtered["_event_normalized"] = np.where(
                    filtered["_event_lower"].str.contains("shutdown", na=False),
                    "Connection Shutdowns",
                    np.where(
                        filtered["_event_lower"].str.contains("new", na=False),
                        "New Connections",
                        filtered[event_col]
                    )
                )

                event_summary_df = filtered.groupby("_event_normalized", as_index=False)["_metric"].sum()
                event_summary_df.rename(columns={"_event_normalized": "event", "_metric": "value"}, inplace=True)
                event_summary_df["value"] = event_summary_df["value"].astype(float)

                connection_result["event_summary_table"] = [
                    {"event": row["event"], "value": round(float(row["value"]), 2)}
                    for _, row in event_summary_df.iterrows()
                ]

                new_total = event_summary_df.loc[event_summary_df["event"] == "New Connections", "value"].sum()
                shutdown_total = event_summary_df.loc[event_summary_df["event"] == "Connection Shutdowns", "value"].sum()
                connection_result["total_new_connections"] = round(float(new_total), 2)
                connection_result["total_connection_shutdowns"] = round(float(shutdown_total), 2)
                if shutdown_total > 0:
                    connection_result["new_to_shutdown_ratio"] = round(float(new_total / shutdown_total), 3)

                if elapsed_col and elapsed_col in filtered.columns:
                    new_per_sec = filtered[filtered["_event_normalized"] == "New Connections"].groupby(elapsed_col, as_index=False)["_metric"].sum()
                    if not new_per_sec.empty:
                        value_series = pd.to_numeric(new_per_sec["_metric"], errors='coerce').dropna()
                        if not value_series.empty:
                            connection_result["peak_new_connections_per_sec"] = round(float(value_series.max()), 2)
                            connection_result["avg_new_connections_per_sec"] = round(float(value_series.mean()), 2)
                            connection_result["p95_new_connections_per_sec"] = round(float(value_series.quantile(0.95)), 2)

                if script_col and script_col in filtered.columns:
                    script_agg = filtered.groupby([script_col, "_event_normalized"], as_index=False)["_metric"].sum()
                    script_pivot = script_agg.pivot_table(
                        index=script_col,
                        columns="_event_normalized",
                        values="_metric",
                        aggfunc="sum",
                        fill_value=0
                    ).reset_index()

                    if "New Connections" not in script_pivot.columns:
                        script_pivot["New Connections"] = 0
                    if "Connection Shutdowns" not in script_pivot.columns:
                        script_pivot["Connection Shutdowns"] = 0

                    script_pivot["Total Connection Events"] = script_pivot["New Connections"] + script_pivot["Connection Shutdowns"]
                    script_pivot = script_pivot.sort_values(by="Total Connection Events", ascending=False)

                    connection_result["script_summary_table"] = [
                        {
                            "script_name": str(row[script_col]),
                            "new_connections": round(float(row["New Connections"]), 2),
                            "connection_shutdowns": round(float(row["Connection Shutdowns"]), 2),
                            "total_events": round(float(row["Total Connection Events"]), 2)
                        }
                        for _, row in script_pivot.head(10).iterrows()
                    ]

                observations.append(
                    f"Connection events were filtered to New Connections/Connection Shutdowns and aggregated across {connection_result['filtered_rows']} rows."
                )
                observations.append(
                    f"New Connections total {connection_result['total_new_connections']} vs Shutdowns {connection_result['total_connection_shutdowns']} (ratio {connection_result['new_to_shutdown_ratio']})."
                )
                if connection_result["peak_new_connections_per_sec"] is not None:
                    observations.append(
                        f"New Connections per-second profile: peak {connection_result['peak_new_connections_per_sec']}, avg {connection_result['avg_new_connections_per_sec']}, p95 {connection_result['p95_new_connections_per_sec']}."
                    )

    if isinstance(df_controller_resources, pd.DataFrame) and not df_controller_resources.empty:
        resource_columns = df_controller_resources.columns.tolist()
        resource_name_col = _find_matching_column(resource_columns, ["system", "resource", "name"]) or _find_matching_column(resource_columns, ["resource", "name"])
        resource_value_col = _find_matching_column(resource_columns, ["system", "resource", "value"]) or _find_matching_column(resource_columns, ["resource", "value"])
        host_col = _find_matching_column(resource_columns, ["host", "name"]) or _find_matching_column(resource_columns, ["host"])
        elapsed_col = _find_matching_column(resource_columns, ["scenario", "elapsed", "time"]) or _find_matching_column(resource_columns, ["elapsed", "time"])

        resource_result["resource_name_column"] = resource_name_col
        resource_result["resource_value_column"] = resource_value_col
        resource_result["host_column"] = host_col
        resource_result["elapsed_time_column"] = elapsed_col

        if resource_name_col and resource_value_col:
            resource_work = df_controller_resources.copy()
            resource_work[resource_name_col] = resource_work[resource_name_col].astype(str).str.strip()
            resource_work["_resource_lower"] = resource_work[resource_name_col].str.lower()
            resource_work["_metric_value"] = pd.to_numeric(resource_work[resource_value_col], errors='coerce')

            filtered_resources = resource_work[
                resource_work["_resource_lower"].isin(["cpu usage", "memory usage", "disk usage"]) |
                resource_work["_resource_lower"].str.contains("cpu|memory|disk", regex=True, na=False)
            ].copy()

            resource_result["filtered_rows"] = int(len(filtered_resources))

            if not filtered_resources.empty:
                filtered_resources["_resource_type"] = np.where(
                    filtered_resources["_resource_lower"].str.contains("cpu", na=False),
                    "CPU Usage",
                    np.where(
                        filtered_resources["_resource_lower"].str.contains("memory", na=False),
                        "Memory Usage",
                        np.where(
                            filtered_resources["_resource_lower"].str.contains("disk", na=False),
                            "Disk Usage",
                            filtered_resources[resource_name_col]
                        )
                    )
                )

                cpu_series = filtered_resources.loc[filtered_resources["_resource_type"] == "CPU Usage", "_metric_value"].dropna()
                memory_series = filtered_resources.loc[filtered_resources["_resource_type"] == "Memory Usage", "_metric_value"].dropna()
                disk_series = filtered_resources.loc[filtered_resources["_resource_type"] == "Disk Usage", "_metric_value"].dropna()

                if not cpu_series.empty:
                    resource_result["cpu_avg_percent"] = round(float(cpu_series.mean()), 2)
                    resource_result["cpu_peak_percent"] = round(float(cpu_series.max()), 2)
                    resource_result["cpu_p95_percent"] = round(float(cpu_series.quantile(0.95)), 2)

                if not memory_series.empty:
                    resource_result["memory_avg_percent"] = round(float(memory_series.mean()), 2)
                    resource_result["memory_peak_percent"] = round(float(memory_series.max()), 2)
                    resource_result["memory_p95_percent"] = round(float(memory_series.quantile(0.95)), 2)

                if not disk_series.empty:
                    resource_result["disk_avg_percent"] = round(float(disk_series.mean()), 2)
                    resource_result["disk_peak_percent"] = round(float(disk_series.max()), 2)
                    resource_result["disk_p95_percent"] = round(float(disk_series.quantile(0.95)), 2)

                resource_summary_df = filtered_resources.groupby("_resource_type", as_index=False).agg(
                    avg_value=("_metric_value", "mean"),
                    peak_value=("_metric_value", "max"),
                    sample_count=("_metric_value", "count")
                )
                resource_summary_df.rename(columns={"_resource_type": "resource_type"}, inplace=True)
                resource_result["resource_summary_table"] = [
                    {
                        "resource_type": row["resource_type"],
                        "avg_value": round(float(row["avg_value"]), 2),
                        "peak_value": round(float(row["peak_value"]), 2),
                        "sample_count": int(row["sample_count"])
                    }
                    for _, row in resource_summary_df.iterrows()
                ]

                if host_col and host_col in filtered_resources.columns:
                    grouped = filtered_resources.groupby(host_col, dropna=False)
                    for host_name, group in grouped:
                        host_name_str = str(host_name) if pd.notna(host_name) else "Unknown"
                        cpu_host_series = group.loc[group["_resource_type"] == "CPU Usage", "_metric_value"].dropna()
                        memory_host_series = group.loc[group["_resource_type"] == "Memory Usage", "_metric_value"].dropna()
                        disk_host_series = group.loc[group["_resource_type"] == "Disk Usage", "_metric_value"].dropna()

                        host_cpu_avg = round(float(cpu_host_series.mean()), 2) if not cpu_host_series.empty else None
                        host_cpu_peak = round(float(cpu_host_series.max()), 2) if not cpu_host_series.empty else None
                        host_mem_avg = round(float(memory_host_series.mean()), 2) if not memory_host_series.empty else None
                        host_mem_peak = round(float(memory_host_series.max()), 2) if not memory_host_series.empty else None
                        host_disk_avg = round(float(disk_host_series.mean()), 2) if not disk_host_series.empty else None
                        host_disk_peak = round(float(disk_host_series.max()), 2) if not disk_host_series.empty else None

                        cpu_sustained_seconds = 0.0
                        mem_sustained_seconds = 0.0
                        if elapsed_col and elapsed_col in group.columns:
                            if not cpu_host_series.empty:
                                cpu_group = group.loc[group["_resource_type"] == "CPU Usage"]
                                cpu_sustained_seconds = _max_sustained_duration_seconds(
                                    cpu_group[elapsed_col],
                                    cpu_group["_metric_value"],
                                    threshold=70.0
                                )
                            if not memory_host_series.empty:
                                mem_group = group.loc[group["_resource_type"] == "Memory Usage"]
                                mem_sustained_seconds = _max_sustained_duration_seconds(
                                    mem_group[elapsed_col],
                                    mem_group["_metric_value"],
                                    threshold=80.0
                                )

                        resource_table.append({
                            "host": host_name_str,
                            "cpu_avg_percent": host_cpu_avg,
                            "cpu_peak_percent": host_cpu_peak,
                            "memory_avg_percent": host_mem_avg,
                            "memory_peak_percent": host_mem_peak,
                            "disk_avg_percent": host_disk_avg,
                            "disk_peak_percent": host_disk_peak,
                            "cpu_sustained_over_70_seconds": cpu_sustained_seconds,
                            "memory_sustained_over_80_seconds": mem_sustained_seconds,
                            "samples": int(len(group))
                        })

                        if host_cpu_peak is not None and host_cpu_peak >= 80:
                            resource_result["high_cpu_hosts"].append(host_name_str)
                        if host_mem_peak is not None and host_mem_peak >= 80:
                            resource_result["high_memory_hosts"].append(host_name_str)
                        if host_disk_peak is not None and host_disk_peak >= 95:
                            resource_result["critical_disk_hosts"].append(host_name_str)
                        if cpu_sustained_seconds >= 120:
                            resource_result["sustained_cpu_warning_hosts"].append(host_name_str)
                        if mem_sustained_seconds >= 120:
                            resource_result["sustained_memory_warning_hosts"].append(host_name_str)

                observations.append(
                    f"Controller/LG resource metrics were filtered to CPU Usage, Memory Usage, and Disk Usage and aggregated across {resource_result['filtered_rows']} rows."
                )
                if resource_result["cpu_peak_percent"] is not None:
                    observations.append(
                        f"CPU usage averaged {resource_result['cpu_avg_percent']}% with peak {resource_result['cpu_peak_percent']}% (p95 {resource_result['cpu_p95_percent']}%)."
                    )
                if resource_result["memory_peak_percent"] is not None:
                    observations.append(
                        f"Memory usage averaged {resource_result['memory_avg_percent']}% with peak {resource_result['memory_peak_percent']}% (p95 {resource_result['memory_p95_percent']}%)."
                    )
                if resource_result["disk_peak_percent"] is not None:
                    observations.append(
                        f"Disk usage averaged {resource_result['disk_avg_percent']}% with peak {resource_result['disk_peak_percent']}% (p95 {resource_result['disk_p95_percent']}%)."
                    )
                if resource_result["high_cpu_hosts"]:
                    observations.append(
                        f"High CPU hosts (>=80% peak): {', '.join(sorted(set(resource_result['high_cpu_hosts'])))}."
                    )
                if resource_result["high_memory_hosts"]:
                    observations.append(
                        f"High memory hosts (>=80% peak): {', '.join(sorted(set(resource_result['high_memory_hosts'])))}."
                    )
                if resource_result["sustained_cpu_warning_hosts"]:
                    observations.append(
                        f"Warning: CPU exceeded 70% for >=2 minutes on LG/Controller hosts: {', '.join(sorted(set(resource_result['sustained_cpu_warning_hosts'])))}."
                    )
                if resource_result["sustained_memory_warning_hosts"]:
                    observations.append(
                        f"Warning: Memory exceeded 80% for >=2 minutes on LG/Controller hosts: {', '.join(sorted(set(resource_result['sustained_memory_warning_hosts'])))}."
                    )
                if resource_result["critical_disk_hosts"]:
                    observations.append(
                        f"Critical: Disk usage spike detected on LG/Controller hosts (>=95%, including possible 100% spikes): {', '.join(sorted(set(resource_result['critical_disk_hosts'])))}."
                    )

    observations.append(
        "Scope note: These CPU/Memory/Disk observations apply to Load Generator and Controller machines only; server-side application resource metrics were not provided in this dataset."
    )

    return {
        "connections": connection_result,
        "resources": resource_result,
        "resource_table": sorted(
            resource_table,
            key=lambda row: (
                row.get("cpu_peak_percent") if row.get("cpu_peak_percent") is not None else -1,
                row.get("memory_peak_percent") if row.get("memory_peak_percent") is not None else -1
            ),
            reverse=True
        ),
        "observations": observations
    }


async def load_and_analyze_connection_control_files(
    blob_connection_string: str,
    container_name: str,
    session_id: str,
) -> Dict[str, Any]:
    connections_blob = f'pts/{session_id}/loadrunner/ConnectionsPerSecond.csv'
    resources_blob = f'pts/{session_id}/loadrunner/ControllerandLoadGeneratorsResources.csv'

    result: Dict[str, Any] = {
        "connections_blob": connections_blob,
        "resources_blob": resources_blob,
        "connections_found": False,
        "resources_found": False,
        "connections_columns": [],
        "resources_columns": [],
        "analytics": {},
        "errors": []
    }

    df_connections = pd.DataFrame()
    df_resources = pd.DataFrame()

    try:
        df_connections = await load_csv_from_blob(
            blob_connection_string=blob_connection_string,
            container_name=container_name,
            blob_name=connections_blob
        )
        result["connections_found"] = len(df_connections) > 0
        result["connections_columns"] = df_connections.columns.tolist() if hasattr(df_connections, 'columns') else []
    except Exception as e:
        error_message = _friendly_file_format_error("ConnectionsPerSecond.csv", str(e))
        logger.warning(error_message)
        result["errors"].append(error_message)

    try:
        df_resources = await load_csv_from_blob(
            blob_connection_string=blob_connection_string,
            container_name=container_name,
            blob_name=resources_blob
        )
        result["resources_found"] = len(df_resources) > 0
        result["resources_columns"] = df_resources.columns.tolist() if hasattr(df_resources, 'columns') else []
    except Exception as e:
        error_message = _friendly_file_format_error("ControllerandLoadGeneratorsResources.csv", str(e))
        logger.warning(error_message)
        result["errors"].append(error_message)

    try:
        result["analytics"] = analyze_connection_control_data(df_connections, df_resources)
    except Exception as e:
        analysis_error = _friendly_file_format_error(
            "ConnectionsPerSecond.csv / ControllerandLoadGeneratorsResources.csv",
            f"analysis failed: {e}"
        )
        logger.warning(analysis_error)
        result["errors"].append(analysis_error)
        result["analytics"] = {
            "connections": {},
            "resources": {},
            "resource_table": [],
            "observations": []
        }

    connection_usable = bool(result["analytics"].get("connections", {}).get("filtered_rows", 0))
    resources_usable = bool(result["analytics"].get("resources", {}).get("filtered_rows", 0))

    if result["connections_found"] and not connection_usable:
        warning = _friendly_file_format_error("ConnectionsPerSecond.csv")
        logger.warning(warning)
        result["errors"].append(warning)

    if result["resources_found"] and not resources_usable:
        warning = _friendly_file_format_error("ControllerandLoadGeneratorsResources.csv")
        logger.warning(warning)
        result["errors"].append(warning)

    return result


async def load_sla_from_blob(
    blob_connection_string: str,
    container_name: str,
    blob_name: str,
) -> Dict[str, Any]:
    """
    Load SLA_Limits file (xlsx or csv) from Azure Blob Storage and return a mapping of Transaction Name -> SLA value.
    
    Expected file structure (name-based, order-independent):
    - Transaction Name / Transaction Names
    - URLs / URL
    - Transaction per second / TPS
    - Transaction Success Rate SLA
    - Response time SLA (95th percentile) / Response time SLA

    Falls back to positional mapping only when headers are ambiguous.
    """
    blob_service_client = BlobServiceClient.from_connection_string(blob_connection_string)
    try:
        blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_name)

        stream = io.BytesIO()
        downloader = await blob_client.download_blob()
        data = await downloader.readall()
        stream.write(data)
        stream.seek(0)

        # Determine file type and read accordingly
        if blob_name.lower().endswith('.csv'):
            df = pd.read_csv(stream)
        else:
            # Assume Excel format
            df = pd.read_excel(stream, engine='openpyxl')
        
        logger.info(f"SLA file loaded successfully. Shape: {df.shape}")
        logger.info(f"Columns found: {df.columns.tolist()}")
        logger.info(f"First few rows:\n{df.head()}")
        
        # Normalize column names and detect by semantic header matches first.
        normalized_col_map = {
            col: re.sub(r'[^a-z0-9]+', ' ', str(col).lower()).strip()
            for col in df.columns
        }

        def find_col_by_patterns(pattern_groups: List[List[str]], exclude_terms: Optional[List[str]] = None) -> Optional[str]:
            exclude_terms = exclude_terms or []
            for pattern_terms in pattern_groups:
                for original_col, normalized_col in normalized_col_map.items():
                    if all(term in normalized_col for term in pattern_terms) and not any(ex in normalized_col for ex in exclude_terms):
                        return original_col
            return None

        txn_col = find_col_by_patterns([
            ["transaction", "name"],
            ["transaction", "names"],
            ["transaction"]
        ])

        url_col = find_col_by_patterns([
            ["url"],
            ["urls"],
            ["endpoint"]
        ])

        tps_col = find_col_by_patterns([
            ["transaction", "per", "second"],
            ["tps"],
            ["throughput"]
        ])

        success_rate_sla_col = find_col_by_patterns([
            ["transaction", "success", "rate", "sla"],
            ["success", "rate", "sla"]
        ])

        sla_col = find_col_by_patterns([
            ["response", "time", "sla", "95th", "percentile"],
            ["response", "time", "sla"],
            ["response", "time", "95th"],
            ["response", "time"]
        ], exclude_terms=["transaction", "second", "tps"])

        # Positional fallback for backward compatibility (legacy files without clear headers)
        if txn_col is None and len(df.columns) >= 1:
            txn_col = df.columns[0]
        if tps_col is None and len(df.columns) >= 3:
            tps_col = df.columns[2]
        if sla_col is None:
            if len(df.columns) >= 4:
                sla_col = df.columns[3]
            elif len(df.columns) >= 2:
                sla_col = df.columns[1]
        if url_col is None and len(df.columns) >= 2:
            # Avoid overlapping with detected TPS/SLA columns where possible.
            fallback_url_candidates = [col for col in df.columns if col not in {txn_col, tps_col, sla_col}]
            if fallback_url_candidates:
                url_col = fallback_url_candidates[0]
        
        logger.info(f"Parsing SLA file with columns: {df.columns.tolist()}")
        logger.info(f"Normalized column map: {normalized_col_map}")
        logger.info(f"SLA column mapping -> txn_col={txn_col}, url_col={url_col}, tps_col={tps_col}, sla_col={sla_col}")

        if txn_col is None or sla_col is None:
            logger.error(f"Unable to identify required SLA columns. txn_col={txn_col}, sla_col={sla_col}")
            logger.error(f"Available columns: {df.columns.tolist()}")
            logger.error(f"Please ensure your SLA file has columns for transaction names and response time SLA values")
            return {}
        
        # Create mapping dictionaries for both TPS and Response Time SLA
        sla_dict = {}  # Response time SLA
        tps_dict = {}  # Transaction per second
        success_rate_sla_dict = {}  # Transaction success rate SLA, as a percentage
        url_dict = {}
        
        for _, row in df.iterrows():
            txn_names_raw = row[txn_col]
            tps_value_raw = row[tps_col] if tps_col and tps_col in row.index else None
            sla_value_raw = row[sla_col]
            success_rate_sla_raw = row[success_rate_sla_col] if success_rate_sla_col and success_rate_sla_col in row.index else None
            url_value_raw = row[url_col] if url_col and url_col in row.index else None
            
            if pd.notna(txn_names_raw):
                # Extract numeric value from TPS - keep original if can't parse
                tps_value = None
                if pd.notna(tps_value_raw):
                    try:
                        if isinstance(tps_value_raw, str):
                            match = re.search(r'(\d+(?:\.\d+)?)', tps_value_raw)
                            if match:
                                tps_value = float(match.group(1))
                            else:
                                # Keep original string if no number found
                                tps_value = tps_value_raw
                        else:
                            tps_value = float(tps_value_raw)
                    except (ValueError, TypeError):
                        # Keep original value if conversion fails
                        tps_value = tps_value_raw
                
                # Extract numeric value from Response Time SLA (e.g., "6 sec" -> 6) - keep original if can't parse
                sla_value = None
                if pd.notna(sla_value_raw):
                    try:
                        if isinstance(sla_value_raw, str):
                            match = re.search(r'(\d+(?:\.\d+)?)', sla_value_raw)
                            if match:
                                sla_value = float(match.group(1))
                            else:
                                # Keep original string if no number found
                                sla_value = sla_value_raw
                        else:
                            sla_value = float(sla_value_raw)
                    except (ValueError, TypeError):
                        # Keep original value if conversion fails
                        sla_value = sla_value_raw

                success_rate_sla_value = _parse_percentage(success_rate_sla_raw)
                
                # Parse transaction names - handle merged cells with multiple lines
                txn_names_str = str(txn_names_raw)
                
                # Split by newlines and tabs (Excel merged cells use newlines)
                # Don't split by spaces as transaction names are complete on each line
                lines = txn_names_str.replace('\t', '\n').split('\n')
                all_txn_names = []
                
                for line in lines:
                    line = line.strip()
                    if line:
                        # Transaction names can contain spaces as part of the name
                        # Examples: 
                        #   "VVE_17_ClinicialDirectory FilteredAPIS_04_GetOnCallDepartmentClinicians_FilterRegionMedicalCenterDept"
                        #   "VVE_17_ClinicialDirectory_03_GetMedicalCenters_OnCall_FilterRegion"
                        # 
                        # Strategy: Preserve the entire line as a single transaction name
                        # Only split on newlines/tabs (which separate actual different transactions)
                        # DO NOT split on spaces within the transaction name
                        
                        # Simply add the entire line as a single transaction name
                        all_txn_names.append(line.strip())

                # Parse URLs - handle multiple URLs separated by newlines, tabs, or commas
                all_urls = []
                if pd.notna(url_value_raw):
                    url_str = str(url_value_raw)
                    # Split by newlines, tabs, and commas
                    url_parts = url_str.replace('\t', '\n').replace(',', '\n').split('\n')
                    for url_part in url_parts:
                        url_part = url_part.strip()
                        if url_part:
                            all_urls.append(url_part)

                # Map transaction names to URLs one-to-one
                # If counts match, map 1st txn to 1st URL, 2nd to 2nd, etc.
                # If counts don't match, assign the same URL to all transactions
                for idx, txn_name in enumerate(all_txn_names):
                    if txn_name:  # Skip empty strings
                        if sla_value is not None:
                            sla_dict[txn_name] = sla_value
                        if tps_value is not None:
                            tps_dict[txn_name] = tps_value
                        if success_rate_sla_value is not None:
                            success_rate_sla_dict[txn_name] = success_rate_sla_value
                        
                        # Map URL based on index
                        if all_urls:
                            if len(all_urls) == len(all_txn_names):
                                # One-to-one mapping
                                url_dict[txn_name] = all_urls[idx]
                            else:
                                # Counts don't match - use first URL for all, or cycle through URLs
                                url_dict[txn_name] = all_urls[idx % len(all_urls)]
            
        
        logger.info(
            f"Loaded {len(sla_dict)} response-time SLA entries, "
            f"{len(success_rate_sla_dict)} success-rate SLA entries, "
            f"and {len(tps_dict)} TPS entries from {blob_name}"
        )
        
        # Fill missing SLA/TPS values by finding similar transaction names (prefix matching)
        # This handles rows with empty SLA/TPS columns
        all_transactions = set()
        for _, row in df.iterrows():
            txn_names_raw = row[txn_col]
            if pd.notna(txn_names_raw):
                txn_names_str = str(txn_names_raw)
                lines = txn_names_str.replace('\t', '\n').split('\n')
                for line in lines:
                    line = line.strip()
                    if line:
                        all_transactions.add(line)
        
        # Helper function to extract prefix (first N parts of transaction name)
        def get_txn_prefix(txn_name: str, parts: int = 3) -> str:
            """Extract first N underscore-separated parts or space-separated words"""
            # Try underscore split first
            if '_' in txn_name:
                parts_list = txn_name.split('_')
                return '_'.join(parts_list[:min(parts, len(parts_list))])
            # Fallback to space split
            elif ' ' in txn_name:
                parts_list = txn_name.split()
                return ' '.join(parts_list[:min(parts, len(parts_list))])
            # No delimiter found, return as-is
            return txn_name
        
        # Fill missing SLA values
        transactions_without_sla = all_transactions - set(sla_dict.keys())
        filled_sla_count = 0
        for txn_name in transactions_without_sla:
            prefix = get_txn_prefix(txn_name, parts=3)
            
            # Find transactions with same prefix that have SLA values
            for existing_txn, sla_value in sla_dict.items():
                if get_txn_prefix(existing_txn, parts=3) == prefix:
                    sla_dict[txn_name] = sla_value
                    filled_sla_count += 1
                    logger.info(f"Filled missing SLA for '{txn_name}' using value {sla_value} from similar transaction '{existing_txn}'")
                    break
        
        # Fill missing TPS values
        transactions_without_tps = all_transactions - set(tps_dict.keys())
        filled_tps_count = 0
        for txn_name in transactions_without_tps:
            prefix = get_txn_prefix(txn_name, parts=3)
            
            # Find transactions with same prefix that have TPS values
            for existing_txn, tps_value in tps_dict.items():
                if get_txn_prefix(existing_txn, parts=3) == prefix:
                    tps_dict[txn_name] = tps_value
                    filled_tps_count += 1
                    logger.info(f"Filled missing TPS for '{txn_name}' using value {tps_value} from similar transaction '{existing_txn}'")
                    break

        transactions_without_success_rate_sla = all_transactions - set(success_rate_sla_dict.keys())
        filled_success_rate_sla_count = 0
        for txn_name in transactions_without_success_rate_sla:
            prefix = get_txn_prefix(txn_name, parts=3)
            for existing_txn, success_rate_sla_value in success_rate_sla_dict.items():
                if get_txn_prefix(existing_txn, parts=3) == prefix:
                    success_rate_sla_dict[txn_name] = success_rate_sla_value
                    filled_success_rate_sla_count += 1
                    break
        
        if filled_sla_count > 0 or filled_tps_count > 0 or filled_success_rate_sla_count > 0:
            logger.info(
                f"Auto-filled {filled_sla_count} missing response-time SLA values, "
                f"{filled_tps_count} TPS values, and {filled_success_rate_sla_count} "
                "success-rate SLA values based on transaction name similarity"
            )
        
        # Return the per-transaction SLA mappings.
        return {
            "response_time_sla": sla_dict,
            "tps": tps_dict,
            "success_rate_sla": success_rate_sla_dict,
            "url": url_dict
        }
        
    except Exception as e:
        logger.error(_friendly_file_format_error(blob_name.split('/')[-1], str(e)))
        return {}
    finally:
        await blob_service_client.close()


async def load_csv_from_blob(
    blob_connection_string: str,
    container_name: str,
    blob_name: str,
    usecols: List[str] | None = None,
    chunksize: int = 100000,
) -> pd.DataFrame:
    """
    Load a CSV or Excel file from Azure Blob Storage into a pandas DataFrame.

    Handles both CSV and Excel (.xlsx, .xls) formats.
    Uses chunked read for CSVs to keep memory under control for large files.
    """
    blob_service_client = BlobServiceClient.from_connection_string(blob_connection_string)
    try:
        blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_name)

        stream = io.BytesIO()
        downloader = await blob_client.download_blob()
        data = await downloader.readall()
        stream.write(data)
        stream.seek(0)

        # Check if file is Excel or CSV based on blob name
        file_ext = blob_name.lower().split('.')[-1]
        
        if file_ext in ['xlsx', 'xls']:
            # Excel file - use read_excel
            logger.info(f"Loading Excel file: {blob_name}")
            try:
                df = pd.read_excel(stream, engine='openpyxl', usecols=usecols)
                logger.info(f"Successfully loaded Excel file with columns: {df.columns.tolist()}")
                # Strip whitespace from column names
                df.columns = df.columns.str.strip()
                return df
            except Exception as e:
                logger.error(_friendly_file_format_error(blob_name.split('/')[-1], str(e)))
                raise
        else:
            # CSV file - use original CSV loading logic
            # Try different encodings
            encodings = ['utf-8', 'latin-1', 'windows-1252', 'iso-8859-1']
            df_chunks: List[pd.DataFrame] = []
            
            for encoding in encodings:
                try:
                    stream.seek(0)  # Reset stream position
                    for chunk in pd.read_csv(
                        stream, 
                        usecols=usecols, 
                        chunksize=chunksize, 
                        encoding=encoding,
                        on_bad_lines='skip',  # Skip bad lines instead of failing
                        engine='python'  # Use python engine for more flexibility
                    ):
                        df_chunks.append(chunk)
                    logger.info(f"Successfully loaded CSV with {encoding} encoding")
                    break
                except (UnicodeDecodeError, UnicodeError):
                    df_chunks = []  # Clear any partial chunks
                    if encoding == encodings[-1]:
                        # Last encoding failed, raise error
                        raise
                    continue
                except Exception as e:
                    # Try without engine specification
                    try:
                        stream.seek(0)
                        df_chunks = []
                        for chunk in pd.read_csv(
                            stream, 
                            usecols=usecols, 
                            chunksize=chunksize, 
                            encoding=encoding,
                            on_bad_lines='skip'
                        ):
                            df_chunks.append(chunk)
                        logger.info(f"Successfully loaded CSV with {encoding} encoding (default engine)")
                        break
                    except:
                        df_chunks = []
                        if encoding == encodings[-1]:
                            raise
                        continue

            df = pd.concat(df_chunks, ignore_index=True)
            del df_chunks
            gc.collect()
            return df
    finally:
        await blob_service_client.close()


def _detect_header_row(ws) -> int:
    """Precise detection: 'Transaction Name' in column 0 + metrics headers."""
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if (row and len(row) >= 8 and 
            row[0] and "transaction" in str(row[0]).lower() and  # Column 0 ONLY
            any(re.search(r"min|avg|max|std|95|pass|fail", str(c).lower()) 
                for c in row[1:8])):  # Metrics in cols 1-7
            logger.info(f"✓ Transaction table at row {i}: { [str(c)[:30] for c in row[:8]] }")
            return i
    raise ValueError("No transaction table found")

def _detect_target_cols(headers: List[str], target_cols: Optional[List[str]] = None) -> List[str]:
    """Detects columns by regex, maps to canonical names.
    
    Handles flexible percentile columns with ANY percentile number (50/75/90/95/99/etc.)
    and any format (Percent/Percentile/%ile/pct). Standardizes to 'XX Percent' format.
    
    Examples:
        "95 Percent" → "95 Percent"
        "90th Percentile" → "90 Percent"
        "75%ile" → "75 Percent"
        "50 pct" → "50 Percent"
    """
    patterns = {
        "Transaction Name": r"transaction",
        "Minimum": r"min(?!ute)",  # Avoid matching 'minute'
        "Average": r"(avg|average)",
        "Maximum": r"max(?!imize)",  # Avoid matching 'maximize'
        "Std. Deviation": r"(std|deviation|stddev)",
        "Pass": r"pass(?!word)",  # Avoid matching 'password'
        "Fail": r"fail|error(?!.*(rate|count))",  # Avoid matching 'error rate'
        "Stop": r"(stop|thru)"
    }
    
    clean_headers = [str(h).replace('\xa0', ' ').replace('\u00a0', ' ').strip().lower() 
                     for h in headers if h]
    
    chosen = []
    used = set()
    
    # First, look for percentile columns with flexible patterns (ANY number: 50/75/90/95/99/etc. Percent/Percentile)
    percentile_pattern = r'(\d+)\s*(percent|percentile|%ile|pct|th)'
    for idx, h_clean in enumerate(clean_headers):
        if idx in used:
            continue
        match = re.search(percentile_pattern, h_clean)
        if match:
            percentile_value = match.group(1)  # e.g., '50', '75', '90', '95', '99'
            chosen.append(f"{percentile_value} Percent")  # Standardize to 'XX Percent'
            used.add(idx)
            logger.info(f"✓ '{percentile_value} Percent' → '{headers[idx]}'")
            break
    
    # Then detect other columns
    for canonical, pat in patterns.items():
        for idx, h_clean in enumerate(clean_headers):
            if idx in used:
                continue
            if re.search(pat, h_clean):
                chosen.append(canonical)
                used.add(idx)
                logger.info(f"✓ '{canonical}' → '{headers[idx]}'")
                break
    
    logger.info(f"Detected columns: {chosen}")
    return chosen

def _parse_excel_transaction_table(stream: io.BytesIO, target_cols=None) -> pd.DataFrame:
    wb = load_workbook(stream, data_only=True)
    ws = wb.active

    # FIXED: Precise header detection
    header_row_idx = _detect_header_row(ws)
    rows = list(ws.iter_rows(values_only=True))

    raw_headers = rows[header_row_idx]
    headers = [str(h).replace('\xa0', ' ').replace('\u00a0', ' ').strip() if h else "" 
               for h in raw_headers]
    
    logger.info(f"Headers: {headers[:8]}")  # First 8 columns

    selected = _detect_target_cols(headers, target_cols)
    if len(selected) < 3:  # Need at least Trans Name + metrics
        raise ValueError(f"Too few columns matched ({len(selected)}). Headers: {headers}")

    # Canonical → index map
    name_to_idx = {}
    for canon in selected:
        clean_canon = re.sub(r'[^\w]', '', canon.lower())  # 'minimum'
        matched = False
        for j, h in enumerate(headers):
            clean_h = re.sub(r'[^\w]', '', str(h).lower())  # 'minimum'
            if clean_canon == clean_h or clean_canon in clean_h:
                name_to_idx[canon] = j
                logger.debug(f"✓ '{canon}' → col{j}: '{headers[j]}'")
                matched = True
                break
        if not matched:
            logger.error(f"✗ No match for '{canon}' in headers: {headers[:10]}")
            raise KeyError(canon)

    # Extract data (improved stop conditions)
    data = []
    for row in rows[header_row_idx + 1:]:
        row_strs = [str(v).lower().strip() if v else "" for v in row]
        if (all(v == "" for v in row_strs[:len(selected)]) or 
            any(word in " ".join(row_strs) for word in ["total throughput", "http responses", "passed transactions"])):
            break
        data_row = [row[name_to_idx[c]] if name_to_idx[c] < len(row) else None for c in selected]
        data.append(data_row)

    df = pd.DataFrame(data, columns=selected)
    return df.dropna(how="all")


async def load_table_from_blob(
    blob_connection_string: str,
    container_name: str,
    blob_name: str,
    target_cols: Optional[List[str]] = None,
    chunksize: int = 100000,
) -> pd.DataFrame:
    """
    Load CSV or Excel from Azure Blob.
    For CSV: same as old load_csv_from_blob.
    For Excel: detect Transaction table and target_cols.
    """
    blob_service_client = BlobServiceClient.from_connection_string(blob_connection_string)
    try:
        blob_client = blob_service_client.get_blob_client(container=container_name,
                                                          blob=blob_name)

        stream = io.BytesIO()
        downloader = await blob_client.download_blob()
        data = await downloader.readall()
        stream.write(data)
        stream.seek(0)

        file_ext = blob_name.lower().split(".")[-1]

        # Excel path: parse transaction table
        if file_ext in ["xlsx", "xls"]:
            logger.info(f"Loading Excel file (transaction table): {blob_name}")
            try:
                df = _parse_excel_transaction_table(stream, target_cols)
                logger.info(f"Successfully loaded Excel transaction table with shape: {df.head()}")
                logger.info(f"Loaded Excel transaction table with columns: {df.columns.tolist()}")
                return df
            except Exception as e:
                logger.error(_friendly_file_format_error(blob_name.split("/")[-1], str(e)))
                raise

        # CSV path: keep old behavior
        encodings = ["utf-8", "latin-1", "windows-1252", "iso-8859-1"]
        df_chunks: List[pd.DataFrame] = []

        for encoding in encodings:
            try:
                stream.seek(0)
                for chunk in pd.read_csv(
                    stream,
                    usecols=target_cols,
                    chunksize=chunksize,
                    encoding=encoding,
                    on_bad_lines="skip",
                    engine="python",
                ):
                    df_chunks.append(chunk)
                logger.info(f"Successfully loaded CSV with {encoding} encoding")
                break
            except (UnicodeDecodeError, UnicodeError):
                df_chunks = []
                if encoding == encodings[-1]:
                    raise
                continue
            except Exception:
                try:
                    stream.seek(0)
                    df_chunks = []
                    for chunk in pd.read_csv(
                        stream,
                        usecols=target_cols,
                        chunksize=chunksize,
                        encoding=encoding,
                        on_bad_lines="skip",
                    ):
                        df_chunks.append(chunk)
                    logger.info(f"Successfully loaded CSV with {encoding} encoding (default engine)")
                    break
                except Exception:
                    df_chunks = []
                    if encoding == encodings[-1]:
                        raise
                    continue

        df = pd.concat(df_chunks, ignore_index=True)
        del df_chunks
        gc.collect()
        return df
    finally:
        await blob_service_client.close()       


async def parse_blob_transactions(
    connection_str: str,
    container_name: str,
    blob_name: str,
    target_cols: Optional[List[str]] = None,
    sheet_idx: int = 0
) -> pd.DataFrame:
    """
    Read Excel from Azure Blob, detect/parse transaction table.
    
    Args:
        connection_str: Azure storage connection string
        container_name: Blob container
        blob_name: Excel file path in blob
        target_cols: Optional list to match; auto-detects if None
        sheet_idx: Sheet index (0-first)
    
    Returns: Clean DataFrame with target columns only
    """
    # Download blob bytes
    blob_service = BlobServiceClient.from_connection_string(connection_str)
    blob_client = blob_service.get_blob_client(container=container_name, blob=blob_name)
    blob_bytes = blob_client.download_blob().content_as_bytes()
    
    # Load workbook from bytes
    wb = openpyxl.load_workbook(BytesIO(blob_bytes), data_only=True)
    ws = wb.worksheets[sheet_idx]
    
    # Collect data as 2D list
    data = [[cell.value for cell in row] for row in ws.rows]
    
    # Detect header row with 'Transaction Name'
    header_row_idx = next((i for i, row in enumerate(data) if row and any('transaction' in str(c).lower() for c in row)), None)
    if header_row_idx is None:
        raise ValueError("No 'Transaction Name' header found")
    
    headers = [str(h).strip() for h in data[header_row_idx] if h]
    
    # Get/detect target columns
    if target_cols is None:
        target_cols = get_target_cols_from_headers(headers)
    else:
        # Validate/match provided cols
        target_cols = match_columns(headers, target_cols)
    
    # Extract table data until empty section
    table_data = []
    for row_idx in range(header_row_idx + 1, min(header_row_idx + 101, len(data))):  # Limit rows
        row_vals = data[row_idx]
        if not row_vals or all(str(v).strip() == '' for v in row_vals[:len(headers)]):
            break
        row_subset = [row_vals[col_idx] for col_idx in [headers.index(c) for c in target_cols if c in headers]]
        table_data.append(row_subset)
    
    df = pd.DataFrame(table_data, columns=target_cols)
    return df.dropna(how='all')

def get_target_cols_from_headers(headers: List[str]) -> List[str]:
    """Auto-detect standard LoadRunner transaction columns."""
    patterns = {
        'Transaction Name': r'transaction',
        'Minimum': r'min(?:imum)?',
        'Average': r'avg(?:erage)?',
        'Maximum': r'max(?:imum)?',
        'Std. Deviation': r'std\.?\s*dev|standard?deviation',
        '95 Percent': r'95\s*percent|95th',
        'Pass': r'pass',
        'Fail': r'fail',
        'Stop': r'stop'
    }
    detected = []
    for canonical, pat in patterns.items():
        for h in headers:
            if re.search(pat, str(h).lower()):
                detected.append(canonical)
                break
    return detected

def match_columns(headers: List[str], target_cols: List[str]) -> List[str]:
    """Fuzzy-match provided target_cols to headers."""
    matched = []
    for target in target_cols:
        for h in headers:
            if target.lower() in str(h).lower():
                matched.append(target)
                break
        else:
            print(f"Warning: No match for '{target}'")
    return matched


def _calculate_overall_sla_status(
    response_time_sla: Any,
    response_time_sla_met: str,
    expected_tps: Any,
    tps_met: str,
    success_rate_sla: Any,
    success_rate_sla_met: str,
) -> str:
    checks = []
    if response_time_sla is not None and response_time_sla != 0:
        checks.append(response_time_sla_met)
    try:
        if expected_tps is not None and float(expected_tps) > 0:
            checks.append(tps_met)
    except (TypeError, ValueError):
        pass
    if success_rate_sla is not None and success_rate_sla > 0:
        checks.append(success_rate_sla_met)

    if "No" in checks:
        return "No"
    if checks and all(check == "Yes" for check in checks):
        return "Yes"
    return "N/A"


def analyze_loadrunner_csv(
    df: pd.DataFrame, 
    expected_throughput: float,
    sla_data: Optional[Dict[str, Any]] = None,
    is_steady_state: bool = False
) -> Dict[str, Dict[str, Any]]:
    """
    Compute per‑transaction summary stats for a single LoadRunner CSV DataFrame.
    
    Parameters
    ----------
    df : pd.DataFrame
        LoadRunner CSV data
    expected_throughput : float
        Default expected TPS (fallback if not in SLA data)
    sla_data : Optional[Dict[str, Any]]
        Dictionary with response-time SLA, success-rate SLA, TPS, and URL mappings
    is_steady_state : bool
        If True, data is from SteadyStateSummary.csv (different column structure)
    """
    summary: Dict[str, Dict[str, Any]] = {}

    # Transactions to exclude from analysis
    EXCLUDED_TRANSACTIONS = {
        "Action_Transaction",
        "InviteCall_Transaction",
        "StatusCall_Transaction",
        "vuser_end_Transaction",
        "vuser_init_Transaction"
    }

    tx_name_col = "Transaction Name"
    
    # Extract SLA dictionaries
    response_time_sla_dict = sla_data.get("response_time_sla", {}) if sla_data else {}
    tps_dict = sla_data.get("tps", {}) if sla_data else {}
    success_rate_sla_dict = sla_data.get("success_rate_sla", {}) if sla_data else {}
    url_dict = sla_data.get("url", {}) if sla_data else {}
    acceptable_error_rate_dict = sla_data.get("acceptable_error_rate", {}) if sla_data else {}
    
    # Helper function to safely convert string/numeric values with commas to float
    def safe_float(value):
        """Convert value to float, handling commas and strings."""
        if pd.isna(value) or value is None or str(value).strip() == '':
            return None
        try:
            # Handle string with commas or regular numbers
            return float(str(value).replace(',', '').strip())
        except (ValueError, TypeError):
            logger.warning(f"Could not convert '{value}' to float")
            return None
    
    # Helper function to safely convert string/numeric values with commas to int
    def safe_int(value):
        """Convert value to int, handling commas and strings."""
        if pd.isna(value) or value is None or str(value).strip() == '':
            return 0
        try:
            # Handle string with commas or regular numbers
            return int(float(str(value).replace(',', '').strip()))
        except (ValueError, TypeError):
            logger.warning(f"Could not convert '{value}' to int, defaulting to 0")
            return 0

    if is_steady_state:
        # SteadyStateSummary.csv has pre-calculated statistics
        logger.info(f"[ANALYZE] Processing steady state data with {len(df)} transactions")
        
        # Find the percentile column dynamically (works with ANY percentile: 50, 75, 90, 95, 99, etc.)
        percentile_col = None
        percentile_value = 95  # default fallback
        for col in df.columns:
            col_lower = str(col).lower()
            # Check for both 'percent' and 'percentile' keywords
            if 'percent' in col_lower or 'percentile' in col_lower:
                # Extract ANY percentile number (e.g., 50, 75, 80, 90, 95, 99)
                match = re.search(r'(\d+)', str(col))
                if match:
                    percentile_value = int(match.group(1))
                    percentile_col = col
                    logger.info(f"[ANALYZE] Found percentile column: '{col}' (p{percentile_value})")
                    break
        
        if not percentile_col:
            logger.warning(f"[ANALYZE] No percentile column found, will try standard column names")
        
        for _, row in df.iterrows():
            txn_name = row[tx_name_col]
            
            # Skip excluded transactions
            if txn_name in EXCLUDED_TRANSACTIONS:
                logger.info(f"Skipping excluded transaction: {txn_name}")
                continue
            
            # Get SLA values for this transaction
            sla_value = response_time_sla_dict.get(txn_name) if response_time_sla_dict else None
            success_rate_sla = success_rate_sla_dict.get(txn_name) if success_rate_sla_dict else None
            if tps_dict and txn_name in tps_dict:
                    expected_tps = tps_dict[txn_name]
            else:
                    expected_tps = "N/A"
            url_value = url_dict.get(txn_name) if url_dict else None
            
            # Read pre-calculated stats from file - handle both strings and numbers with commas
            pass_count = safe_int(row.get("Pass", 0))
            fail_count = safe_int(row.get("Fail", 0))
            
            # Calculate error rate and status
            total_txns = pass_count + fail_count
            error_rate = (fail_count / total_txns * 100) if total_txns > 0 else 0.0
            transaction_success_rate = (pass_count / total_txns * 100) if total_txns > 0 else None
            success_rate_sla_met = (
                "N/A" if success_rate_sla is None or transaction_success_rate is None
                else "Yes" if transaction_success_rate >= success_rate_sla
                else "No"
            )
            
            # Get acceptable error rate threshold (default 2%)
            acceptable_error_rate = acceptable_error_rate_dict.get(txn_name, 2.0)
            
            # Classify error status
            if error_rate > 5.0 or error_rate > (2 * acceptable_error_rate):
                error_status = "Critical"
                error_severity = "High"
            elif error_rate > acceptable_error_rate:
                error_status = "Warning"
                error_severity = "Medium"
            else:
                error_status = "OK"
                error_severity = "Low"
            
            # Calculate error deviation
            if error_rate > acceptable_error_rate:
                error_deviation = f"+{(error_rate - acceptable_error_rate):.2f}%"
            else:
                error_deviation = "-"
            
            # Calculate TPS compliance metrics
            achieved_tps = pass_count / 3600
            try:
                exp_tps_numeric = float(expected_tps)
                tps_met = "Yes" if achieved_tps >= exp_tps_numeric else "No"
                tps_deviation = "" if tps_met == "Yes" else f"{((achieved_tps - exp_tps_numeric) / exp_tps_numeric * 100):.1f}%" if exp_tps_numeric > 0 else "N/A"
            except (TypeError, ValueError):
                tps_met = "N/A"
                tps_deviation = "N/A"
            
            # Calculate Response Time SLA compliance metrics
            # Try to get percentile value from the detected column, fall back to any percentile column
            pX_response = None
            if percentile_col:
                pX_response = safe_float(row.get(percentile_col))
            
            # Fallback: search for ANY percentile column in the row if primary detection failed
            if pX_response is None:
                for col_name in row.index:
                    col_lower = str(col_name).lower()
                    # Check if column contains 'percent' or 'percentile' and a number
                    if ('percent' in col_lower or 'percentile' in col_lower) and re.search(r'\d+', col_lower):
                        pX_response = safe_float(row.get(col_name))
                        if pX_response is not None:
                            logger.debug(f"[ANALYZE] Using fallback percentile column '{col_name}' for transaction '{txn_name}'")
                            break
            
            response_time_sla_met = "Yes" if (sla_value and pX_response and pX_response <= sla_value) else "No" if sla_value else "N/A"
            response_time_sla_deviation = "" if response_time_sla_met == "Yes" else f"+{(pX_response - sla_value):.3f}s" if (sla_value and pX_response and pX_response > sla_value) else "N/A"
            
            # Calculate overall SLA Met across every configured threshold.
            sla_met = _calculate_overall_sla_status(
                sla_value,
                response_time_sla_met,
                expected_tps,
                tps_met,
                success_rate_sla,
                success_rate_sla_met,
            )
            
            # Determine the percentile key to use (standardize to "XX Percent" format)
            percentile_key = f"{percentile_value} Percent" if percentile_col else "95 Percent"
            
            txn_summary = {
                "Response Time SLA": sla_value,
                "Transaction Success Rate SLA": success_rate_sla,
                "Transaction Success Rate": transaction_success_rate,
                "Transaction Success Rate SLA Met": success_rate_sla_met,
                "URL": url_value,
                "Minimum": safe_float(row.get("Minimum")),
                "Average": safe_float(row.get("Average")),
                "Maximum": safe_float(row.get("Maximum")),
                "Std. Deviation": safe_float(row.get("Std. Deviation")),
                percentile_key: pX_response,  # Store with detected percentile column name
                "Pass": pass_count,
                "Fail": fail_count,
                "Stop": safe_int(row.get("Stop")),
                "Total": total_txns,
                "Error_Rate": round(error_rate, 2),
                "Acceptable_Error_Rate": acceptable_error_rate,
                "Error_Status": error_status,
                "Error_Severity": error_severity,
                "Error_Deviation": error_deviation,
                "Expected Throughput in API(TPS)": expected_tps,
                "Achieved Throughput in API(TPS)": achieved_tps,
                "TPS Met": tps_met,
                "TPS Deviation": tps_deviation,
                "Response Time SLA Met": response_time_sla_met,
                "Response Time SLA Deviation": response_time_sla_deviation,
                "SLA Met": sla_met,
            }
            
            summary[txn_name] = txn_summary
        
        logger.info(f"[ANALYZE] ✓ Steady state analysis complete: {len(summary)} transactions processed")
    else:
        # Original AverageTransactionResponseTime.csv processing
        resp_time_col = "Transaction Response Time"
        end_status_col = "Transaction End Status"
        count_col = "Count"
        
        grouped = df.groupby(tx_name_col, as_index=False)

        for _, group in grouped:
            txn_name = group[tx_name_col].iloc[0]
            
            # Skip excluded transactions
            if txn_name in EXCLUDED_TRANSACTIONS:
                logger.info(f"Skipping excluded transaction: {txn_name}")
                continue

            response_times = pd.to_numeric(group[resp_time_col], errors="coerce").dropna()
            counts = group[count_col] if count_col in group else pd.Series([1] * len(group))
            count_sum = int(counts.sum())
            fail_count = int(((group[end_status_col] == "Fail") * counts).sum()) if end_status_col in group else 0
            pass_count = max(count_sum - fail_count, 0)

            # Get SLA values for this transaction
            sla_value = response_time_sla_dict.get(txn_name) if response_time_sla_dict else None
            success_rate_sla = success_rate_sla_dict.get(txn_name) if success_rate_sla_dict else None
            if tps_dict and txn_name in tps_dict:
                    expected_tps = tps_dict[txn_name]
            else:
                    expected_tps = "N/A"
            url_value = url_dict.get(txn_name) if url_dict else None
            
            # Calculate error rate and status
            total_txns = count_sum
            error_rate = (fail_count / total_txns * 100) if total_txns > 0 else 0.0
            transaction_success_rate = (pass_count / total_txns * 100) if total_txns > 0 else None
            success_rate_sla_met = (
                "N/A" if success_rate_sla is None or transaction_success_rate is None
                else "Yes" if transaction_success_rate >= success_rate_sla
                else "No"
            )
            
            # Get acceptable error rate threshold (default 2%)
            acceptable_error_rate = acceptable_error_rate_dict.get(txn_name, 2.0)
            
            # Classify error status
            if error_rate > 5.0 or error_rate > (2 * acceptable_error_rate):
                error_status = "Critical"
                error_severity = "High"
            elif error_rate > acceptable_error_rate:
                error_status = "Warning"
                error_severity = "Medium"
            else:
                error_status = "OK"
                error_severity = "Low"
            
            # Calculate error deviation
            if error_rate > acceptable_error_rate:
                error_deviation = f"+{(error_rate - acceptable_error_rate):.2f}%"
            else:
                error_deviation = "-"
            
            # Calculate TPS compliance metrics
            achieved_tps = float(pass_count / 3600)
            try:
                exp_tps_numeric = float(expected_tps)
                tps_met = "Yes" if achieved_tps >= exp_tps_numeric else "No"
                tps_deviation = "" if tps_met == "Yes" else f"{((achieved_tps - exp_tps_numeric) / exp_tps_numeric * 100):.1f}%" if exp_tps_numeric > 0 else "N/A"
            except (TypeError, ValueError):
                tps_met = "N/A"
                tps_deviation = "N/A"
            
            # Calculate Response Time SLA compliance metrics
            p95_response = float(np.percentile(response_times, 95)) if not response_times.empty else None
            response_time_sla_met = "Yes" if (sla_value and p95_response and p95_response <= sla_value) else "No" if sla_value else "N/A"
            response_time_sla_deviation = "" if response_time_sla_met == "Yes" else f"+{(p95_response - sla_value):.3f}s" if (sla_value and p95_response and p95_response > sla_value) else "N/A"
            
            # Calculate overall SLA Met across every configured threshold.
            sla_met = _calculate_overall_sla_status(
                sla_value,
                response_time_sla_met,
                expected_tps,
                tps_met,
                success_rate_sla,
                success_rate_sla_met,
            )

            txn_summary = {
                "Response Time SLA": sla_value,
                "Transaction Success Rate SLA": success_rate_sla,
                "Transaction Success Rate": transaction_success_rate,
                "Transaction Success Rate SLA Met": success_rate_sla_met,
                "URL": url_value,
                "Minimum": float(response_times.min()) if not response_times.empty else None,
                "Average": float(response_times.mean()) if not response_times.empty else None,
                "Maximum": float(response_times.max()) if not response_times.empty else None,
                "Std. Deviation": float(response_times.std(ddof=0)) if not response_times.empty else None,
                "95 Percent": p95_response,
                "Pass": pass_count,
                "Fail": fail_count,
                "Stop": int(((group[end_status_col] == "Stop") * counts).sum()) if end_status_col in group else 0,
                "Total": total_txns,
                "Error_Rate": round(error_rate, 2),
                "Acceptable_Error_Rate": acceptable_error_rate,
                "Error_Status": error_status,
                "Error_Severity": error_severity,
                "Error_Deviation": error_deviation,
                "Expected Throughput in API(TPS)": expected_tps,
                "Achieved Throughput in API(TPS)": achieved_tps,
                "TPS Met": tps_met,
                "TPS Deviation": tps_deviation,
                "Response Time SLA Met": response_time_sla_met,
                "Response Time SLA Deviation": response_time_sla_deviation,
                "SLA Met": sla_met,
            }

            summary[txn_name] = txn_summary

            del group

        del df
        gc.collect()
    
    return summary


async def summarize_blob_csv(
    blob_conn_str: str,
    container: str,
    blob: str,
    expected_tps: float,
) -> str:
    """
    Convenience helper: summarize a single blob and return JSON string.
    Mostly useful for debugging or ad hoc tools.
    """
    needed_columns = [
        "Transaction Name",
        "Transaction Response Time",
        "Transaction End Status",
        "Count",
    ]
    df = await load_csv_from_blob(blob_conn_str, container, blob, usecols=needed_columns)
    summary = analyze_loadrunner_csv(df, expected_tps)
    return json.dumps(summary, indent=2)


async def list_blob_folders(connection_string: str, container_name: str, delimiter: str = "/") -> List[str]:
    """
    Utility to list top-level 'folders' in a container, if needed.
    """
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
    try:
        container_client = blob_service_client.get_container_client(container_name)
        blobs = container_client.list_blobs()

        folders = set()
        async for blob in blobs:
            if delimiter in blob.name:
                prefix = blob.name.split(delimiter)[0]
                folders.add(prefix)
        return list(folders)
    finally:
        await blob_service_client.close()


def _compare_steady_vs_full(
    steady_state_summary: Dict[str, Dict[str, Any]],
    full_duration_summary: Dict[str, Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Compare steady state vs full duration test results to identify issues outside steady state.
    
    Parameters
    ----------
    steady_state_summary : Dict[str, Dict[str, Any]]
        Transaction summaries from steady state period
    full_duration_summary : Dict[str, Dict[str, Any]]
        Transaction summaries from full test duration
        
    Returns
    -------
    Dict[str, Any]
        Comparison results with differences and issue flags
    """
    comparison = {
        "has_issues_outside_steady_state": False,
        "transactions_with_differences": [],
        "overall_summary": {
            "steady_state_avg_error_rate": 0.0,
            "full_duration_avg_error_rate": 0.0,
            "steady_state_avg_response_time": 0.0,
            "full_duration_avg_response_time": 0.0,
        }
    }
    
    if not steady_state_summary or not full_duration_summary:
        return comparison
    
    # Detect percentile column from the data (check both summaries)
    percentile_key = "95 Percent"  # default
    if steady_state_summary:
        sample_txn = next(iter(steady_state_summary.values()))
        for key in sample_txn.keys():
            if 'percent' in str(key).lower() or 'percentile' in str(key).lower():
                if re.search(r'\\d+', str(key)):
                    percentile_key = key
                    break
    
    # Compare each transaction
    all_txn_names = set(steady_state_summary.keys()) | set(full_duration_summary.keys())
    
    steady_error_rates = []
    full_error_rates = []
    steady_response_times = []
    full_response_times = []
    
    for txn_name in all_txn_names:
        steady_metrics = steady_state_summary.get(txn_name, {})
        full_metrics = full_duration_summary.get(txn_name, {})
        
        # Skip if transaction not in both
        if not steady_metrics or not full_metrics:
            continue
        
        # Extract metrics (use detected percentile key)
        steady_error_rate = steady_metrics.get("Error_Rate", 0.0)
        full_error_rate = full_metrics.get("Error_Rate", 0.0)
        steady_p95 = steady_metrics.get(percentile_key, 0.0) or 0.0
        full_p95 = full_metrics.get(percentile_key, 0.0) or 0.0
        steady_tps = steady_metrics.get("Achieved Throughput in API(TPS)", 0.0)
        full_tps = full_metrics.get("Achieved Throughput in API(TPS)", 0.0)
        
        # Calculate differences
        error_rate_diff = full_error_rate - steady_error_rate
        response_time_diff = full_p95 - steady_p95
        response_time_pct_diff = ((full_p95 - steady_p95) / steady_p95 * 100) if steady_p95 > 0 else 0
        tps_diff = full_tps - steady_tps
        tps_pct_diff = ((full_tps - steady_tps) / steady_tps * 100) if steady_tps > 0 else 0
        
        # Track for overall averages
        steady_error_rates.append(steady_error_rate)
        full_error_rates.append(full_error_rate)
        steady_response_times.append(steady_p95)
        full_response_times.append(full_p95)
        
        # Identify significant differences
        has_issue = False
        issues = []
        
        # Error rate increased by more than 1%
        if error_rate_diff > 1.0:
            has_issue = True
            issues.append(f"Error rate increased by {error_rate_diff:.2f}% (Steady: {steady_error_rate:.2f}%, Full: {full_error_rate:.2f}%)")
        
        # Response time increased by more than 10%
        if response_time_pct_diff > 10.0:
            has_issue = True
            # Extract percentile number for display
            percentile_num = re.search(r'(\d+)', percentile_key)
            percentile_display = f"{percentile_num.group(1)}th percentile" if percentile_num else "95th percentile"
            issues.append(f"Response time ({percentile_display}) increased by {response_time_pct_diff:.1f}% (Steady: {steady_p95:.3f}s, Full: {full_p95:.3f}s)")
        
        # TPS decreased by more than 10%
        if tps_pct_diff < -10.0:
            has_issue = True
            issues.append(f"Throughput decreased by {abs(tps_pct_diff):.1f}% (Steady: {steady_tps:.2f}, Full: {full_tps:.2f})")
        
        if has_issue:
            comparison["has_issues_outside_steady_state"] = True
            comparison["transactions_with_differences"].append({
                "transaction": txn_name,
                "error_rate_diff": round(error_rate_diff, 2),
                "response_time_diff": round(response_time_diff, 3),
                "response_time_pct_diff": round(response_time_pct_diff, 1),
                "tps_diff": round(tps_diff, 2),
                "tps_pct_diff": round(tps_pct_diff, 1),
                "issues": issues,
                "steady_state": {
                    "error_rate": steady_error_rate,
                    "p95_response_time": steady_p95,
                    "tps": steady_tps
                },
                "full_duration": {
                    "error_rate": full_error_rate,
                    "p95_response_time": full_p95,
                    "tps": full_tps
                }
            })
    
    # Calculate overall averages
    if steady_error_rates:
        comparison["overall_summary"]["steady_state_avg_error_rate"] = round(sum(steady_error_rates) / len(steady_error_rates), 2)
        comparison["overall_summary"]["full_duration_avg_error_rate"] = round(sum(full_error_rates) / len(full_error_rates), 2)
    
    if steady_response_times:
        comparison["overall_summary"]["steady_state_avg_response_time"] = round(sum(steady_response_times) / len(steady_response_times), 3)
        comparison["overall_summary"]["full_duration_avg_response_time"] = round(sum(full_response_times) / len(full_response_times), 3)
    
    # Determine issue description using rule-based logic (fast)
    if comparison["has_issues_outside_steady_state"]:
        issue_count = len(comparison["transactions_with_differences"])
        if comparison["overall_summary"]["full_duration_avg_error_rate"] > comparison["overall_summary"]["steady_state_avg_error_rate"] + 1.0:
            comparison["issue_description"] = f"Higher error rates detected during ramp-up/ramp-down periods ({issue_count} transactions affected)"
        elif comparison["overall_summary"]["full_duration_avg_response_time"] > comparison["overall_summary"]["steady_state_avg_response_time"] * 1.1:
            comparison["issue_description"] = f"Performance degradation during ramp-up/ramp-down periods ({issue_count} transactions affected)"
        else:
            comparison["issue_description"] = f"Performance issues detected outside steady state period ({issue_count} transactions affected)"
    else:
        comparison["issue_description"] = "No significant differences between steady state and full duration"
    
    logger.info(f"Rule-based comparison: {comparison['issue_description']}")
    
    return comparison


async def _analyze_comparison_with_llm(comparison_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Use LLM to provide deeper analysis of steady state vs full duration comparison.
    
    This function takes the rule-based comparison results and uses an LLM to:
    - Identify root causes and patterns
    - Provide context-aware recommendations
    - Highlight the most significant transaction differences
    - Confirm whether steady state reflects overall test performance
    
    Parameters
    ----------
    comparison_data : Dict[str, Any]
        Comparison results from _compare_steady_vs_full()
        
    Returns
    -------
    Dict[str, Any]
        Enhanced comparison with LLM analysis added to comparison_data["llm_analysis"]
    """
    try:
        from app.pts.pts_utils import get_llm
        from langchain_core.messages import SystemMessage, HumanMessage
        import json
        
        llm = get_llm()
        if not llm:
            logger.warning("LLM not available, using rule-based analysis only")
            if not comparison_data.get("has_issues_outside_steady_state"):
                comparison_data["llm_analysis"] = {
                    "summary": "Steady state analysis accurately reflects the overall test performance. No significant differences detected.",
                    "key_transactions": [],
                    "root_cause": None,
                    "recommendations": []
                }
            else:
                comparison_data["llm_analysis"] = {
                    "summary": comparison_data.get("issue_description", ""),
                    "key_transactions": [t["transaction"] for t in comparison_data.get("transactions_with_differences", [])[:3]],
                    "root_cause": "LLM unavailable - rule-based classification only",
                    "recommendations": ["Review transaction details manually"]
                }
            return comparison_data
        
        # Always use LLM for analysis, even when no issues detected
        # This ensures consistent messaging about whether steady state reflects overall test
        has_issues = comparison_data.get("has_issues_outside_steady_state", False)
        
        # Always use LLM for analysis, even when no issues detected
        # This ensures consistent messaging about whether steady state reflects overall test
        has_issues = comparison_data.get("has_issues_outside_steady_state", False)
        
        # Prepare data for LLM
        transactions_diff = comparison_data.get("transactions_with_differences", [])
        overall = comparison_data.get("overall_summary", {})
        
        if has_issues:
            # Sort by severity: prioritize error rate issues, then response time, then throughput
            sorted_transactions = sorted(
                transactions_diff,
                key=lambda t: (
                    abs(t.get("error_rate_diff", 0)),  # Highest error rate diff first
                    abs(t.get("response_time_pct_diff", 0)),  # Then response time %
                    abs(t.get("tps_pct_diff", 0))  # Then throughput %
                ),
                reverse=True
            )
            
            # Take top 10 most impacted transactions
            top_transactions = sorted_transactions[:10]
        else:
            # No issues, but still send data to LLM for confirmation
            top_transactions = []
        
        analysis_input = {
            "has_issues": has_issues,
            "overall": {
                "steady_state_avg_error_rate": overall.get("steady_state_avg_error_rate", 0),
                "full_duration_avg_error_rate": overall.get("full_duration_avg_error_rate", 0),
                "steady_state_avg_response_time": overall.get("steady_state_avg_response_time", 0),
                "full_duration_avg_response_time": overall.get("full_duration_avg_response_time", 0),
            },
            "affected_transactions": [
                {
                    "name": t["transaction"],
                    "issues": t["issues"],
                    "error_rate_change": f"+{t['error_rate_diff']:.2f}%" if t['error_rate_diff'] > 0 else f"{t['error_rate_diff']:.2f}%",
                    "response_time_change": f"+{t['response_time_pct_diff']:.1f}%" if t['response_time_pct_diff'] > 0 else f"{t['response_time_pct_diff']:.1f}%",
                    "throughput_change": f"{t['tps_pct_diff']:.1f}%",
                    "steady_state": t["steady_state"],
                    "full_duration": t["full_duration"]
                }
                for t in top_transactions
            ],
            "total_affected_count": len(transactions_diff)
        }
        
        system_prompt = """You are a performance testing expert analyzing LoadRunner test results. Compare steady state performance vs full test duration to identify issues during ramp-up/ramp-down periods.

Analyze the comparison data and provide:
1. A concise summary (1-2 sentences) - MUST explicitly state if steady state reflects overall test or not
2. List of 3-5 most significant transactions (by name only) - if no issues, return empty array
3. Root cause analysis (what's causing the differences) - if no issues, set to null
4. 3-5 actionable recommendations - if no issues, provide general monitoring recommendations

IMPORTANT: Always confirm whether steady state analysis accurately reflects the overall test performance.

Focus on practical insights and patterns. Respond in JSON format:
{
  "summary": "string - must clearly state if steady state reflects overall test",
  "key_transactions": ["txn1", "txn2", "txn3"],
  "root_cause": "string or null",
  "recommendations": ["rec1", "rec2", "rec3"]
}"""

        if has_issues:
            human_prompt = f"""Analyze this performance test comparison between steady state and full duration:

**Overall Metrics:**
- Steady State Avg Error Rate: {analysis_input['overall']['steady_state_avg_error_rate']:.2f}%
- Full Duration Avg Error Rate: {analysis_input['overall']['full_duration_avg_error_rate']:.2f}%
- Steady State Avg Response Time: {analysis_input['overall']['steady_state_avg_response_time']:.3f}s
- Full Duration Avg Response Time: {analysis_input['overall']['full_duration_avg_response_time']:.3f}s

**Transactions with Significant Differences ({analysis_input['total_affected_count']} total):**

{json.dumps(analysis_input['affected_transactions'], indent=2)}

Provide your analysis in JSON format."""
        else:
            human_prompt = f"""Analyze this performance test comparison between steady state and full duration:

**Overall Metrics:**
- Steady State Avg Error Rate: {analysis_input['overall']['steady_state_avg_error_rate']:.2f}%
- Full Duration Avg Error Rate: {analysis_input['overall']['full_duration_avg_error_rate']:.2f}%
- Steady State Avg Response Time: {analysis_input['overall']['steady_state_avg_response_time']:.3f}s
- Full Duration Avg Response Time: {analysis_input['overall']['full_duration_avg_response_time']:.3f}s

**Result:** No significant differences detected between steady state and full duration.

Confirm that steady state analysis accurately reflects the overall test performance and provide monitoring recommendations in JSON format."""

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=human_prompt)
        ]
        
        logger.info("Invoking LLM for comparison analysis...")
        response = await llm.ainvoke(messages)
        
        # Parse LLM response
        response_text = response.content if hasattr(response, 'content') else str(response)
        
        # Extract JSON from markdown code blocks if present
        if "```json" in response_text:
            response_text = response_text.split("```json")[1].split("```")[0].strip()
        elif "```" in response_text:
            response_text = response_text.split("```")[1].split("```")[0].strip()
        
        llm_result = json.loads(response_text)
        
        comparison_data["llm_analysis"] = llm_result
        logger.info(f"LLM analysis complete: {llm_result.get('summary', 'N/A')[:100]}...")
        
    except Exception as e:
        logger.error(f"Error in LLM comparison analysis: {e}")
        comparison_data["llm_analysis"] = {
            "summary": comparison_data.get("issue_description", ""),
            "key_transactions": [t["transaction"] for t in comparison_data.get("transactions_with_differences", [])[:3]],
            "root_cause": f"LLM analysis failed: {str(e)}",
            "recommendations": ["Review transaction details manually", "Check system logs for errors"]
        }
    
    return comparison_data


async def analyze_loadrunner_csv_summary_session(
    session_id: str,
    found_blobs: List[str],
    blob_conn_str: str,
    container: str,
    expected_tps: float = 1.0,
    sla_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Session-level LoadRunner analysis.

    Parameters
    ----------
    session_id : str
        Logical id for this test run (used for trace/logging if needed).
    found_blobs : List[str]
        List of blob names for this session's LoadRunner CSVs.
    blob_conn_str : str
        Azure Blob connection string.
    container : str
        Container name (no slashes).
    expected_tps : float
        SLA / expected throughput.
    sla_data : Optional[Dict[str, Any]]
        Mapping of Transaction Name -> SLA limit value

    Returns
    -------
    Dict[str, Any]
        {
          "per_blob_summaries": { blob_name: { txn_name: metrics, ... }, ... },
          "summary_table": [
              { "Transaction": ..., "Blob": ..., "SLA": ..., "Minimum": ..., "Average": ..., ... },
              ...
          ]
        }
    """
    per_blob_summaries: Dict[str, Dict[str, Any]] = {}
    summary_table: List[Dict[str, Any]] = []

    # Try to load both SteadyStateSummary and FullDurationSummary for comparison
    steady_state_blob = f'pts/{session_id}/loadrunner/SteadyStateSummary.xlsx'
    full_duration_blob = f'pts/{session_id}/loadrunner/FullDurationSummary.xlsx'
    avg_blob = f'pts/{session_id}/loadrunner/AverageTransactionResponseTime.csv'
    
    # Check which files exist
    blob_service_client = BlobServiceClient.from_connection_string(blob_conn_str)
    has_steady_state = False
    has_full_duration = False
    has_average = "AverageTransactionResponseTime.csv" in {
        str(blob).split("/")[-1] for blob in found_blobs
    }
    
    try:
        steady_state_client = blob_service_client.get_blob_client(container=container, blob=steady_state_blob)
        full_duration_client = blob_service_client.get_blob_client(container=container, blob=full_duration_blob)
        
        has_steady_state = await steady_state_client.exists()
        has_full_duration = await full_duration_client.exists()
        
        logger.info(f"File availability - Steady State: {has_steady_state}, Full Duration: {has_full_duration}")
    except Exception as e:
        logger.warning(f"Error checking for summary files: {e}")
    finally:
        await blob_service_client.close()
    
    # Analyze both files if available for comparison
    steady_state_summary = None
    full_duration_summary = None
    comparison_result = None
    
    target_cols = ['Transaction Name', 'Minimum', 'Average', 'Maximum', 'Std. Deviation', '95 Percent', 'Pass', 'Fail', 'Stop']

    if has_steady_state:
        logger.info(f"Analyzing SteadyStateSummary.xlsx for session {session_id}")
        try:
            df_steady = await load_table_from_blob( blob_connection_string=blob_conn_str, 
                                                   container_name=container, blob_name=steady_state_blob, 
                                                   target_cols= target_cols,  chunksize= 100_000)
            df_steady.columns = df_steady.columns.str.strip()
            steady_state_summary = analyze_loadrunner_csv(df_steady, expected_tps, sla_data, is_steady_state=True)
            per_blob_summaries[steady_state_blob] = steady_state_summary
        except Exception as e:
            logger.error(f"SteadyStateSummary.xlsx parsing failed: {e}", exc_info=True)
            raise ValueError(f"SteadyStateSummary.xlsx: {e}") from e
    
    if has_full_duration:
        logger.info(f"Analyzing FullDurationSummary.xlsx for session {session_id}")
        try:
            df_full = await load_table_from_blob( blob_connection_string=blob_conn_str, 
                                                   container_name=container, blob_name =full_duration_blob, 
                                                   target_cols= target_cols,  chunksize= 100_000)
            df_full.columns = df_full.columns.str.strip()
            logger.info(f"FullDurationSummary.xlsx loaded with {len(df_full)} rows")
            full_duration_summary = analyze_loadrunner_csv(df_full, expected_tps, sla_data, is_steady_state=True)
            logger.info(f"FullDurationSummary.xlsx completed")
            per_blob_summaries[full_duration_blob] = full_duration_summary
        except Exception as e:
            logger.error(f"FullDurationSummary.xlsx parsing failed: {e}", exc_info=True)
            raise ValueError(f"FullDurationSummary.xlsx: {e}") from e
    
    # Compare steady state vs full duration if both available
    if steady_state_summary and full_duration_summary:
        logger.info(f"Comparing Steady State vs Full Duration for session {session_id}")
        comparison_result = _compare_steady_vs_full(steady_state_summary, full_duration_summary)
        
        # Enhance with LLM analysis for deeper insights
        logger.info(f"Performing LLM analysis on comparison results...")
        comparison_result = await _analyze_comparison_with_llm(comparison_result)
    
    # Use steady state as primary if available, otherwise full duration, otherwise fall back to average
    # Track which file was used for single-file analysis
    primary_file_used = None
    
    if has_steady_state:
        txn_summary = steady_state_summary
        primary_file_used = "SteadyStateSummary.xlsx"
        logger.info(f"Using SteadyStateSummary as primary analysis")
    elif has_full_duration:
        txn_summary = full_duration_summary
        primary_file_used = "FullDurationSummary.xlsx"
        logger.info(f"Using FullDurationSummary as primary analysis")
    elif has_average:
        primary_file_used = "AverageTransactionResponseTime.csv"
        logger.info(f"No summary files found, using AverageTransactionResponseTime.csv for session {session_id}")
        needed_columns = [
            "Transaction Name",
            "Transaction Response Time",
            "Transaction End Status",
            "Count",
        ]
        try:
            df = await load_csv_from_blob(blob_conn_str, container, avg_blob, usecols=needed_columns)
            txn_summary = analyze_loadrunner_csv(df, expected_tps, sla_data, is_steady_state=False)
            per_blob_summaries[avg_blob] = txn_summary
        except Exception as e:
            logger.error(f"AverageTransactionResponseTime.csv parsing failed: {e}", exc_info=True)
            raise ValueError(f"AverageTransactionResponseTime.csv: {e}") from e
    else:
        available_files = sorted(str(blob).split("/")[-1] for blob in found_blobs)
        raise ValueError(
            "No LoadRunner summary file was found. Expected one of "
            "SteadyStateSummary.xlsx, FullDurationSummary.xlsx, or "
            f"AverageTransactionResponseTime.csv; available files: {available_files}"
        )

    for txn_name, metrics in txn_summary.items():
        row: Dict[str, Any] = {"Transaction": txn_name}
        row.update(metrics)
        summary_table.append(row)

    return {
        "per_blob_summaries": per_blob_summaries,
        "summary_table": summary_table,
        "steady_vs_full_comparison": comparison_result,  # Comparison data if both files exist
        "primary_file_used": primary_file_used,  # Track which file was used (for single-file scenarios)
        "has_steady_state": has_steady_state,
        "has_full_duration": has_full_duration
    }

def build_error_analysis_section(error_df: pd.DataFrame, llm_insights: dict) -> str:
    """
    Build HTML section for error analysis using aggregated error data and LLM insights.
    """
    html = ["<h2>Error Analysis</h2>"]
    html.append(f"<p><strong>Summary:</strong> {llm_insights.get('summary', '')}</p>")
    html.append("<ul>")
    for err in llm_insights.get('key_error_types', []):
        html.append(f"<li>{err}</li>")
    html.append("</ul>")
    html.append(f"<p><strong>Root Cause:</strong> {llm_insights.get('root_cause', '')}</p>")
    html.append("<strong>Recommendations:</strong><ul>")
    for rec in llm_insights.get('recommendations', []):
        html.append(f"<li>{rec}</li>")
    html.append("</ul>")
    # Optionally, show error table
    if not error_df.empty:
        html.append("<h3>Aggregated Error Details</h3>")
        html.append("<table border='1'><tr>")
        for col in error_df.columns:
            html.append(f"<th>{col}</th>")
        html.append("</tr>")
        for _, row in error_df.iterrows():
            html.append("<tr>")
            for col in error_df.columns:
                html.append(f"<td>{row[col]}</td>")
            html.append("</tr>")
        html.append("</table>")
    return "\n".join(html)


def _recover_truncated_json(text: str) -> Optional[dict]:
    """Best-effort parse of a JSON object cut off mid-string by an LLM max_tokens limit.

    Drops the incomplete trailing key/value pair and closes the object.
    """
    candidate = text
    for _ in range(20):
        cut = candidate.rfind('",')
        if cut == -1:
            return None
        candidate = candidate[:cut + 1]
        try:
            return json.loads(candidate + '}')
        except json.JSONDecodeError:
            candidate = candidate[:cut]
    return None


async def analyze_errors_with_llm(error_df: pd.DataFrame) -> dict:
    """
    Send aggregated error data to LLM for insights.
    Returns a dict with summary, key error types, root cause, and recommendations.
    """
    if error_df.empty:
        return {
            "summary": "No errors found in the test run.",
            "key_error_types": [],
            "root_cause": None,
            "bottleneck_identification": "No bottlenecks detected - no errors occurred.",
            "recommendations": []
        }
    
    # Check if this is the "No errors found" placeholder row
    if len(error_df) == 1 and error_df.iloc[0].get("Error Count", 1) == 0:
        return {
            "summary": "No errors found in the test run.",
            "key_error_types": [],
            "root_cause": None,
            "bottleneck_identification": "No bottlenecks detected - no errors occurred.",
            "recommendations": []
        }
    
    # Check if First Error Message contains "No errors found"
    if len(error_df) == 1:
        first_error = str(error_df.iloc[0].get("First Error Message", ""))
        if "no errors found" in first_error.lower():
            return {
                "summary": "No errors found in the test run.",
                "key_error_types": [],
                "root_cause": None,
                "bottleneck_identification": "No bottlenecks detected - no errors occurred.",
                "recommendations": []
            }
    
    try:
        from app.pts.pts_utils import get_llm
        from langchain_core.messages import SystemMessage, HumanMessage

        llm = get_llm()
        if not llm:
            # Generate basic analysis from error_df
            total_errors = len(error_df)
            top_transaction = error_df.iloc[0].get("Parent Transaction", "Unknown") if len(error_df) > 0 else "Unknown"
            return {
                "summary": f"LLM unavailable. {total_errors} error groups detected. Top affected: {top_transaction}. Review error aggregation manually.",
                "key_error_types": [],
                "root_cause": "Analysis unavailable without LLM",
                "bottleneck_identification": "Cannot identify bottlenecks without LLM analysis. Review error patterns manually.",
                "recommendations": ["Check error details and logs manually.", "Investigate top affected parent transactions.", "Review error time windows for patterns."]
            }

        # Prepare error data for LLM
        error_records = error_df.to_dict(orient="records")
        
        # Calculate total errors for context
        total_error_count = sum(record.get("Error Count", 0) for record in error_records)
        
        system_prompt = """You are a senior performance test analyst. 
        I have uploaded a CSV exported from LoadRunner/Controller/Analysis that summarizes errors (often labeled “Errors per second” or an errors aggregate).
Produce a structured, evidence-based analysis with:
1) Executive Summary (1–2 paragraphs)
2) Error Taxonomy & Volume (by HTTP status, error code, script, action, line number)
3) Top Offenders (ranked list with counts & % of total)
4) Endpoint-Level Findings (per URL/endpoint)
5) Severity & Priority (using the severity rules below)
6) Likely Root Causes (infra vs app vs script)
7) Concrete Actions (owner, what to check, why, supporting evidence)
8) Risks if Unresolved + Quick Win vs Long Lead fixes
9) Appendix:
   - Clean tables
   - JSON export of the key results (for dashboards)
   - Any anomalies/data-quality notes

### INPUT FORMAT
Expect columns similar to (may vary): 
- Parent Transaction
- Error Count
- Unique Hosts
- Unique Scripts
- Unique Actions
- Unique Line Numbers
- Min Elapsed Time
- Max Elapsed Time
- Time Window
- First Error Message
- Last Error Message

The file may include:
- File-level or group-level rows with mixed scripts (“NONE” in Parent Transaction).
- Error messages like:
  - `Action.c(8) Error -26609 HTTP Status-Code=502 (Bad Gateway) for "https://..."`
  - `Action.c(6) Error -26611 HTTP Status-Code=500 (Internal Server Error) for "https://..."`
  - Content checks such as `Error -26366 "Text=..." not found`
- NOTE: If URLs are malformed (e.g., `https//` missing colon) or query params are suspicious (e.g., trailing `%27`/apostrophes), flag them.

### WHAT TO PARSE & COMPUTE
1) **Normalize fields**:
   - Extract: script name, action/function name, line number (e.g., `Action.c(8)` → file `Action.c`, line `8`), LoadRunner error code (e.g., `-26609`), HTTP status (e.g., 502), and the URL.
   - Trim quotes and escape sequences.
   - Standardize schemes (note malformed like `https//`).

2) **Aggregate metrics**:
   - Total errors across all rows.
   - Errors by HTTP status (e.g., 502, 500, 4xx, other).
   - Errors by LoadRunner error code (e.g., -26609, -26611, -26366).
   - Errors by script, by action, and by line number.
   - Errors by endpoint/URL (normalize base path and query keys).
   - Contribution % = group_count / total_errors.

3) **Time analysis**:
   - From Min/Max Elapsed Time fields, compute range and flag probable timeouts (e.g., large Max, narrow Min→Max spread).
   - If “Time Window” present, show which groups align to peak windows.

4) **Quality & correlation checks** (just from the text available):
   - Flag malformed URLs (missing colon in `https://`, double slashes, bad encodings).
   - Flag suspicious query values (e.g., `%27` trailing apostrophes, obviously placeholders).
   - Identify likely correlation issues (tokens/IDs not found → content check failures like -26366).
   - Note repeated failures from the same line number across many hosts.

### OUTPUT — EXACT STRUCTURE
**A. Executive Summary**
Write 2-3 concise paragraphs:
- **For Executives (1 para)**: Total error count, primary failure type (e.g., gateway failures), business impact (which critical transactions failed), and urgency level
- **For Technical Leads (1-2 paras)**: Error breakdown by type (HTTP 5xx vs 4xx vs script errors), affected infrastructure layers (gateway/app/DB), evidence of systemic vs isolated issues, and key technical root cause indicators

**B. Error Taxonomy & Volume**
- Provide a compact table (Markdown) with columns:
  - Category (e.g., HTTP_502, HTTP_500, LR_-26366_ContentCheck)
  - Count
  - % of Total
  - Distinct Scripts
  - Distinct Endpoints
- Follow with a short interpretation (which type dominates and why that matters).

**C. Top 10 Offenders (Ranked)**
- A table with:
  - Rank
  - Script
  - Action/Function
  - Line No.
  - Endpoint (base path or full URL if short)
  - Error Type (HTTP status / LR code)
  - Error Count
  - % of Total
  - Notable Clues (e.g., malformed URL, repeated timeouts, token likely missing)

**D. Endpoint-Level Findings**
For each top 3-5 endpoints (by error volume), provide:
- **Endpoint**: URL path
- **Failure Pattern**: HTTP status codes and LR error codes observed
- **Volume**: Error count and % of total
- **Time Pattern**: When errors occurred (from Time Window data)
- **Host Distribution**: How many hosts affected (1 = script issue, many = infra issue)
- **Probable Root Cause Layer**:
  - Gateway/Ingress (502, 503, 504 errors)
  - Application/BFF (500 errors with specific endpoints)
  - Downstream Service (timeouts, connection refused)
  - Script/Correlation (content check failures -26366, 401/403 auth)
- **Recommended Investigation**:
  - Specific logs to check (gateway, app, service)
  - Config to verify (timeouts, connection pools, rate limits)
  - Metrics to review (CPU, memory, connection count)
  - Tests to run (can endpoint handle load? health check passing?)

**E. Severity & Priority**
- Apply the Severity Rules at the end. Produce a **Severity Matrix**:
  - Severity
  - Error Type(s)
  - Affected Endpoint(s)
  - Volume (% of total)
  - Expected Owner (Infra/Platform, App Team, SDET/Perf Eng)
  - Priority (P0/P1/P2)

**F. Recommended Actions (Backlog-Ready)**
Provide 5-8 prioritized actions in this format:
- **Owner**: [Team/Role] | **Action**: [Specific, measurable task] | **Why**: [Evidence from error data] | **Priority**: [P0/P1/P2] | **Effort**: [S/M/L] | **Impact**: [What improves when fixed]

Example:
- **Owner**: Platform Team | **Action**: Increase ingress timeout from 30s to 60s for /qss endpoint | **Why**: 61,647 HTTP 502 errors (50.5% of total) on /qss with Time Window showing sustained failures | **Priority**: P0 | **Effort**: S | **Impact**: Eliminates 50%+ of errors

Prioritization rules:
- P0: Affects >40% of errors OR business-critical endpoint down
- P1: Affects 10-40% of errors OR major functionality impaired
- P2: Affects <10% of errors OR minor functionality

**G. Risks & Quick Wins**
**Risks if Unresolved** (3-5 bullets):
- Focus on business impact: data loss, user impact, compliance, SLA violations
- Quantify where possible: "50% transaction failure rate = 10K users affected/hour"
- Include cascading failure risks: "Gateway failures will cascade to dependent services"

**Quick Wins** (3-5 bullets):
- Immediate actions takeable within 1-2 hours with minimal risk
- Prefer config changes over code changes
- Examples: increase timeouts, add circuit breakers, fix malformed URLs in scripts, disable problematic endpoints temporarily
- Each should directly address a specific error category from the data

**H. Appendix**
- Cleaned Tables:
  1) By HTTP status
  2) By LR error code
  3) By script/action/line
  4) By endpoint
- JSON export with schema:
  {
    "summary": {...},
    "by_status": [{status, count, pct}],
    "by_lr_error": [{lr_code, label, count, pct}],
    "by_script_action_line": [{script, action, line, count, pct}],
    "by_endpoint": [{endpoint, method_if_available, count, pct, examples}],
    "top_offenders": [{rank, script, action, line, endpoint, error_type, count, pct, notes}]
  }
- Data quality notes (e.g., malformed URLs, suspicious params, missing fields).

### STYLE & GUARDRAILS
- **Evidence-based**: Every claim must reference specific data (error counts, endpoints, error codes)
- **Actionable**: Avoid vague recommendations like "investigate logs" - specify WHICH logs, WHAT to look for
- **Quantified**: Use percentages, counts, and rankings ("61,647 errors = 50.5% of total")
- **No speculation**: Only analyze provided data. If a column is missing, note the limitation
- **Data quality**: Flag anomalies explicitly (malformed URLs, suspicious patterns)
- **Professional tone**: Balance technical depth with readability for mixed audiences
- **Markdown formatting**: Use tables for structured data, bullets for lists, bold for emphasis

### SEVERITY RULES (apply consistently)
(You may tune these thresholds if volumes are very low/high.)

- **Severity 1 — Critical (P0):**
  - HTTP 5xx (e.g., 502, 500) comprising ≥40% of total errors **or** any single endpoint with ≥5% of total errors AND a 5xx.
  - Repeated failures from a single script line across multiple hosts indicating systemic outage/overload.
- **Severity 2 — High (P1):**
  - HTTP 5xx <40% but >10% total; or any endpoint with persistent 5xx across ≥2 scripts.
  - Major functional path impacted (e.g., /event, /images/list) regardless of % if business-critical.
- **Severity 3 — Medium (P2):**
  - Content/validation errors (e.g., LR -26366) dominating a script; likely correlation or expectation drift.
  - 4xx spikes (401/403/404) suggesting auth/route misconfig under load.
- **Severity 4 — Low (P3):**
  - Intermittent client issues, isolated hosts, or low-volume noise.
  - Minor data-quality or formatting issues (e.g., malformed URLs) with near-zero volume.

Use these to create the Severity Matrix and to assign Priorities (P0–P3).

**CRITICAL: Return your analysis as a JSON object with these exact fields:**
{
  "executive_summary": "1-2 paragraphs combining non-technical and technical overview (section A). DO NOT include 'Executive Summary:' header - just the content.",
  "error_taxonomy": "Markdown table with Category, Count, % of Total, Distinct Scripts, Distinct Endpoints columns, followed by interpretation paragraph (section B). DO NOT include section header.",
  "top_offenders": "Markdown table with Rank, Script, Action/Function, Line No., Endpoint, Error Type, Error Count, % of Total, Notable Clues columns (section C). DO NOT include section header.",
  "endpoint_findings": "Paragraph-based analysis for each top endpoint covering what failed, response times, probable layer, and concrete checks (section D). DO NOT include section header.",
  "severity_matrix": "Markdown table with Severity, Error Type(s), Affected Endpoint(s), Volume, Expected Owner, Priority columns (section E). DO NOT include section header.",
  "recommendations": "Markdown formatted bullet list with Owner, Action, Why, Severity/Priority, Effort, ETA for each item (section F). Use proper markdown bullets (- or *). DO NOT include section header.",
  "risks": "Markdown bullet list (3-5 items) describing risks if issues remain unresolved. Use proper markdown bullets (- or *). DO NOT include 'Risks if Unresolved:' header.",
  "quick_wins": "Markdown bullet list (3-5 items) describing immediate mitigation actions. Use proper markdown bullets (- or *). DO NOT include 'Quick Wins:' header.",
  "appendix": "Optional: Cleaned tables and JSON export (section H)"
**IMPORTANT JSON FORMATTING RULES:**
1. Each field value should contain ONLY the content, NOT the section header
2. Use proper Markdown syntax for tables and lists
3. Escape special characters properly in JSON strings (especially quotes, backslashes, newlines)
4. Keep content concise but comprehensive
5. Ensure all JSON is valid and parseable
6. For tables: Use proper pipe-delimited markdown format with header separator
7. For lists: Use `- ` (dash space) for bullet points, proper indentation for sub-bullets

**ANALYSIS PRIORITIES:**
1. Focus on HIGH VOLUME errors first (>10% of total)
2. Flag SYSTEMIC issues (same error across many hosts) as critical
3. Identify QUICK WINS (config changes, URL fixes) explicitly
4. Provide SPECIFIC next steps, not generic advice
5. Consider the SEVERITY already calculated in the input data
"""
        human_prompt = f"""Analyze this aggregated LoadRunner error data:

Total Error Count: {total_error_count}
Number of Error Groups: {len(error_records)}

Aggregated Error Data:
{json.dumps(error_records, indent=2)}

Provide comprehensive analysis in JSON format with the exact structure specified above."""
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=human_prompt)
        ]
        response = await llm.ainvoke(messages)
        response_text = response.content if hasattr(response, 'content') else str(response)
        # Extract JSON from markdown code blocks if present
        if "```json" in response_text:
            response_text = response_text.split("```json")[1].split("```", 1)[0].strip()
        elif "```" in response_text:
            response_text = response_text.split("```", 1)[1].split("```", 1)[0].strip()
        if (getattr(response, "response_metadata", {}) or {}).get("finish_reason") == "length":
            logger.warning(
                "LLM error analysis response was truncated by max_tokens (finish_reason=length); "
                "attempting best-effort JSON recovery"
            )
        try:
            return json.loads(response_text)
        except json.JSONDecodeError:
            recovered = _recover_truncated_json(response_text)
            if recovered is not None:
                logger.warning("Recovered partial JSON from truncated LLM error analysis response")
                return recovered
            raise
    except Exception as e:
        logger.error(f"Error in LLM error analysis: {e}")
        return {
            "summary": "LLM analysis failed. Review error aggregation manually.",
            "key_error_types": [],
            "root_cause": f"LLM error: {str(e)}",
            "bottleneck_identification": "Cannot identify bottlenecks due to LLM failure. Review error patterns manually.",
            "recommendations": ["Check error details and logs manually.", "Retry analysis or review aggregated data."]
        }
    

async def build_error_per_second_update_section(
    blob_connection_string: str,
    container_name: str,
    blob_name: str
) -> str:
    """
    Build Error per second update section by reading the Errorspersecond file,
    aggregating errors, calling LLM for insights, and returning a formatted HTML section.
    """
    import pandas as pd
    from app.pts.pts_analyze_lr import aggregate_errors_per_second, analyze_errors_with_llm

    # Read the Errorspersecond file from blob storage
    try:
        blob_service_client = BlobServiceClient.from_connection_string(blob_connection_string)
        blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_name)
        stream = io.BytesIO()
        downloader = await blob_client.download_blob()
        data = await downloader.readall()
        stream.write(data)
        stream.seek(0)
        df_errors = pd.read_csv(stream, encoding='utf-8', on_bad_lines='skip', engine='python')
        df_errors.columns = df_errors.columns.str.strip()
        await blob_service_client.close()
    except Exception as e:
        friendly_message = _friendly_file_format_error(blob_name.split('/')[-1], str(e))
        logger.error(friendly_message)
        return f"<h2>Error per Second Update</h2><p>{friendly_message}</p>"

    # Aggregate errors
    aggregated_df = aggregate_errors_per_second(df_errors)

    # Get LLM insights
    llm_insights = await analyze_errors_with_llm(aggregated_df)

    # Build HTML section
    html = ["<h2>Error per Second Update</h2>"]
    html.append(f"<p><strong>Summary:</strong> {llm_insights.get('summary', '')}</p>")
    html.append("<ul>")
    for err in llm_insights.get('key_error_types', []):
        html.append(f"<li>{err}</li>")
    html.append("</ul>")
    html.append(f"<p><strong>Root Cause:</strong> {llm_insights.get('root_cause', '')}</p>")
    html.append("<strong>Recommendations:</strong><ul>")
    for rec in llm_insights.get('recommendations', []):
        html.append(f"<li>{rec}</li>")
    html.append("</ul>")
    # Optionally, show error table
    if not aggregated_df.empty:
        html.append("<h3>Aggregated Error Details</h3>")
        html.append("<table border='1'><tr>")
        for col in aggregated_df.columns:
            html.append(f"<th>{col}</th>")
        html.append("</tr>")
        for _, row in aggregated_df.iterrows():
            html.append("<tr>")
            for col in aggregated_df.columns:
                html.append(f"<td>{row[col]}</td>")
            html.append("</tr>")
        html.append("</table>")
    return "\n".join(html)


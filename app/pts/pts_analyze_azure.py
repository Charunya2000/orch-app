# app/pts/pts_analyze_azure.py

import io
import csv
import json
from typing import Dict, Any, List
from azure.storage.blob.aio import BlobServiceClient
from azure.core.exceptions import ResourceNotFoundError
import pandas as pd
import logging

logger = logging.getLogger(__name__)


async def _read_file_blob(
    connection_string: str,
    container_name: str,
    blob_name: str,
) -> List[Dict[str, Any]]:
    """
    Read a CSV or Excel blob from Azure Blob Storage and return as list of dicts.
    Handles both .csv and .xlsx/.xls files.
    
    Returns:
        list of dicts if successful, empty list if blob missing or invalid file.
    """
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
    try:
        container_client = blob_service_client.get_container_client(container_name)
        blob_client = container_client.get_blob_client(blob_name)

        try:
            downloader = await blob_client.download_blob()
        except ResourceNotFoundError:
            logger.warning("Azure blob not found: %s", blob_name)
            return []

        content_bytes = await downloader.readall()
        
        # Determine file type from blob name
        if blob_name.lower().endswith('.csv'):
            # Parse CSV
            content = content_bytes.decode("utf-8")
            csv_reader = csv.DictReader(io.StringIO(content))
            data = list(csv_reader)
        elif blob_name.lower().endswith(('.xlsx', '.xls')):
            # Parse Excel - read all sheets
            excel_file = io.BytesIO(content_bytes)
            try:
                # Read all sheets from Excel file
                excel_data = pd.read_excel(excel_file, sheet_name=None)  # None reads all sheets
                
                # If multiple sheets, combine them or pick the first one with data
                if isinstance(excel_data, dict):
                    data = []
                    for sheet_name, df in excel_data.items():
                        logger.info(f"Reading sheet '{sheet_name}' from {blob_name}")
                        # Convert DataFrame to list of dicts
                        sheet_data = df.to_dict('records')
                        # Add sheet name to each row for identification
                        for row in sheet_data:
                            row['_sheet_name'] = sheet_name
                        data.extend(sheet_data)
                else:
                    # Single sheet
                    data = excel_data.to_dict('records')
                    
                logger.info(f"Read {len(data)} rows from Excel file {blob_name}")
            except Exception as e:
                logger.error(f"Error parsing Excel file {blob_name}: {e}")
                return []
        else:
            logger.warning(f"Unsupported file type for {blob_name}")
            return []
        
        logger.info(f"Read {len(data)} rows from {blob_name}")
        return data
        
    except Exception as e:
        logger.error("Error reading Azure blob %s: %s", blob_name, e)
        return []
    finally:
        await blob_service_client.close()


async def analyze_azure_files_async(
    connection_string: str,
    container_name: str,
    session_id: str,
    azure_filenames: List[str]
) -> Dict[str, Any]:
    """
    Analyze Azure CSV files (e.g., Cosmos DB metrics) from blob storage.
    
    Args:
        connection_string: Azure storage connection string
        container_name: Blob container name
        session_id: Session identifier
        azure_filenames: List of Azure CSV filenames uploaded
        
    Returns:
        Dictionary with parsed data and summary ready for LLM analysis
    """
    logger.info(f"Starting Azure analysis for session {session_id} with {len(azure_filenames)} files")
    
    session_prefix = f"pts/{session_id}/azure/"
    
    all_data = {}
    
    # Read each Azure file
    for filename in azure_filenames:
        blob_path = f"{session_prefix}{filename}"
        data = await _read_file_blob(connection_string, container_name, blob_path)
        
        if data:
            all_data[filename] = data
            logger.info(f"Loaded {len(data)} rows from {filename}")
    
    if not all_data:
        logger.warning("No Azure data files found or parsed")
        return {
            "raw_data": {},
            "summary_data": {},
            "file_count": 0
        }
    
    # Prepare summary data for LLM
    summary_data = await _prepare_azure_summary(all_data)
    
    return {
        "raw_data": all_data,
        "summary_data": summary_data,
        "file_count": len(all_data)
    }


async def _prepare_azure_summary(all_data: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """
    Prepare Azure data for LLM summary generation.
    Just organize the raw data by file - do NOT calculate anything.
    """
    summary = {
        "files_analyzed": list(all_data.keys()),
        "raw_data_by_file": {}
    }
    
    for filename, rows in all_data.items():
        if not rows:
            continue
        
        # Just store the raw data as-is, no parsing or calculations
        summary["raw_data_by_file"][filename] = {
            "row_count": len(rows),
            "columns": list(rows[0].keys()) if rows else [],
            "data": rows  # Send all raw data to LLM
        }
    
    return summary


async def generate_azure_summary_with_llm(azure_data: Dict[str, Any]) -> str:
    """
    Generate LLM summary for Azure analysis data with separate summaries per file.
    Sends raw data to LLM without any calculations.
    
    Args:
        azure_data: Dictionary with summary_data from analyze_azure_files_async
        
    Returns:
        LLM-generated summary string with file-by-file analysis
    """
    from app.pts.pts_utils import get_llm
    from langchain_core.messages import SystemMessage, HumanMessage
    
    summary_data = azure_data.get("summary_data", {})
    raw_data_by_file = summary_data.get("raw_data_by_file", {})
    
    if not raw_data_by_file:
        return "No Azure data available for analysis."
    
    try:
        llm = get_llm()
        if not llm:
            logger.warning("LLM not available, using template summary for Azure")
            return await _generate_azure_template_summary(summary_data, raw_data_by_file)        # Generate file-by-file summaries
        file_summaries = []
        
        for filename, file_data in raw_data_by_file.items():
            rows = file_data.get("data", [])
            
            if not rows:
                continue
            
            # Limit rows sent to LLM to avoid huge prompts and slow processing
            # Send top 50 rows or all if less than 50
            max_rows_for_llm = 50
            rows_to_send = rows[:max_rows_for_llm]
            total_rows = len(rows)
            
            system_prompt = f"""You are an expert in Azure Cosmos DB performance analysis. Based on the following collection-level metrics, create a concise, easy-to-read summary for the performance testing team. Highlight key insights, potential bottlenecks, and areas to focus on during testing.

### Instructions:
- Provide a high-level summary in plain language.
- Include:
    1. Collections with the highest provisioned throughput and data usage.
    2. Collections with the largest document count and index usage.
    3. Any potential performance risks (e.g., high data size but low RU).
    4. Shard hotspots or uneven distribution.
- Keep the tone professional and clear.
- Use bullet points for readability.
- End with 3–4 recommended focus areas for performance testing.

### Output Format:
**Performance Testing Summary**
- [Key Insight 1]
- [Key Insight 2]
- [Key Insight 3]

**Recommended Focus Areas**
1. [Focus Area 1]
2. [Focus Area 2]
3. [Focus Area 3]"""

            row_info = f"showing {len(rows_to_send)} of {total_rows} rows" if total_rows > max_rows_for_llm else f"showing all {total_rows} rows"
            
            human_prompt = f"""Analyze Azure metrics from {filename}:

### Columns: 
{', '.join(file_data.get('columns', []))}

### Data ({row_info}):
```json
{json.dumps(rows_to_send, indent=2)}
```

Provide a performance testing summary following the format above."""

            messages = [
                SystemMessage(content=system_prompt),
                HumanMessage(content=human_prompt)
            ]
            
            logger.info(f"Calling LLM for Azure summary of {filename} ({len(rows_to_send)} rows)...")
            import time
            start_time = time.time()
            
            try:
                response = await llm.ainvoke(messages)
                elapsed_time = time.time() - start_time
                logger.info(f"LLM response received for {filename} in {elapsed_time:.2f} seconds")
                
                # Handle different response types
                if isinstance(response, str):
                    file_summary = response
                elif hasattr(response, 'content'):
                    file_summary = response.content
                else:
                    file_summary = str(response)
                    
            except Exception as e:
                elapsed_time = time.time() - start_time
                logger.error(f"Error invoking LLM for {filename} after {elapsed_time:.2f}s: {e}")
                # Try to continue with template summary
                file_summary = f"**{filename}**: Analysis unavailable due to LLM error. File contains {total_rows} rows."
            
            file_summaries.append(f"**{filename}**:\n{file_summary}")
        
        # Combine all file summaries
        combined_summary = "\n\n".join(file_summaries)
        
        logger.info("Azure LLM summaries generated successfully")
        return combined_summary
        
    except Exception as e:
        logger.error(f"Error generating Azure LLM summary: {e}", exc_info=True)
        return await _generate_azure_template_summary(summary_data, raw_data_by_file)


async def _generate_azure_template_summary(summary_data: Dict[str, Any], raw_data_by_file: Dict[str, Any] = None) -> str:
    """Generate template-based summary for Azure when LLM is unavailable"""
    
    if not raw_data_by_file:
        return "No Azure data available."
    
    # Generate file-by-file summaries from raw data
    file_summaries = []
    
    for filename, file_data in raw_data_by_file.items():
        rows = file_data.get("data", [])
        row_count = file_data.get("row_count", 0)
        columns = file_data.get("columns", [])
        
        if not rows:
            continue
        
        # Simple summary showing row count and columns
        file_summary = f"**{filename}**: {row_count} rows with columns: {', '.join(columns[:5])}"
        if len(columns) > 5:
            file_summary += f" (and {len(columns) - 5} more)"
        
        file_summaries.append(file_summary)
    
    if not file_summaries:
        return "No Azure data to summarize."
    
    return "\n\n".join(file_summaries)

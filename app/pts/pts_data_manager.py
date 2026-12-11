"""
PTS Data Management Utilities
Functions for handling multiple data files per test and combining load files
"""
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from app.config import Config
from app.pts.pts_schema import DataSourceType
import re 

logger = logging.getLogger(__name__)

global_config = Config()


def combine_load_files(app_name: str, test_identifier: str) -> Optional[str]:
    """
    Combine multiple load files for a test into a single consolidated file
    
    Args:
        app_name: Application name (e.g., 'VVE')
        test_identifier: Test identifier (e.g., 'test_1')
    
    Returns:
        Path to combined file or None if no files found
    """
    try:
        data_path = Path(f"data/pts/{app_name.lower()}")
        if not data_path.exists():
            logger.warning(f"Data path {data_path} does not exist")
            return None
        
        # Find all load files for this test
        load_files = list(data_path.glob(f"{test_identifier}_load_part*.json"))
        
        if not load_files:
            logger.info(f"No load part files found for {test_identifier}")
            return None
        
        logger.info(f"Found {len(load_files)} load files to combine: {[f.name for f in load_files]}")
        
        # Read and combine all load files
        combined_data = {
            "metadata": {
                "combined_from": [f.name for f in load_files],
                "test_identifier": test_identifier,
                "application": app_name,
                "combined_at": datetime.now().isoformat()
            },
            "transactions": {}
        }
        
        for load_file in sorted(load_files):
            try:
                with open(load_file) as f:
                    file_data = json.load(f)
                
                # Merge transactions - this is the main data structure
                if "transactions" in file_data and isinstance(file_data["transactions"], dict):
                    combined_data["transactions"].update(file_data["transactions"])
                    logger.info(f"Added {len(file_data['transactions'])} transactions from {load_file.name}")
                
                # Handle any other top-level data (preserve structure from original files)
                for key, value in file_data.items():
                    if key == "transactions":
                        continue  # Already handled above
                    
                    if key not in combined_data:
                        combined_data[key] = value
                    elif isinstance(value, dict) and isinstance(combined_data[key], dict):
                        combined_data[key].update(value)
                    elif isinstance(value, list) and isinstance(combined_data[key], list):
                        combined_data[key].extend(value)
                    else:
                        # For non-dict/list values, create a part-specific entry
                        part_num = load_file.name.split("_part")[1].split(".")[0]
                        if not isinstance(combined_data[key], dict):
                            original_value = combined_data[key]
                            combined_data[key] = {"original": original_value}
                        combined_data[key][f"part_{part_num}"] = value
                
                logger.info(f"Successfully processed {load_file.name}")
                
            except Exception as e:
                logger.error(f"Error processing {load_file.name}: {e}")
                continue
        
        # Create combined file
        combined_filename = f"{app_name.lower()}_load_{test_identifier}.json"
        combined_filepath = data_path / combined_filename
        
        with open(combined_filepath, 'w') as f:
            json.dump(combined_data, f, indent=2, default=str)
        
        logger.info(f"Created combined load file: {combined_filepath}")
        return str(combined_filepath)
        
    except Exception as e:
        logger.error(f"Error combining load files: {e}")
        return None


def get_test_files(app_name: str, test_identifier: str) -> Dict[DataSourceType, List[str]]:
    """
    Get all data files for a specific test
    
    Args:
        app_name: Application name (e.g., 'VVE')
        test_identifier: Test identifier (e.g., 'test_1')
    
    Returns:
        Dictionary mapping data source types to file paths
    """
    try:
        data_path = Path(f"data/pts/{app_name.lower()}")
        if not data_path.exists():
            logger.warning(f"Data path {data_path} does not exist")
            return {}
        
        test_files = {}
        
        # Combined load file (create if needed)
        combined_load = combine_load_files(app_name, test_identifier)
        if combined_load:
            test_files[DataSourceType.LOAD_RUNNER] = [combined_load]
        
        # Azure Insights file
        azure_file = data_path / f"{test_identifier}_azure_insights.json"
        if azure_file.exists():
            test_files[DataSourceType.AZURE_INSIGHTS] = [str(azure_file)]
        
        # Dynatrace file
        dynatrace_file = data_path / f"{test_identifier}_dynatrace.json"
        if dynatrace_file.exists():
            test_files[DataSourceType.DYNATRACE] = [str(dynatrace_file)]
        
        # Test info file
        testinfo_file = data_path / f"{test_identifier}_testinfo.json"
        if testinfo_file.exists():
            test_files[DataSourceType.TEST_INFO] = [str(testinfo_file)]
        
        # Mapping sheet (shared across tests)
        mapping_file = data_path / "mapping_sheet.json"
        if mapping_file.exists():
            test_files[DataSourceType.MAPPING_SHEET] = [str(mapping_file)]
        
        logger.info(f"Found files for {test_identifier}: {test_files}")
        return test_files
        
    except Exception as e:
        logger.error(f"Error getting test files: {e}")
        return {}


def extract_test_identifier(test_name: str) -> str:
    """
    Extract test identifier from test name
    
    Args:
        test_name: Test name (e.g., "VVE Test 1", "Test 1 Analysis")
    
    Returns:
        Test identifier (e.g., "test_1")
    """
    test_name_lower = test_name.lower()
    
    # Extract number from test name
    import re
    numbers = re.findall(r'\d+', test_name_lower)
    if numbers:
        return f"test_{numbers[0]}"
    
    # Default identifier
    return "test_1"


def validate_test_data_structure(app_name: str, test_identifier: str) -> Dict[str, Any]:
    """
    Validate that all required files exist for a test
    
    Args:
        app_name: Application name
        test_identifier: Test identifier
    
    Returns:
        Validation report
    """
    try:
        test_files = get_test_files(app_name, test_identifier)
        
        validation_report = {
            "test_identifier": test_identifier,
            "application": app_name,
            "files_found": len(sum(test_files.values(), [])),
            "data_sources": list(test_files.keys()),
            "missing_sources": [],
            "validation_status": "complete"
        }
        
        # Check for expected data sources
        expected_sources = [
            DataSourceType.LOAD_RUNNER,
            DataSourceType.AZURE_INSIGHTS,
            DataSourceType.DYNATRACE,
            DataSourceType.TEST_INFO,
            DataSourceType.MAPPING_SHEET
        ]
        
        for expected in expected_sources:
            if expected not in test_files:
                validation_report["missing_sources"].append(expected.value)
        
        if validation_report["missing_sources"]:
            validation_report["validation_status"] = "partial"
        
        logger.info(f"Validation report for {test_identifier}: {validation_report}")
        return validation_report
        
    except Exception as e:
        logger.error(f"Error validating test data: {e}")
        return {
            "test_identifier": test_identifier,
            "application": app_name,
            "validation_status": "error",
            "error": str(e)
        }


def get_all_tests_for_app(app_name: str) -> List[str]:
    """
    Get all available test identifiers for an application
    
    Args:
        app_name: Application name
    
    Returns:
        List of test identifiers
    """
    try:
        data_path = Path(f"data/pts/{app_name.lower()}")
        if not data_path.exists():
            return []
        
        # Find all test files and extract identifiers
        test_identifiers = set()
        
        for json_file in data_path.glob("test_*_*.json"):
            # Extract test identifier (e.g., "test_1" from "test_1_load_part1.json")
            parts = json_file.stem.split("_")
            if len(parts) >= 2:
                test_id = f"{parts[0]}_{parts[1]}"
                test_identifiers.add(test_id)
        
        return sorted(list(test_identifiers))
        
    except Exception as e:
        logger.error(f"Error getting tests for {app_name}: {e}")
        return []
    


from azure.storage.blob import BlobServiceClient

def list_session_files(connection_string: str, container_name: str, run_id: str, source_type: str, expected_files: list):
    """
    Checks which expected files exist for a given run_id/source_type in Azure Blob Storage.

    Args:
        connection_string (str): Azure Storage connection string
        container_name (str): Blob container name
        run_id (str): Session or test run ID (folder prefix)
        source_type (str): 'loadrunner', 'dynatrace', or 'azure'
        expected_files (list): List of canonical filenames for this source

    Returns:
        dict: { "found": [filenames], "missing": [filenames], "all_blobs": [full_blob_paths] }
    """
    blob_service = BlobServiceClient.from_connection_string(connection_string)
    container = blob_service.get_container_client(container_name)
    logger.info(f"Listing blobs in container {container_name} for run_id {run_id} and source_type {source_type}")
    prefix = f"pts/{run_id}/{source_type}/"

    # List all blobs for the session/source prefix
    all_blobs = [b.name for b in container.list_blobs(name_starts_with=prefix)]
    logger.info(f"Found {all_blobs} blobs with prefix {prefix}")

    # Map blobs to canonical filenames
    # Strip prefix to get just the filename part for matching
    found_files = []
    for blob_name in all_blobs:
        filename = blob_name[len(prefix):]  # e.g. "AverageTransactionResponseTime.csv"
        found_files.append(filename)

    missing_files = [f for f in expected_files if f not in found_files]

    return {
        "found": found_files,          # or store full blob names if you prefer
        "missing": missing_files,
    }


def delete_session_files(
    run_id: str,
    source_types: List[str],
) -> int:
    """
    Delete all blobs for a given run_id across the given source_types.

    Security hardening:
    - validate run_id format
    - whitelist source_types
    """
    ALLOWED_SOURCES = {"loadrunner", "dynatrace", "azure", "sla", "analysis"}

    # Basic input validation
    if not run_id or not re.fullmatch(r"[A-Za-z0-9_\-]+", run_id):
        raise ValueError(f"Invalid run_id: {run_id!r}")

    invalid_sources = [s for s in source_types if s not in ALLOWED_SOURCES]
    if invalid_sources:
        raise ValueError(f"Invalid source_types: {invalid_sources!r}")

    # Connect to storage
    blob_service = BlobServiceClient.from_connection_string(
        global_config.AZURE_BLOB_STRING
    )

    # IMPORTANT: container name, not account name
    container = blob_service.get_container_client("hptsapis")

    total_deleted = 0
    deleted_blobs: List[str] = []


    for source_type in source_types:
        prefix = f"pts/{run_id}/{source_type}/"
        blobs = container.list_blobs(name_starts_with=prefix)

        for blob in blobs:
            blob_client = container.get_blob_client(blob)
            # If you use snapshots, consider: delete_blob(delete_snapshots="include")
            blob_client.delete_blob()
            deleted_blobs.append(blob.name)
            total_deleted += 1
    
    
    return {
        "total_deleted": total_deleted,
        "deleted_blobs": deleted_blobs,
    }
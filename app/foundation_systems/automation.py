import os
import time
import logging
from datetime import datetime, timedelta
from .foundation_systems_utils import save_incident_details_to_blob, get_latest_incidents
from azure.storage.blob import BlobServiceClient
from .indexing import update_or_index_incident_data_from_blob
from app.config import Config
# Initialize global config
global_config = Config()


class BlobHandler(logging.Handler):
    """
    Custom logging handler that writes logs to Azure Blob Storage immediately.
    """
    def __init__(self, container_name='hptsais-foundation-systems', blob_name_prefix="incident_automation"):
        super().__init__()
        self.container_name = container_name 
        self.blob_name_prefix = blob_name_prefix
        self.connection_string = global_config.AZURE_BLOB_STRING
        
        if not self.connection_string:
            raise ValueError("AZURE_STORAGE_CONNECTION_STRING environment variable not set")
        
        # Initialize blob service client
        self.blob_service_client = BlobServiceClient.from_connection_string(self.connection_string)
        
        # Create container if it doesn't exist
        self._ensure_container_exists()
    
    def _ensure_container_exists(self):
        """Create the container if it doesn't exist."""
        try:
            container_client = self.blob_service_client.get_container_client(self.container_name)
            container_client.get_container_properties()
        except:
            try:
                self.blob_service_client.create_container(self.container_name)
                print(f"Created container: {self.container_name}")
            except Exception as e:
                print(f"Failed to create container {self.container_name}: {str(e)}")
    
    def emit(self, record):
        """Emit a log record directly to blob storage."""
        try:
            log_entry = self.format(record)
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            formatted_log = f"{timestamp} - {log_entry}\n"
            
            # Write immediately to blob storage
            self._write_to_blob(formatted_log)
                    
        except Exception as e:
            print(f"Error in BlobHandler.emit: {str(e)}")
    
    def _write_to_blob(self, log_entry):
        """Write log entry directly to blob storage."""
        try:
            # Create blob name with current date
            current_time = datetime.now()
            blob_name = f"{self.blob_name_prefix}_{current_time.strftime('%Y-%m-%d')}.log"
            
            # Get existing content if blob exists
            existing_content = ""
            try:
                blob_client = self.blob_service_client.get_blob_client(
                    container=self.container_name, 
                    blob=blob_name
                )
                existing_content = blob_client.download_blob().readall().decode('utf-8')
            except:
                # Blob doesn't exist yet, which is fine
                pass
            
            # Append new log entry
            new_content = existing_content + log_entry
            
            # Upload to blob
            blob_client = self.blob_service_client.get_blob_client(
                container=self.container_name, 
                blob=blob_name
            )
            blob_client.upload_blob(new_content, overwrite=True, encoding='utf-8')
            
        except Exception as e:
            print(f"Error writing log to blob: {str(e)}")

def setup_logging(use_blob_storage=True):
    """
    Configure logging for the application.
    Sets up console and blob handlers only (no local file logging).
    
    Args:
        use_blob_storage (bool): Whether to enable blob storage logging
    """
    # Configure logging
    logger = logging.getLogger('incident_automation')
    logger.setLevel(logging.INFO)
    
    # Clear any existing handlers
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
    
    # Console handler - logs to console for immediate feedback
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
    console_handler.setFormatter(console_formatter)
    
    # Add console handler
    logger.addHandler(console_handler)
    
    # Blob handler - logs to Azure Blob Storage immediately
    if use_blob_storage:
        try:
            blob_handler = BlobHandler()
            blob_handler.setLevel(logging.INFO)
            blob_formatter = logging.Formatter('%(levelname)s - %(message)s')
            blob_handler.setFormatter(blob_formatter)
            logger.addHandler(blob_handler)
            logger.info("Blob storage logging enabled")
        except Exception as e:
            logger.error(f"Failed to setup blob storage logging: {str(e)}")
            logger.info("Continuing with console logging only")
    
    return logger

def daily_incident_check():
    """
    Checks daily for new incident data and saves it to a blob storage.
    """
    # Set up logging with blob storage
    logger = setup_logging(use_blob_storage=True)
    
    # Set initial check time to yesterday 8:00 AM
    yesterday = datetime.now() - timedelta(days=1)
    last_check_time = yesterday.replace(hour=8, minute=0, second=0, microsecond=0)
    logger.info(f"Starting daily incident check automation. Initial timestamp set to {last_check_time}")
    
    try:
        while True:
            try:
                current_date = datetime.now().strftime("%Y-%m-%d")
                current_time = datetime.now()
                logger.info(f"Checking for new incident data on {current_date}...")
                
                # Get new incidents since last check
                new_incidents = get_latest_incidents(since_timestamp=last_check_time)
                
                if new_incidents and len(new_incidents) > 0:
                    # Include timestamp in filename to avoid overwrites
                    timestamp_str = current_time.strftime("%Y-%m-%d_%H-%M-%S")
                    filename = f"incident_details_{timestamp_str}.txt"
                    output_path = save_incident_details_to_blob(
                        blob_name=filename,
                        incidents=new_incidents
                    )
                    
                    if output_path:
                        logger.info(f"New incidents found! {len(new_incidents)} incidents saved to {output_path}")
                        
                        # Index the data since we have new incidents
                        logger.info(f"Starting to index {len(new_incidents)} new incidents into the search index...")
                        try:
                            update_or_index_incident_data_from_blob(
                                container_name="hptsais-foundation-systems",
                                index_name="foundation-systems-incidents-db",
                                force_update=True,  # Changed to True to handle potential duplicates
                                blob_name_pattern=filename
                            )
                            logger.info(f"Successfully completed indexing the latest incident data.")
                        except Exception as indexing_error:
                            logger.error(f"Error occurred during indexing: {str(indexing_error)}")
                            import traceback
                            logger.error(f"Indexing error traceback: {traceback.format_exc()}")
                    else:
                        logger.error("Failed to save the new incident data.")
                        logger.info("Skipping indexing since data save failed.")
                else:
                    logger.info("No new incidents found since last check.")
                    logger.info("Skipping indexing process since no new data was found.")
                
                # Update the last check time to current time to avoid re-processing
                last_check_time = current_time
                logger.info(f"Last check completed at {current_time.strftime('%Y-%m-%d %H:%M:%S')}")
                logger.info("Waiting for the next daily check...")
                
                time.sleep(24 * 60 * 60)
                #time.sleep(30)
            
            except Exception as e:
                logger.error(f"Error during daily incident check: {str(e)}")
                import traceback
                logger.error(traceback.format_exc())

                logger.info("Waiting 24 hours before retry...")
                time.sleep(24 * 60 * 60)
    
    finally:
        logger.info("Daily incident check completed")

if __name__ == "__main__":
    daily_incident_check()

import os, random, dotenv
from datetime import datetime, timezone
from langchain_openai import AzureOpenAIEmbeddings
from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient
from azure.search.documents.indexes import SearchIndexClient
import json
import logging
from azure.storage.blob import BlobServiceClient
from pathlib import Path

# Load environment variables from .env file
# dotenv.load_dotenv(dotenv_path='.env')

from app.config import Config
# Initialize global config
global_config = Config()


search_key_uat = global_config.SEARCH_KEY
search_endpoint_uat = global_config.SEARCH_ENDPOINT
###change the index env here
search_credentials= AzureKeyCredential(search_key_uat)
index_client = SearchIndexClient(endpoint=search_endpoint_uat, credential=search_credentials)
##########
openai_key = global_config.AZURE_OPENAI_API_KEY
openai_endpoint = global_config.AZURE_OPENAI_ENDPOINT
api_version = global_config.AZURE_OPENAI_API_VERSION
embed_model_name = global_config.DEPLOYMENT_NAME_EMBED

# Embeddings model
embeddings = AzureOpenAIEmbeddings(
    model=embed_model_name,
    azure_endpoint=openai_endpoint,
    api_key=openai_key,
    openai_api_version=api_version 
)

def update_or_index_incident_data_from_blob(container_name, index_name, force_update=False, blob_name_pattern=None):
    """
    Update existing incidents or index new incident data from Azure Blob Storage to the Azure AI search index.
    This function reads incident text files from blob storage, checks if incidents already exist and updates them, or creates new entries.
    
    Args:
        container_name (str): Name of the blob storage container containing incident text files
        index_name (str): Name of the Azure Search index
        force_update (bool): If True, update all incidents regardless of existing entries
        blob_name_pattern (str): Optional pattern to filter blob names (e.g., "incident_details_" to only process incident files)
    """
    
    # Setup logger if not already available
    try:
        logger
    except NameError:
        logging.basicConfig(level=logging.INFO)
        logger = logging.getLogger(__name__)
    
    logger.info(f"Starting incident update/index process from blob container: {container_name} to index: {index_name}")
    
    # Initialize blob service client
    connection_string = global_config.AZURE_BLOB_STRING
    if not connection_string:
        logger.error("AZURE_STORAGE_CONNECTION_STRING environment variable not set")
        return
    
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
    container_client = blob_service_client.get_container_client(container_name)
    
    # Initialize search client
    search_client = SearchClient(endpoint=search_endpoint_uat, index_name=index_name, credential=search_credentials)
    
    # List all blob files in the container
    try:
        blob_list = container_client.list_blobs()
        
        # Filter for .txt files and apply pattern if specified
        txt_blobs = []
        for blob in blob_list:
            blob_name = blob.name.lower()
            if blob_name.endswith('.txt') and not blob.name.startswith('~'):
                if blob_name_pattern is None or blob_name_pattern.lower() in blob_name:
                    txt_blobs.append(blob)
        
        total_files = len(txt_blobs)
        logger.info(f"Found {total_files} incident text files in blob container")
        
    except Exception as e:
        logger.error(f"Error listing blobs in container {container_name}: {e}")
        return
    
    if total_files == 0:
        logger.info("No incident text files found in blob storage")
        return
        
    files_processed = 0
    incidents_updated = 0
    incidents_created = 0
    incidents_skipped = 0
    total_incidents_found = 0
    
    # Track used IDs to ensure uniqueness
    used_ids = set()
    
    for blob in txt_blobs:
        blob_name = blob.name
        files_processed += 1
        logger.info(f"Processing blob file: {blob_name} [{files_processed}/{total_files}]")
        
        try:
            # Download blob content
            blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_name)
            blob_content = blob_client.download_blob().readall().decode('utf-8', errors='replace')
            
            # Get blob properties for last modified time
            blob_properties = blob_client.get_blob_properties()
            blob_last_modified = blob_properties.last_modified
            
        except Exception as e:
            logger.error(f"Error downloading blob {blob_name}: {e}")
            continue
        
        # Parse the incident content using existing parse function (modified for content string)
        incidents = parse_incident_content(blob_content, blob_name)
        
        if not incidents:
            logger.warning(f"Skipping {blob_name} - No incidents found")
            continue
        
        total_incidents_found += len(incidents)
        
        for incident_idx, incident_data in enumerate(incidents):
            incident_id = incident_data.get('incident_id', '')
            logger.info(f"Processing incident {incident_id} ({incident_idx+1}/{len(incidents)}) from {blob_name}")
            
            # Check if incident already exists in the index
            existing_incident = None
            if incident_id:
                try:
                    # Search for existing incident by incident_id
                    search_results = search_client.search(
                        search_text="",
                        filter=f"incident_id eq '{incident_id}'",
                        select=["index_key", "incident_id", "indexed_date"],
                        top=1
                    )
                    
                    existing_incident = next(iter(search_results), None)
                    
                except Exception as e:
                    logger.warning(f"Error searching for existing incident {incident_id}: {e}")
            
            # Decide whether to update, create, or skip
            should_process = True
            action = "create"
            
            if existing_incident:
                if force_update:
                    action = "update"
                    logger.info(f"Incident {incident_id} exists - will update (force_update=True)")
                else:
                    # Compare last modified date of blob with indexed date
                    try:
                        indexed_date = datetime.fromisoformat(existing_incident['indexed_date'].replace('Z', '+00:00'))
                        
                        if blob_last_modified > indexed_date:
                            action = "update"
                            logger.info(f"Incident {incident_id} exists but blob is newer - will update")
                        else:
                            should_process = False
                            logger.info(f"Incident {incident_id} exists and is up-to-date - skipping")
                            incidents_skipped += 1
                            continue
                    except Exception as e:
                        logger.warning(f"Error comparing dates for incident {incident_id}: {e}")
                        action = "update"  # Default to update if we can't compare dates
            
            if not should_process:
                continue
            
            # Create a combined text representation for vector embedding
            content_parts = [
                f"Incident ID: {incident_data.get('incident_id', '')}",
                f"Title: {incident_data.get('title', '')}",
                f"Author: {incident_data.get('author', '')}",
                f"Author Email: {incident_data.get('author_email', '')}",
                f"Submit Date: {incident_data.get('submit_date', '')}",
                f"Business Owner: {incident_data.get('business_owner', '')}",
                f"Funding: {incident_data.get('funding', '')}",
                f"Status: {incident_data.get('status', '')}",
                f"Est. Dev Effort: {incident_data.get('est_dev_effort', '')}",
                f"Category: {incident_data.get('category', '')}",
                f"BSI: {incident_data.get('bsi', '')}",
                f"Planned Release: {incident_data.get('planned_release', '')}",
                f"Remedy/ServiceNow FETR#: {incident_data.get('remedy_servicenow_fetr', '')}",
                f"Responsible Members: {incident_data.get('responsible_members', '')}",
                f"Detailed Description: {incident_data.get('detailed_description', '')}",
                f"Comments: {incident_data.get('comments', '')}",
                f"User Sign-Off: {incident_data.get('user_sign_off', '')}",
                f"Date Signed-Off: {incident_data.get('date_signed_off', '')}",
                f"Technical Specifications Review: {incident_data.get('technical_specifications_review', '')}",
                f"Tech Specs Sign-Off: {incident_data.get('tech_specs_sign_off', '')}",
                f"Code Review: {incident_data.get('code_review', '')}",
                f"Code Review Sign-Off: {incident_data.get('code_review_sign_off', '')}",
                f"Resolution Description: {incident_data.get('resolution_description', '')}",
                f"JCL Change: {incident_data.get('jcl_change', '')}",
                f"JCL Request Number: {incident_data.get('jcl_request_number', '')}",
                f"New Window/Screen Change: {incident_data.get('new_window_screen_change', '')}",
                f"Change Window/Screen Change: {incident_data.get('change_window_screen_change', '')}",
                f"New Server: {incident_data.get('new_server', '')}",
                f"Changed Objects: {incident_data.get('changed_objects', '')}",
                f"Peer Testing Comments: {incident_data.get('peer_testing_comments', '')}",
                f"Peer Testing Sign-Off: {incident_data.get('peer_testing_sign_off', '')}",
                f"Developer Test Plan: {incident_data.get('developer_test_plan', '')}",
                f"Developer Testing Results: {incident_data.get('developer_testing_results', '')}",
                f"MOU: {incident_data.get('mou', '')}",
                f"Obsolete MOU Scope: {incident_data.get('obsolete_mou_scope', '')}",
                f"Release Notification Description: {incident_data.get('release_notification_description', '')}",
                f"Attachments: {incident_data.get('attachments', '')}"
            ]
            
            content = " ".join(content_parts)
            
            # Generate embedding for the content
            try:
                embedding_vector = embeddings.embed_query(content)
                logger.info(f"Generated embedding for incident {incident_id}")
            except Exception as e:
                logger.error(f"Error generating embedding for incident {incident_id}: {e}")
                continue
            
            # Determine the unique ID for the index_key field
            if action == "update" and existing_incident:
                # Use the existing index_key
                unique_id = existing_incident['index_key']
            else:
                # Generate a new unique ID
                if incident_id:
                    unique_id = f"incident_{incident_id}"
                    if unique_id in used_ids:
                        timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
                        unique_id = f"incident_{incident_id}_{timestamp}"
                else:
                    # Fallback if no incident ID
                    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
                    blob_hash = str(abs(hash(blob_name)) % 10000)
                    random_part = str(random.randint(1000, 9999))
                    unique_id = f"incident_{timestamp}_{blob_hash}_{random_part}"
                
                # Ensure ID is unique for new entries
                while unique_id in used_ids:
                    random_part = str(random.randint(1000, 9999))
                    unique_id = f"{unique_id}_{random_part}"
            
            used_ids.add(unique_id)
            
            # Create document for Azure Search
            document = {
                "indexed_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "index_key": unique_id,
                "incident_id": str(incident_data.get('incident_id', '')),
                "title": incident_data.get('title', ''),
                "author": incident_data.get('author', ''),
                "author_email": incident_data.get('author_email', ''),
                "submit_date": incident_data.get('submit_date'),
                "business_owner": incident_data.get('business_owner', ''),
                "funding": incident_data.get('funding', ''),
                "status": incident_data.get('status', ''),
                "est_dev_effort": incident_data.get('est_dev_effort', ''),
                "category": incident_data.get('category', ''),
                "bsi": incident_data.get('bsi', ''),
                "planned_release": incident_data.get('planned_release', ''),
                "remedy_servicenow_fetr": incident_data.get('remedy_servicenow_fetr', ''),
                "responsible_members": incident_data.get('responsible_members', ''),
                "detailed_description": incident_data.get('detailed_description', ''),
                "comments": incident_data.get('comments', ''),
                "user_sign_off": incident_data.get('user_sign_off', ''),
                "date_signed_off": incident_data.get('date_signed_off'),
                "technical_specifications_review": incident_data.get('technical_specifications_review', ''),
                "tech_specs_sign_off": incident_data.get('tech_specs_sign_off', ''),
                "code_review": incident_data.get('code_review', ''),
                "code_review_sign_off": incident_data.get('code_review_sign_off', ''),
                "resolution_description": incident_data.get('resolution_description', ''),
                "jcl_change": incident_data.get('jcl_change', ''),
                "jcl_request_number": incident_data.get('jcl_request_number', ''),
                "new_window_screen_change": incident_data.get('new_window_screen_change', ''),
                "change_window_screen_change": incident_data.get('change_window_screen_change', ''),
                "new_server": incident_data.get('new_server', ''),
                "changed_objects": incident_data.get('changed_objects', ''),
                "peer_testing_comments": incident_data.get('peer_testing_comments', ''),
                "peer_testing_sign_off": incident_data.get('peer_testing_sign_off', ''),
                "developer_test_plan": incident_data.get('developer_test_plan', ''),
                "developer_testing_results": incident_data.get('developer_testing_results', ''),
                "mou": incident_data.get('mou', ''),
                "obsolete_mou_scope": incident_data.get('obsolete_mou_scope', ''),
                "release_notification_description": incident_data.get('release_notification_description', ''),
                "attachments": incident_data.get('attachments', ''),
                "content_vector": embedding_vector,
            }
            
            # Remove fields with None values for date fields
            if document['submit_date'] is None:
                document.pop('submit_date')
            if document['date_signed_off'] is None:
                document.pop('date_signed_off')
            
            
            # Upload to Azure Search index
            try:
                if action == "update":
                    search_client.merge_or_upload_documents(documents=[document])
                    logger.info(f"Updated incident: {incident_id}")
                    incidents_updated += 1
                else:
                    search_client.upload_documents(documents=[document])
                    logger.info(f"Created new incident: {incident_id}")
                    incidents_created += 1
            except Exception as e:
                logger.error(f"Error {action}ing incident {incident_id}: {e}")
    
    logger.info(f"Incident update/index from blob storage complete!")
    logger.info(f"Summary:")
    logger.info(f"  Blob files processed: {files_processed}/{total_files}")
    logger.info(f"  Total incidents found: {total_incidents_found}")
    logger.info(f"  New incidents created: {incidents_created}")
    logger.info(f"  Existing incidents updated: {incidents_updated}")
    logger.info(f"  Incidents skipped (up-to-date): {incidents_skipped}")


def parse_incident_content(content, source_name):
    """
    Parse incident content from a string that may contain multiple incidents.
    This is similar to parse_incident_file but works with content string instead of file path.
    
    Args:
        content (str): Text content containing incident data
        source_name (str): Name of the source (for logging purposes)
    
    Returns:
        list: List of dictionaries, each containing data for one incident
    """
    try:
        # Setup logger if not already available
        try:
            logger
        except NameError:
            import logging
            logging.basicConfig(level=logging.INFO)
            logger = logging.getLogger(__name__)
        
        # Define all the fields we're looking for with their normalized names
        fields_map = {
            'Incident ID:': 'incident_id',
            'Title:': 'title',
            'Author:': 'author',
            'Author Email:': 'author_email',
            'Submit Date:': 'submit_date',
            'Business Owner:': 'business_owner',
            'Funding:': 'funding',
            'Status:': 'status',
            'Est. Dev Effort:': 'est_dev_effort',
            'Category:': 'category',
            'BSI:': 'bsi',
            'Planned Release:': 'planned_release',
            'Remedy/ServiceNow FETR#:': 'remedy_servicenow_fetr',
            'Responsible Members:': 'responsible_members',
            'Detailed Description:': 'detailed_description',
            'Comments:': 'comments',
            'User Sign-Off:': 'user_sign_off',
            'Date Signed-Off:': 'date_signed_off',
            'Technical Specifications Review:': 'technical_specifications_review',
            'Tech Specs Sign-Off:': 'tech_specs_sign_off',
            'Code Review:': 'code_review',
            'Code Review Sign-Off:': 'code_review_sign_off',
            'Resolution Description:': 'resolution_description',
            'JCL Change:': 'jcl_change',
            'JCL Request Number:': 'jcl_request_number',
            'New Window/Screen Change:': 'new_window_screen_change',
            'Change Window/Screen Change:': 'change_window_screen_change',
            'New Server:': 'new_server',
            'Changed Objects:': 'changed_objects',
            'Peer Testing Comments:': 'peer_testing_comments',
            'Peer Testing Sign-Off:': 'peer_testing_sign_off',
            'Developer Test Plan:': 'developer_test_plan',
            'Developer Testing Results:': 'developer_testing_results',
            'MOU:': 'mou',
            'Obsolete MOU Scope:': 'obsolete_mou_scope',
            'Release Notification Description:': 'release_notification_description'
        }
        
        # Find the incident separator pattern
        lines = content.splitlines()
        
        # Look for a consistent separator between incidents
        incident_blocks = []
        current_block = []
        separator_pattern = "-" * 10  # Assuming incidents are separated by dashed lines
        
        # If there's no clear separator, we'll try to identify incidents by the Incident ID field
        in_incident = False
        
        for line in lines:
            stripped_line = line.strip()
            
            # Check if this is a separator line
            if separator_pattern in stripped_line:
                # If we have collected some content, save it as an incident block
                if current_block:
                    incident_blocks.append("\n".join(current_block))
                    current_block = []
                in_incident = False
                continue
                
            # Alternative approach: identify incidents by the Incident ID field
            if stripped_line.startswith("Incident ID:"):
                # If we were already in an incident, save the previous one
                if in_incident and current_block:
                    incident_blocks.append("\n".join(current_block))
                    current_block = []
                in_incident = True
                
            # Add the line to current block if we're in an incident
            if in_incident or stripped_line.startswith("Incident ID:"):
                current_block.append(line)
        
        # Don't forget the last block
        if current_block:
            incident_blocks.append("\n".join(current_block))
        
        # If we didn't find multiple incident blocks using our approach,
        # try an alternative method to split by ===== or blank lines
        if len(incident_blocks) <= 1:
            incident_blocks = []
            current_block = []
            
            for line in lines:
                if line.strip().startswith("===") or (line.strip() == "" and "Incident ID:" in "".join(current_block)):
                    if "Incident ID:" in "".join(current_block):
                        incident_blocks.append("\n".join(current_block))
                        current_block = []
                    continue
                current_block.append(line)
            
            if current_block and "Incident ID:" in "".join(current_block):
                incident_blocks.append("\n".join(current_block))
        
        # If we still don't have multiple incident blocks and the content contains multiple Incident IDs,
        # try to split by blank lines before Incident ID
        if len(incident_blocks) <= 1 and content.count("Incident ID:") > 1:
            incident_blocks = []
            content_parts = content.split("\n\nIncident ID:")
            
            if len(content_parts) > 1:
                # First part might not have the prefix
                if "Incident ID:" in content_parts[0]:
                    incident_blocks.append(content_parts[0])
                
                # Add the prefix back to the rest of the parts
                for part in content_parts[1:]:
                    incident_blocks.append("Incident ID:" + part)
        
        # If we still only have one block but multiple Incident IDs, we'll just use the whole content
        if len(incident_blocks) <= 1 and content.count("Incident ID:") > 1:
            logger.warning(f"Failed to separate multiple incidents in {source_name}. Processing as a single content block.")
            incident_blocks = [content]
        
        # Parse each incident block
        incidents = []
        
        for idx, block in enumerate(incident_blocks):
            block_lines = block.splitlines()
            incident_data = {}
            i = 0
            
            while i < len(block_lines):
                line = block_lines[i].strip()
                
                # Check for attachments section
                if line == 'Attachments:':
                    attachments = []
                    i += 1
                    # Process indented attachment lines
                    while i < len(block_lines) and (not block_lines[i].strip() or block_lines[i].startswith('  ')):
                        attachment_line = block_lines[i].strip()
                        if attachment_line:
                            # Extract just the filename, stripping numbering
                            if '. ' in attachment_line:
                                attachment = attachment_line.split('. ', 1)[1]
                            else:
                                attachment = attachment_line
                            attachments.append(attachment)
                        i += 1
                    # Join all attachments with semicolons
                    incident_data['attachments'] = "; ".join(attachments)
                    continue
                
                # Process regular fields
                for field_prefix, field_name in fields_map.items():
                    if line.startswith(field_prefix):
                        value = line[len(field_prefix):].strip()
                        
                        # Handle "None" values first
                        if value.lower() in ['none', 'n/a']:
                            # For date fields, we'll set them to null rather than empty string
                            if field_name in ['submit_date', 'date_signed_off']:
                                incident_data[field_name] = None
                            else:
                                incident_data[field_name] = ''
                        else:
                            # Handle date fields - convert to proper format for Azure Search
                            if field_name in ['submit_date', 'date_signed_off'] and value:
                                try:
                                    from dateutil import parser
                                    parsed_date = parser.parse(value)
                                    if not parsed_date.tzinfo:
                                        from datetime import timezone
                                        parsed_date = parsed_date.replace(tzinfo=timezone.utc)
                                    value = parsed_date.isoformat()
                                    incident_data[field_name] = value
                                except Exception as e:
                                    logger.warning(f"Could not parse date {value}: {e}")
                                    incident_data[field_name] = None  # Use null for invalid dates
                            else:
                                incident_data[field_name] = value
                        break
                
                i += 1
            
            # Only add the incident if it has an ID
            if 'incident_id' in incident_data and incident_data['incident_id']:
                logger.info(f"Found incident ID {incident_data['incident_id']} in block {idx+1}")
                incidents.append(incident_data)
            else:
                logger.warning(f"Skipping block {idx+1} in {source_name} - No incident ID found")
        
        logger.info(f"Extracted {len(incidents)} incidents from {source_name}")
        return incidents
    
    except Exception as e:
        logger.error(f"Error parsing incident content from {source_name}: {e}")
        import traceback
        traceback.print_exc()
        return []

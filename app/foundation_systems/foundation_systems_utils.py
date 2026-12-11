import requests
import os
import datetime
import re
from .sharepoint_api_utils import validate_and_acquire_token
from azure.storage.blob import BlobServiceClient
from app.config import Config
# Initialize global config
global_config = Config()


SHAREPOINT_SITE_URL = global_config.SHAREPOINT_SITE_URL
CONTAINER_NAME = global_config.FS_CONTAINER_NAME


def get_incident_details():
    """
    Retrieves detailed incident information from the FS Incident Database in SharePoint.
    Returns all available incidents using pagination if needed for large lists.
    
    Returns:
        list: A list of dictionaries containing detailed incident information
    """

    site = SHAREPOINT_SITE_URL.split('sites/')[1] if 'sites/' in SHAREPOINT_SITE_URL else "FoundationSystems-ITMembership"
    list_name = "FS%20Incident%20Database"
    
    # Define fields to select using their correct internal names
    select_fields = [
        "Title", 
        "Incident_x002d_Title", 
        "Author/Title", 
        "Author/EMail", 
        "Created",
        "Submit_x0020_Date",
        "Business_x0020_Owner", 
        "Funding", 
        "Status", 
        "Est_x002e__x0020_Dev_x0020_Effor", 
        "Category", 
        "BSI", 
        "Planned_x0020_Release", 
        "Remedy_x0020_Request_x0020__x002",
        "Responsible_x0020_Members", 
        "Detailed_x0020_Description", 
        "Comments",
        "User_x0020_Sign_x002d_Off", 
        "Date_x0020_Signed_x002d_Off", 
        "Technical_x0020_Specifications_x", 
        "Reviewed_x0020_Sign_x002d_Off_x0", 
        "Code_x0020_Review",
        "Reviewed_x0020_Sign_x002d_Off_x00", 
        "Resolution_x0020_Description", 
        "JCL_x0020_Change", 
        "JCL_x0020_Request_x0020_Number", 
        "New_x0020_Window_x002f_Screen_x0",
        "Change_x0020_Window_x002f_Screen", 
        "New_x0020_Server", 
        "Changed_x0020_Objects",
        "Peer_x0020_Testing_x0020_Comment", 
        "Peer_x0020_Testing_x0020_Sign_x0", 
        "Developer_x0020_Test_x0020_Plan",
        "Developer_x0020_Testing_x0020_Re", 
        "MOU", 
        "Obsolete_x0020_MOU_x0020_Scope_x",
        "Release_x0020_Notification_x0020", 
        "All_x0020_Attachements"
    ]
    
    access_token = validate_and_acquire_token()
    
    headers = {
        'Content-Type': 'application/json;odata=verbose',
        'Accept': 'application/json;odata=verbose',
        'Authorization': f'Bearer {access_token}'
    }
    
    incidents = []
    page_count = 0
    next_url = (f"https://sp-cloud.kp.org/sites/{site}/_api/web/lists/getbytitle('{list_name}')/items"
                f"?$select={','.join(select_fields)},AttachmentFiles"
                f"&$expand=Author,AttachmentFiles&$top=5000&$orderby=ID desc")
    
    try:
        while next_url:
            page_count += 1
            print(f"Retrieving page {page_count} of incident details...")
            print(f"URL: {next_url}")
            
            response = requests.get(next_url, headers=headers)
            
            if response.status_code == 200:
                data = response.json()
                if 'd' in data and 'results' in data['d']:
                    # Process current page results
                    page_items = data['d']['results']
                    print(f"Retrieved {len(page_items)} incidents on page {page_count}")
                    
                    for item in page_items:
                        # Process attachments
                        attachments = []
                        if 'AttachmentFiles' in item and 'results' in item['AttachmentFiles']:
                            for attachment in item['AttachmentFiles']['results']:
                                attachment_info = {
                                    'fileName': attachment.get('FileName', ''),
                                    'serverRelativeUrl': attachment.get('ServerRelativeUrl', '')
                                }
                                attachments.append(attachment_info)
                        
                        incident_info = {
                            'ID': item.get('Title', 'N/A'),
                            'Title': item.get('Incident_x002d_Title', 'N/A'),
                            'Author': item.get('Author', {}).get('Title', 'Unknown'),
                            'AuthorEmail': item.get('Author', {}).get('EMail', 'Unknown'),
                            'SubmitDate': item.get('Submit_x0020_Date', item.get('Created', 'N/A')),
                            'BusinessOwner': item.get('Business_x0020_Owner', 'N/A'),
                            'Funding': item.get('Funding', 'N/A'),
                            'Status': item.get('Status', 'N/A'),
                            'EstDevEffort': item.get('Est_x002e__x0020_Dev_x0020_Effor', 'N/A'),
                            'Category': item.get('Category', 'N/A'),
                            'BSI': item.get('BSI', 'N/A'),
                            'PlannedRelease': item.get('Planned_x0020_Release', 'N/A'),
                            'RemedyServiceNowFETR': item.get('Remedy_x0020_Request_x0020__x002', 'N/A'),
                            'ResponsibleMembers': item.get('Responsible_x0020_Members', 'N/A'),
                            'DetailedDescription': item.get('Detailed_x0020_Description', 'N/A'),
                            'Comments': item.get('Comments', 'N/A'),
                            'UserSignOff': item.get('User_x0020_Sign_x002d_Off', 'N/A'),
                            'DateSignedOff': item.get('Date_x0020_Signed_x002d_Off', 'N/A'),
                            'TechSpecsReview': item.get('Technical_x0020_Specifications_x', 'N/A'),
                            'TechSpecsSignOff': item.get('Reviewed_x0020_Sign_x002d_Off_x0', 'N/A'),
                            'CodeReview': item.get('Code_x0020_Review', 'N/A'),
                            'CodeReviewSignOff': item.get('Reviewed_x0020_Sign_x002d_Off_x00', 'N/A'),
                            'ResolutionDescription': item.get('Resolution_x0020_Description', 'N/A'),
                            'JCLChange': item.get('JCL_x0020_Change', 'N/A'),
                            'JCLRequestNumber': item.get('JCL_x0020_Request_x0020_Number', 'N/A'),
                            'NewWindowScreenChange': item.get('New_x0020_Window_x002f_Screen_x0', 'N/A'),
                            'ChangeWindowScreenChange': item.get('Change_x0020_Window_x002f_Screen', 'N/A'),
                            'NewServer': item.get('New_x0020_Server', 'N/A'),
                            'ChangedObjects': item.get('Changed_x0020_Objects', 'N/A'),
                            'PeerTestingComments': item.get('Peer_x0020_Testing_x0020_Comment', 'N/A'),
                            'PeerTestingSignOff': item.get('Peer_x0020_Testing_x0020_Sign_x0', 'N/A'),
                            'DeveloperTestPlan': item.get('Developer_x0020_Test_x0020_Plan', 'N/A'),
                            'DeveloperTestingResults': item.get('Developer_x0020_Testing_x0020_Re', 'N/A'),
                            'MOU': item.get('MOU', 'N/A'),
                            'ObsoleteMOUScope': item.get('Obsolete_x0020_MOU_x0020_Scope_x', 'N/A'),
                            'ReleaseNotificationDesc': item.get('Release_x0020_Notification_x0020', 'N/A'),
                            'Attachments': attachments,
                        }
                        print("Processing incident:", incident_info['ID'])
                        incidents.append(incident_info)
                    
                    # Check if there's a next page
                    if '__next' in data['d']:
                        next_url = data['d']['__next']
                        print(f"Found next page URL: {next_url}")
                    else:
                        next_url = None
                        print("No more pages available")
                else:
                    print("Unexpected response structure:", data)
                    break
            else:
                print(f"Failed to retrieve incidents. Status code: {response.status_code}")
                print(f"Response: {response.text[:200]}...")
                break
                
    except Exception as error:
        print(f"Error retrieving incident details: {str(error)}")
        import traceback
        traceback.print_exc()
    
    print(f"Total incidents retrieved across {page_count} pages: {len(incidents)}")
    return incidents


def get_latest_incidents(since_timestamp=None):
    """
    Retrieves incidents created or modified since the provided timestamp.
    
    Args:
        since_timestamp (datetime, optional): Only return incidents created/modified 
                                             after this timestamp. If None, returns all incidents.
    
    Returns:
        list: A list of dictionaries containing incident information for new/modified incidents
    """
    # Use site from the SHAREPOINT_SITE_URL environment variable
    # Extract just the site path part without the domain
    site_path = SHAREPOINT_SITE_URL.split('sites/')[1] if 'sites/' in SHAREPOINT_SITE_URL else "FoundationSystems-ITMembership"
    list_name = "FS%20Incident%20Database"
    
    # Define fields to select using their correct internal names
    select_fields = [
        "Title", 
        "Incident_x002d_Title", 
        "Author/Title", 
        "Author/EMail", 
        "Created",
        "Modified",
        "Submit_x0020_Date",
        "Business_x0020_Owner", 
        "Funding", 
        "Status", 
        "Est_x002e__x0020_Dev_x0020_Effor", 
        "Category", 
        "BSI", 
        "Planned_x0020_Release", 
        "Remedy_x0020_Request_x0020__x002",
        "Responsible_x0020_Members", 
        "Detailed_x0020_Description", 
        "Comments",
        "User_x0020_Sign_x002d_Off", 
        "Date_x0020_Signed_x002d_Off", 
        "Technical_x0020_Specifications_x", 
        "Reviewed_x0020_Sign_x002d_Off_x0", 
        "Code_x0020_Review",
        "Reviewed_x0020_Sign_x002d_Off_x00", 
        "Resolution_x0020_Description", 
        "JCL_x0020_Change", 
        "JCL_x0020_Request_x0020_Number", 
        "New_x0020_Window_x002f_Screen_x0",
        "Change_x0020_Window_x002f_Screen", 
        "New_x0020_Server", 
        "Changed_x0020_Objects",
        "Peer_x0020_Testing_x0020_Comment", 
        "Peer_x0020_Testing_x0020_Sign_x0", 
        "Developer_x0020_Test_x0020_Plan",
        "Developer_x0020_Testing_x0020_Re", 
        "MOU", 
        "Obsolete_x0020_MOU_x0020_Scope_x",
        "Release_x0020_Notification_x0020", 
        "All_x0020_Attachements"
    ]
    
    access_token = validate_and_acquire_token()
    
    headers = {
        'Content-Type': 'application/json;odata=verbose',
        'Accept': 'application/json;odata=verbose',
        'Authorization': f'Bearer {access_token}'
    }
    
    incidents = []
    page_count = 0
    
    # Use consistent URL construction with base domain and site path properly separated
    base_domain = "https://sp-cloud.kp.org"
    
    # Build the base URL
    base_url = (f"{base_domain}/sites/{site_path}/_api/web/lists/getbytitle('{list_name}')/items"
                f"?$select={','.join(select_fields)},AttachmentFiles"
                f"&$expand=Author,AttachmentFiles&$top=5000&$orderby=Modified desc")
    
    # Add filter for timestamp if provided
    filter_clause = ""
    if since_timestamp:
        # Format the timestamp in ISO 8601 format for OData filtering
        # Format: 2022-08-11T14:00:00Z
        iso_timestamp = since_timestamp.strftime('%Y-%m-%dT%H:%M:%SZ')
        filter_clause = f"&$filter=Modified ge datetime'{iso_timestamp}'"
        print(f"Filtering for incidents modified since: {iso_timestamp}")
    
    next_url = base_url + filter_clause
    
    try:
        while next_url:
            page_count += 1
            print(f"Retrieving page {page_count} of latest incident details...")
            print(f"URL: {next_url}")
            
            response = requests.get(next_url, headers=headers)
            
            if response.status_code == 200:
                data = response.json()
                if 'd' in data and 'results' in data['d']:
                    # Process current page results
                    page_items = data['d']['results']
                    print(f"Retrieved {len(page_items)} new/modified incidents on page {page_count}")
                    
                    for item in page_items:
                        # Process attachments
                        attachments = []
                        if 'AttachmentFiles' in item and 'results' in item['AttachmentFiles']:
                            for attachment in item['AttachmentFiles']['results']:
                                attachment_info = {
                                    'fileName': attachment.get('FileName', ''),
                                    'serverRelativeUrl': attachment.get('ServerRelativeUrl', '')
                                }
                                attachments.append(attachment_info)
                        
                        incident_info = {
                            'ID': item.get('Title', 'N/A'),
                            'Title': item.get('Incident_x002d_Title', 'N/A'),
                            'Author': item.get('Author', {}).get('Title', 'Unknown'),
                            'AuthorEmail': item.get('Author', {}).get('EMail', 'Unknown'),
                            'Created': item.get('Created', 'N/A'),
                            'Modified': item.get('Modified', 'N/A'),
                            'SubmitDate': item.get('Submit_x0020_Date', item.get('Created', 'N/A')),
                            'BusinessOwner': item.get('Business_x0020_Owner', 'N/A'),
                            'Funding': item.get('Funding', 'N/A'),
                            'Status': item.get('Status', 'N/A'),
                            'EstDevEffort': item.get('Est_x002e__x0020_Dev_x0020_Effor', 'N/A'),
                            'Category': item.get('Category', 'N/A'),
                            'BSI': item.get('BSI', 'N/A'),
                            'PlannedRelease': item.get('Planned_x0020_Release', 'N/A'),
                            'RemedyServiceNowFETR': item.get('Remedy_x0020_Request_x0020__x002', 'N/A'),
                            'ResponsibleMembers': item.get('Responsible_x0020_Members', 'N/A'),
                            'DetailedDescription': item.get('Detailed_x0020_Description', 'N/A'),
                            'Comments': item.get('Comments', 'N/A'),
                            'UserSignOff': item.get('User_x0020_Sign_x002d_Off', 'N/A'),
                            'DateSignedOff': item.get('Date_x0020_Signed_x002d_Off', 'N/A'),
                            'TechSpecsReview': item.get('Technical_x0020_Specifications_x', 'N/A'),
                            'TechSpecsSignOff': item.get('Reviewed_x0020_Sign_x002d_Off_x0', 'N/A'),
                            'CodeReview': item.get('Code_x0020_Review', 'N/A'),
                            'CodeReviewSignOff': item.get('Reviewed_x0020_Sign_x002d_Off_x00', 'N/A'),
                            'ResolutionDescription': item.get('Resolution_x0020_Description', 'N/A'),
                            'JCLChange': item.get('JCL_x0020_Change', 'N/A'),
                            'JCLRequestNumber': item.get('JCL_x0020_Request_x0020_Number', 'N/A'),
                            'NewWindowScreenChange': item.get('New_x0020_Window_x002f_Screen_x0', 'N/A'),
                            'ChangeWindowScreenChange': item.get('Change_x0020_Window_x002f_Screen', 'N/A'),
                            'NewServer': item.get('New_x0020_Server', 'N/A'),
                            'ChangedObjects': item.get('Changed_x0020_Objects', 'N/A'),
                            'PeerTestingComments': item.get('Peer_x0020_Testing_x0020_Comment', 'N/A'),
                            'PeerTestingSignOff': item.get('Peer_x0020_Testing_x0020_Sign_x0', 'N/A'),
                            'DeveloperTestPlan': item.get('Developer_x0020_Test_x0020_Plan', 'N/A'),
                            'DeveloperTestingResults': item.get('Developer_x0020_Testing_x0020_Re', 'N/A'),
                            'MOU': item.get('MOU', 'N/A'),
                            'ObsoleteMOUScope': item.get('Obsolete_x0020_MOU_x0020_Scope_x', 'N/A'),
                            'ReleaseNotificationDesc': item.get('Release_x0020_Notification_x0020', 'N/A'),
                            'Attachments': attachments,
                        }
                        print(f"Processing incident: {incident_info['ID']} (Modified: {incident_info['Modified']})")
                        incidents.append(incident_info)
                    
                    # Check if there's a next page
                    if '__next' in data['d']:
                        next_url = data['d']['__next']
                        print(f"Found next page URL: {next_url}")
                    else:
                        next_url = None
                        print("No more pages available")
                else:
                    print("Unexpected response structure:", data)
                    break
            else:
                print(f"Failed to retrieve incidents. Status code: {response.status_code}")
                print(f"Response: {response.text[:200]}...")
                break
                
    except Exception as error:
        print(f"Error retrieving latest incident details: {str(error)}")
        import traceback
        traceback.print_exc()
    
    print(f"Total new incidents retrieved across {page_count} pages: {len(incidents)}")
    return incidents

def save_incident_details_to_blob(container_name=None, blob_name=None, incidents=None):
    """
    Retrieves incident details and saves them to Azure Blob Storage.
    
    Args:
        container_name (str, optional): Name of the blob container.
        blob_name (str, optional): Name of the blob file. If None, generates a name with timestamp.
        incidents (list, optional): List of incident dictionaries to save. If None, retrieves all incidents.
    
    Returns:
        str: URL of the saved blob file or None if failed
    """

    
    # Function to clean HTML content (same as in save_incident_details_to_file)
    def clean_html(html_content):
        if not html_content or html_content == 'N/A':
            return 'None'
            
        # Check if it contains HTML
        if '<' in str(html_content) and '>' in str(html_content):
            # Remove HTML tags
            html_content = re.sub(r'<[^>]+>', ' ', str(html_content))
            # Replace HTML entities
            html_content = html_content.replace('&nbsp;', ' ')
            html_content = html_content.replace('&lt;', '<')
            html_content = html_content.replace('&gt;', '>')
            html_content = html_content.replace('&amp;', '&')
            html_content = html_content.replace('&quot;', '"')
            html_content = html_content.replace('&#58;', ':')
            html_content = html_content.replace('&#160;', ' ')
            # Remove excessive spaces
            html_content = re.sub(r'\s+', ' ', html_content)
            # Remove leading/trailing spaces
            html_content = html_content.strip()
            
        return html_content
    
    # If incidents not provided, retrieve them
    if incidents is None:
        incidents = get_incident_details()
    
    if not incidents:
        print("No incident details retrieved or an error occurred.")
        return None
    
    # Set default values
    if container_name is None:
        container_name = global_config.CONTAINER_NAME
    
    if blob_name is None:
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        blob_name = f"incident_details_{timestamp}.txt"
    
    try:
        # Get Azure Storage connection string from environment variables
        connection_string = global_config.AZURE_BLOB_STRING
        if not connection_string:
            print("Error: AZURE_STORAGE_CONNECTION_STRING environment variable not set")
            return None
        
        # Create blob service client
        blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        
        # Create container if it doesn't exist
        try:
            container_client = blob_service_client.get_container_client(container_name)
            container_client.get_container_properties()
        except:
            print(f"Container '{container_name}' doesn't exist. Creating it...")
            blob_service_client.create_container(container_name)
        
        # Prepare the content
        content_lines = []
        content_lines.append(f"=== Detailed Information for {len(incidents)} Incidents ===\n\n")
        
        for item in incidents:
            content_lines.append(f"Incident ID: {item['ID']}\n")
            content_lines.append(f"Title: {clean_html(item['Title'])}\n")
            content_lines.append(f"Author: {clean_html(item['Author'])}\n")
            content_lines.append(f"Author Email: {clean_html(item['AuthorEmail'])}\n")
            content_lines.append(f"Submit Date: {clean_html(item['SubmitDate'])}\n")
            # Add Modified date if available
            if 'Modified' in item:
                content_lines.append(f"Last Modified: {clean_html(item['Modified'])}\n")
            content_lines.append(f"Business Owner: {clean_html(item['BusinessOwner'])}\n")
            content_lines.append(f"Funding: {clean_html(item['Funding'])}\n")
            content_lines.append(f"Status: {clean_html(item['Status'])}\n")
            content_lines.append(f"Est. Dev Effort: {clean_html(item['EstDevEffort'])}\n")
            content_lines.append(f"Category: {clean_html(item['Category'])}\n")
            content_lines.append(f"BSI: {clean_html(item['BSI'])}\n")
            content_lines.append(f"Planned Release: {clean_html(item['PlannedRelease'])}\n")
            content_lines.append(f"Remedy/ServiceNow FETR#: {clean_html(item['RemedyServiceNowFETR'])}\n")
            content_lines.append(f"Responsible Members: {clean_html(item['ResponsibleMembers'])}\n")
            content_lines.append(f"Detailed Description: {clean_html(item['DetailedDescription'])}\n")
            content_lines.append(f"Comments: {clean_html(item['Comments'])}\n")
            content_lines.append(f"User Sign-Off: {clean_html(item['UserSignOff'])}\n")
            content_lines.append(f"Date Signed-Off: {clean_html(item['DateSignedOff'])}\n")
            content_lines.append(f"Technical Specifications Review: {clean_html(item['TechSpecsReview'])}\n")
            content_lines.append(f"Tech Specs Sign-Off: {clean_html(item['TechSpecsSignOff'])}\n")
            content_lines.append(f"Code Review: {clean_html(item['CodeReview'])}\n")
            content_lines.append(f"Code Review Sign-Off: {clean_html(item['CodeReviewSignOff'])}\n")
            content_lines.append(f"Resolution Description: {clean_html(item['ResolutionDescription'])}\n")
            content_lines.append(f"JCL Change: {clean_html(item['JCLChange'])}\n")
            content_lines.append(f"JCL Request Number: {clean_html(item['JCLRequestNumber'])}\n")
            content_lines.append(f"New Window/Screen Change: {clean_html(item['NewWindowScreenChange'])}\n")
            content_lines.append(f"Change Window/Screen Change: {clean_html(item['ChangeWindowScreenChange'])}\n")
            content_lines.append(f"New Server: {clean_html(item['NewServer'])}\n")
            content_lines.append(f"Changed Objects: {clean_html(item['ChangedObjects'])}\n")
            content_lines.append(f"Peer Testing Comments: {clean_html(item['PeerTestingComments'])}\n")
            content_lines.append(f"Peer Testing Sign-Off: {clean_html(item['PeerTestingSignOff'])}\n")
            content_lines.append(f"Developer Test Plan: {clean_html(item['DeveloperTestPlan'])}\n")
            content_lines.append(f"Developer Testing Results: {clean_html(item['DeveloperTestingResults'])}\n")
            content_lines.append(f"MOU: {clean_html(item['MOU'])}\n")
            content_lines.append(f"Obsolete MOU Scope: {clean_html(item['ObsoleteMOUScope'])}\n")
            content_lines.append(f"Release Notification Description: {clean_html(item['ReleaseNotificationDesc'])}\n")
            
            # Improved attachment handling that uses SharePoint's native attachment data
            attachments = item['Attachments']
            if attachments:
                content_lines.append("Attachments:\n")
                for idx, attachment in enumerate(attachments, 1):
                    content_lines.append(f"  {idx}. {attachment['fileName']}\n")
            else:
                content_lines.append("Attachments: None\n")
            
            content_lines.append("-" * 50 + "\n")
        
        content_lines.append(f"\nTotal incidents saved: {len(incidents)}\n")
        content_lines.append(f"Generated on: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        
        # Join all content into a single string
        content = ''.join(content_lines)
        
        # Upload to blob storage
        blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_name)
        blob_client.upload_blob(content, overwrite=True, encoding='utf-8')
        
        # Get the blob URL
        blob_url = blob_client.url
        
        print(f"Incident details saved to blob storage: {blob_url}")
        print(f"Container: {container_name}")
        print(f"Blob name: {blob_name}")
        print(f"Total incidents saved: {len(incidents)}")
        
        return blob_url
    
    except Exception as e:
        print(f"Error saving incident details to blob storage: {str(e)}")
        import traceback
        traceback.print_exc()
        return None

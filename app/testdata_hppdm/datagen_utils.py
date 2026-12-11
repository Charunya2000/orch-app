"""
Utility functions for Jira integration and JSON/text processing.
Includes Jira API client, LLM error formatting, and JSON extraction helpers.
"""

import json
import re
import requests
from typing import Dict, List
from app.config import Config
from app._KPLangChainLLMNexus import KPLangChainLLM

# Initialize global config
global_config = Config()


def extract_json(text: str) -> List[Dict]:
    """
    Extract JSON array from text that may contain markdown code blocks or other formatting.
    
    Args:
        text: Text containing JSON array
        
    Returns:
        Parsed JSON list or None if extraction fails
    """
    # Find the first '[' and last ']'
    start = text.find('[')
    end = text.rfind(']') + 1
    
    if start >= 0 and end > start:
        json_text = text[start:end]
        try:
            return json.loads(json_text)
        except json.JSONDecodeError:
            # If that fails, try to find code blocks (```json ... ```)
            matches = re.findall(r'```(?:json)?\s*([\s\S]*?)```', text)
            if matches:
                for match in matches:
                    if match.strip().startswith('[') and match.strip().endswith(']'):
                        try:
                            return json.loads(match.strip())
                        except:
                            continue
    return None


def extract_transformation_details(text: str) -> Dict:
    """
    Extract transformation details from text that might contain JSON.
    Handles multiple transformations and value specifications.
    
    Args:
        text: Text containing JSON object with transformation details
        
    Returns:
        Parsed JSON dict or empty dict if extraction fails
    """
    # Remove any leading/trailing whitespace
    text = text.strip()
    
    # Handle markdown code blocks
    if "```" in text:
        # Extract content between code blocks
        match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', text)
        if match:
            text = match.group(1).strip()
    
    # Try to find JSON object pattern - ENHANCED for complex JSON
    match = re.search(r'\{.*\}', text, re.DOTALL)  # Changed to handle nested structures
    if match:
        text = match.group(0)
    
    try:
        # Parse the JSON
        result = json.loads(text)
        
        # Post-process transformations to clean up values
        if "transformations" in result:
            for transformation in result["transformations"]:
                if "values" in transformation and transformation["values"]:
                    # Clean up the values list
                    clean_values = []
                    for val in transformation["values"]:
                        if isinstance(val, str):
                            val = val.strip()
                            # Handle common representations of null
                            if val.lower() in ['null', 'none', 'n/a', '']:
                                clean_values.append(None)
                            else:
                                clean_values.append(val)
                        else:
                            clean_values.append(val)
                    transformation["values"] = clean_values
        
        return result
    except json.JSONDecodeError:
        # Try fixing common JSON issues
        # Add quotes to keys without quotes
        fixed_text = re.sub(r'([{,]\s*)(\w+)(\s*:)', r'\1"\2"\3', text)
        try:
            return json.loads(fixed_text)
        except:
            return {}


def map_json_records_split(records: List[Dict]) -> List[Dict]:
    """
    Split records with "||" delimited values into multiple records.
    
    Args:
        records: List of record dictionaries
        
    Returns:
        List of expanded records after splitting
    """
    if not records:
        return []
        
    mapped_records = []
    
    for record in records:
        # Find keys with string values containing "||"
        keys_with_split_values = {}
        for key, value in record.items():
            if isinstance(value, str) and "||" in value:
                keys_with_split_values[key] = value.split("||")
        
        # If no split values found, keep the record as is and continue to next record
        if not keys_with_split_values:
            mapped_records.append(record.copy())
            continue
        
        # Determine the number of new records to create
        num_new_records = max((len(values) for values in keys_with_split_values.values()), default=1)
        
        # Create new records
        for i in range(num_new_records):
            new_record = {}
            for key, value in record.items():
                if key in keys_with_split_values:
                    values_list = keys_with_split_values[key]
                    # Handle the case where we might run out of values
                    if i < len(values_list):
                        new_record[key] = values_list[i]
                    else:
                        # Use the last available value if we run out
                        new_record[key] = values_list[-1]
                else:
                    new_record[key] = value
            mapped_records.append(new_record)
    
    return mapped_records


def get_jira_defect(jira_key: str) -> Dict:
    """
    Fetch Jira ticket details from Jira API.
    
    Args:
        jira_key: Jira ticket key (e.g., "HPPDM-1234")
        
    Returns:
        Dict containing ticket summary and description, or error message
    """
    url = f'{global_config.JIRA_BASE_URL}/search'
    headers = {
        "Authorization": f"Bearer {global_config.JIRA_TOKEN}",
        "Accept": "application/json",
        "Content-Type": "application/json" 
    }
    payload = json.dumps({
        "fields": [
            "summary",
            "description", 
        ],
        "jql": f'key = "{jira_key}"',
        "maxResults": 1
    })
    
    try: 
        jira_response = requests.request(
            "POST",
            url,
            data=payload,
            headers=headers
        )
        
        # Check if request was successful
        if jira_response.status_code != 200:
            return {"error": f"Jira API returned status {jira_response.status_code}. Please verify the ticket number and permissions."}
        
        response_data = jira_response.json()
        
        # Check if any issues were found
        if not response_data.get("issues") or len(response_data["issues"]) == 0:
            return {"error": f"Jira ticket '{jira_key}' not found. Please verify the ticket number exists and you have access to it."}
        
        issue_response = response_data["issues"][0]["fields"]
        issue_response = {
            "summary": issue_response['summary'],
            "description": issue_response["description"]
        }
        return issue_response
    except Exception as e:
        return {"error": f"Failed to access Jira ticket '{jira_key}'. Please verify the ticket number and your access permissions."}


async def make_error_user_friendly_with_llm(
    error_message: str, 
    issue_key: str = None, 
    source_type: str = None,
    llm: KPLangChainLLM = None
) -> str:
    """
    Use LLM to convert technical error messages to simple, user-friendly messages.
    
    Args:
        error_message: Technical error message to convert
        issue_key: Optional Jira ticket key for context
        source_type: Optional source type (SQL, File, etc.) for context
        llm: LLM instance to use for conversion
        
    Returns:
        User-friendly error message
    """
    try:
        # Create a simple prompt for the LLM
        error_prompt = f"""
        Convert this technical error into a simple, one-sentence user-friendly message:
        
        Error: {error_message}
        Context: Jira ticket {issue_key or 'N/A'}, Source: {source_type or 'Unknown'}
        
        Make it:
        - One short sentence (10 words max)
        - No technical jargon
        - Tell user what went wrong and what to do
        
        Examples:
        "Database connection failed" 
        "Column 'xyz' not found, check region file format" 
        "Login failed for user" 
        
        Response (one sentence only):
        """
        
        # Use the provided LLM instance
        if llm is None:
            return f"Processing failed for ticket {issue_key or 'N/A'} - contact support"
        
        response = await llm._agenerate([error_prompt])
        
        # Extract the response text from LLMResult
        if hasattr(response, 'generations') and response.generations:
            friendly_message = response.generations[0][0].text.strip()
        elif isinstance(response, dict) and 'text' in response:
            friendly_message = response['text'].strip()
        elif hasattr(response, 'content'):
            friendly_message = response.content.strip()
        else:
            friendly_message = str(response).strip()
        
        # Clean up the response - remove any extra formatting
        friendly_message = friendly_message.strip('"').strip("'").strip()
        
        # Ensure it's not empty and reasonably short
        if not friendly_message or len(friendly_message) < 5:
            return f"Processing failed for ticket {issue_key or 'N/A'} - contact support"
        
        # Limit length to ensure it stays concise
        if len(friendly_message) > 100:
            friendly_message = friendly_message[:97] + "..."
        
        return friendly_message
        
    except Exception as llm_error:
        # If LLM fails, return a simple generic message
        print(f"LLM error translation failed: {str(llm_error)}")
        return f"Processing failed for ticket {issue_key or 'N/A'} - contact support"

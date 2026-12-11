

import ssl
import certifi
import os, dotenv
import jwt
import msal
import requests
from datetime import datetime

from app.config import Config
# Initialize global config
global_config = Config()

# Configure SSL - we'll use this with requests but not with MSAL
ssl_context = ssl.create_default_context(cafile=certifi.where())
os.environ['REQUESTS_CA_BUNDLE'] = certifi.where()



# Function to process keys with escape sequences
def process_key_string(key_string):
    """Process a key string to handle escape sequences"""
    if not key_string:
        return None
        
    # Replace literal \n with actual newlines
    key_string = key_string.replace('\\n', '\n')
    
    # Clean up any extra spaces
    key_string = key_string.strip()
    
    return key_string


# Environment variables
SHAREPOINT_TENTATID = global_config.SHAREPOINT_TENANTID
SHAREPOINT_CLIENTID = global_config.SHAREPOINT_CLIENTID
SHAREPOINT_THUMBPRINT = global_config.SHAREPOINT_THUMBPRINT
SHAREPOINT_PRIVATEKEY = global_config.SHAREPOINT_KEY
SHAREPOINT_CERT = global_config.SHAREPOINT_CERT


def validate_key_format(key_string):
    """Test if a key is in valid PEM format"""
    if not key_string:
        return False
        
    try:
        # Check if it starts with PEM header
        has_header = "-----BEGIN" in key_string
        has_footer = "-----END" in key_string
        has_newlines = "\n" in key_string
        
        if not (has_header and has_footer and has_newlines):
            print("Key missing required PEM format elements")
            return False
            
        # Print first 3 lines for debugging
        lines = key_string.strip().split('\n')[:3]
        print(f"Key format validation - first lines: {lines}")
        
        return True
    except Exception as e:
        print(f"Error validating key format: {str(e)}")
        return False

def write_key_to_file(key_data, filename):
    """Write key data to a file for debugging"""
    try:
        with open(filename, 'w') as f:
            f.write(key_data)
        print(f"Wrote key data to {filename}")
    except Exception as e:
        print(f"Error writing to file: {str(e)}")

def validate_and_acquire_token(access_token=None):
    private_key = SHAREPOINT_PRIVATEKEY
    certificate = SHAREPOINT_CERT
    thumbprint = SHAREPOINT_THUMBPRINT
    client_id = SHAREPOINT_CLIENTID
    tenant_id = SHAREPOINT_TENTATID
    authority = f"https://login.microsoftonline.com/{tenant_id}"
 
    # Debug print
    print("client_id:", client_id)
    print("tenant_id:", tenant_id)
    print("certificate:", "Loaded" if certificate else "Missing")
    print("private_key:", "Loaded" if private_key else "Missing")
    print("thumbprint:", thumbprint)
    print("authority:", authority)
 
    if not all([client_id, tenant_id, certificate, private_key, thumbprint]):
        raise ValueError("One or more required environment variables are missing.")
        
    # Validate key formats
    print("\nValidating key formats:")
    print("-----------------------")

 
    msal_config = {
        "auth": {
            "client_id": client_id,
            "authority": authority,
            "client_certificate": {
                "thumbprint": thumbprint,
                "private_key": private_key,
                "certificate": certificate
            }
        }
    }
 
    try:
        msal_client = msal.ConfidentialClientApplication(
            client_id=msal_config['auth']['client_id'],
            authority=msal_config['auth']['authority'],
            client_credential=msal_config['auth']['client_certificate']
        )
        
        if not access_token or is_token_expired(access_token):
            access_token = get_access_token(msal_client)
        
        return access_token
        
    except Exception as e:
        print(f"Error creating MSAL client: {str(e)}")
        import traceback
        traceback.print_exc()
        return None

def get_access_token(msal_client):
    request = {
        'scopes': ['https://sp-cloud.kp.org/.default']
    }
 
    try:
        token_response = msal_client.acquire_token_for_client(
            scopes=request['scopes']
        )
        if 'access_token' in token_response:
            return token_response['access_token']
        else:
            print(f"Error in token response: {token_response.get('error_description', token_response)}")
            return None
    except Exception as error:
        print(f"Error acquiring token: {str(error)}")
        import traceback
        traceback.print_exc()
        return None
 
def is_token_expired(token):
    try:
        decoded_token = jwt.decode(token, options={"verify_signature": False})
        if not decoded_token or 'exp' not in decoded_token:
            raise ValueError('Invalid token')
        current_time = int(datetime.now().timestamp())
        return decoded_token['exp'] < current_time
    except Exception as error:
        print(f"Error decoding token: {str(error)}")
        return True

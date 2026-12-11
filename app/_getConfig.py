import os
import requests
import json
import base64


def setProcessEnvironment(loc=False):

    
    if loc:
        with open("_config/temp.properties", 'r') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#'):
                    key, value = line.split('=', 1)
                    os.environ[key.strip()] = value.strip()
    

    kpConfigURI = os.environ.get('KPCONFIG_URI', "")
    kpConfigPassword = os.environ.get('KPCONFIG_PASSWORD', "")
    kpConfigAccessToken = os.environ.get('KPCONFIG_ACCESSTOKEN', "")
    kpConfigName = os.environ.get('KPCONFIG_NAME', "")
    kpConfigProfile = os.environ.get('KPCONFIG_PROFILE', "")
    kpConfigUser = os.environ.get('KPCONFIG_USER', "")
    kpConfigLabel = os.environ.get('KPCONFIG_LABEL', "")


    ConfigPath = f"/{kpConfigName}/{kpConfigProfile}/{kpConfigLabel}"
    httpsPrefixIndex = kpConfigURI.find('http://')
    hostStartIndex = httpsPrefixIndex + 9
    kpConfigHost = kpConfigURI[hostStartIndex:]
    credentials = f"{kpConfigUser}:{kpConfigPassword}"
    if loc: # temporary / testing 
        base64Credentials = os.environ.get('authTOKEN', "")
    else:
        base64Credentials = base64.b64encode(credentials.encode('utf-8')).decode('utf-8')
    kpConfigAuthorization = f"Basic {base64Credentials}"
    
    headers = {
        'Content-Type': 'application/json',
        'Access_token': kpConfigAccessToken,
        'Authorization': kpConfigAuthorization,
        'Accept': '*/*',
        'Host': kpConfigHost,
        'Accept-Encoding': 'gzip, deflate, br', 
        'Connection': 'keep-alive'
    }

    url = f"https://{kpConfigHost}{ConfigPath}"

    try:
        response = requests.get(url, headers=headers)
        response.raise_for_status()  
        data = response.json()
        source = data.get('propertySources', [{}])[0].get('source', {})
        
        for property in source:
            os.environ[property] = source[property]
        
        env = kpConfigProfile.split('-')[-1]
        return env
        

    except requests.exceptions.RequestException as e:
        print(f"Error - KPConfing access: {e}")


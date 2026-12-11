# utils 
import requests
import streamlit as st

#API_BASE_URL = "https://dev-aisvcms-bff-1.aisvc.aksnp.azure.kp.org"
API_BASE_URL = "http://localhost:8080"
auth = "/auth"
task = "/task"
chat = "/chat"
hpdm = "/hpdm"

def get_health_status():
    """Fetch backend health status."""
    token = st.session_state.get("auth_token")
    if not token:
        return {"status": "Unauthorized"}

    headers = {"Authorization": f"Bearer {token}"}
    response = requests.get(f"{API_BASE_URL}/health", headers=headers)
    return response.json()


def login(username, password):
    """Authenticate user via FastAPI backend."""
    response = requests.post(f"{API_BASE_URL}{auth}/login", json={"username": username, "password": password})

    if response.status_code == 200:
        data = response.json()
        st.session_state["auth_token"] = data["access_token"]
        st.session_state["user_role"] = data.get("role")
        st.session_state['user_id'] = username
        return True
    else:
        return False
    

def get_users():
    """Fetch list of users (Admin only)."""
    token = st.session_state.get("auth_token")
    if not token:
        return {"error": "Unauthorized"}

    headers = {"Authorization": f"Bearer {token}"}
    response = requests.get(f"{API_BASE_URL}{auth}/get_users", headers=headers)
    return response.json()


def register_user(username, password, role):
    """Register a new user (Admin only)."""
    token = st.session_state.get("auth_token")
    if not token:
        return {"error": "Unauthorized"}

    headers = {"Authorization": f"Bearer {token}"}
    payload = {"username": username, "password": password, "role": role}
    response = requests.post(f"{API_BASE_URL}{auth}/register", headers=headers, json=payload)

    if response.status_code == 200:
        return {"status": "success"}
    else:
        return {"status": "failure", "error": response.text}
    

def delete_user(username):
    """Remove a user (Admin only)."""
    token = st.session_state.get("auth_token")
    if not token:
        return {"error": "Unauthorized"}

    headers = {"Authorization": f"Bearer {token}"}
    payload = {"username": username}
    response = requests.post(f"{API_BASE_URL}{auth}/delete", headers=headers, json=payload)

    if response.status_code == 200:
        return {"status": "success"}
    else:
        return {"status": "failure", "error": response.text}
    

def send_chat_message(query, thread_id):
    """
    Original function that sends a chat message to /chainchat.
    Possibly used by Admin or a leftover feature if needed.
    """
    token = st.session_state.get("auth_token")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"} if token else {}
    payload = {"query": query, "thread_id": thread_id}

    try:
        response = requests.post(f"{API_BASE_URL}{chat}/chainchat", headers=headers, json=payload)
        if response.status_code == 200:
            return response.json()
        else:
            return {"response": f"Error: {response.status_code}"}
    except Exception as e:
        return {"response": f"Error: {str(e)}"}
    

def send_hpdm_message(query):
    """
    Original function that sends a chat message to /chainchat.
    Possibly used by Admin or a leftover feature if needed.
    """
    token = st.session_state.get("auth_token")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"} if token else {}
    payload = {"query": query}

    try:
        response = requests.post(f"{API_BASE_URL}{hpdm}/testdata", headers=headers, json=payload)
        if response.status_code == 200:
            return response.json()
        else:
            return {"response": f"Error: {response.status_code}"}
    except Exception as e:
        return {"response": f"Error: {str(e)}"}

def send_testdata_message(query):
    """
    Send a query to your dedicated /testdata endpoint for test data.
    """
    token = st.session_state.get("auth_token")
    if not token:
        return {"response": "Unauthorized - no token."}

    url = f"{API_BASE_URL}{task}/testdata"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    payload = {"query": query}

    try:
        resp = requests.post(url, headers=headers, json=payload)
        if resp.status_code == 200:
            return resp.json()  # e.g. { "option": ..., "response": ... }
        else:
            return {"response": f"Error from /testdata: {resp.status_code}"}
    except Exception as e:
        return {"response": f"Error: {e}"}


def send_email_message(query):
    token = st.session_state.get("auth_token")
    if not token:
        return {"response": "Unauthorized - no token."}

    url = f"{API_BASE_URL}{task}/genemail"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    payload = {"query": query}

    try:
        resp = requests.post(url, headers=headers, json=payload)
        if resp.status_code == 200:
            return resp.json()  
        else:
            return {"response": f"Error from /genemail: {resp.status_code}"}
    except Exception as e:
        return {"response": f"Error: {e}"}

def send_productowner_message(data):
    """
    Example function for calling /productowner.
    If your real route only needs { "query": ... },
    adjust this accordingly.

    'data' might contain user_query, human_feedback, etc.
    """
    token = st.session_state.get("auth_token")
    if not token:
        return {"response": "Unauthorized - no token."}

    url = f"{API_BASE_URL}{task}/main-flow"  
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    try:
        resp = requests.post(url, headers=headers, json=data)
        if resp.status_code == 200:
            return resp.json()
        else:
            return {"response": f"Error from /productowner: {resp.status_code}"}
    except Exception as e:
        return {"response": f"Error: {str(e)}"}
    


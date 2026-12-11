# compts 

import streamlit as st
import io
import os
import re
import pandas as pd
from datetime import datetime 

from utils import (
    get_health_status, 
    get_users, 
    register_user, 
    delete_user, 
    send_testdata_message,
    send_email_message,
    send_productowner_message, 
    send_chat_message,
    send_hpdm_message
)

from helpers import upload_to_blob, extract_excel, upload_index



def admin_dashboard(selected_section=None):
    """Render admin dashboard with extended functionality."""
    if selected_section == "Health":
        st.subheader("Health Status")
        health = get_health_status()
        st.write(f"Health Status: {health.get('status')}")

    elif selected_section == "Register":
        st.subheader("Register New User")
        new_username = st.text_input("Username")
        new_password = st.text_input("Password", type="password")
        role = st.selectbox("Role", ["admin", "staff"])

        if st.button("Register User"):
            result = register_user(new_username, new_password, role)
            if result.get("status") == "success":
                st.success(f"User '{new_username}' registered successfully!")
            else:
                st.error(f"Failed to register user: {result.get('error')}")

    elif selected_section == "Remove User":
        st.subheader("Remove User")
        remove_username = st.text_input("Username")

        if st.button("Remove User"):
            result = delete_user(remove_username)
            if result.get("status") == "success":
                st.success(f"User '{remove_username}' removed successfully!")
            else:
                st.error(f"Failed to remove user: {result.get('error')}")

    elif selected_section == "User List":
        st.subheader("User List")
        if st.button("Fetch Users"):
            users = get_users()
            st.write(users)

    elif selected_section == "Placeholder":
        st.subheader("Future Features")
        st.info("Analytics & Monitoring integration coming soon!")

def staff_dashboard(selected_section=None):
    """Render staff dashboard with new chat-based sections."""
    if selected_section == "Health":
        st.subheader("Health Status")
        health = get_health_status()
        st.write(f"Health Status: {health.get('status')}")

    elif selected_section == "Test Data":
        display_chat_interface_testdata()

    elif selected_section == "Email Draft":
        display_chat_interface_email()

    elif selected_section == "HPDM Test":
        display_hpdm_interface()

    elif selected_section == "Product Owner":
        st.subheader("Product Owner")
        st.info("Product Owner Assistant coming soon!")

    elif selected_section == "User Story":
        st.subheader("User Story")
        st.info("User Story Assistant coming soon!")
        
    elif selected_section == "Chat":
        display_chat_interface()
    
    elif selected_section == "Register":
        st.subheader("Register New User")
        new_username = st.text_input("Username")
        new_password = st.text_input("Password", type="password")
        role = st.selectbox("Role", ["admin", "staff"])

        if st.button("Register User"):
            result = register_user(new_username, new_password, role)
            if result.get("status") == "success":
                st.success(f"User '{new_username}' registered successfully!")
            else:
                st.error(f"Failed to register user: {result.get('error')}")

def display_chat_interface_testdata():
 
    st.markdown("### Test Data Generator")

    user_id = st.session_state.get("user_id")

    # Documents UPLOAD
    for key in ["uploaded_docs", "selected_docs", "blob_names"]:
        if key not in st.session_state:
            st.session_state[key] = {} if key == "uploaded_docs" else set() if key == "selected_docs" else {}


    # maintain the conversation 
    if "testdata_conversation" not in st.session_state:
        st.session_state["testdata_conversation"] = []

    user_query = st.chat_input("I am test data generator! Type your request...")

    #if submitted and user_query.strip():
    if user_query:
        st.session_state["testdata_conversation"].append({"role": "user", "content": user_query})

        # display 
        with st.chat_message("user"):
            st.markdown(user_query, unsafe_allow_html=True)

        with st.spinner("Generating test data..."):
            payload = send_testdata_message(user_query)
            assistant_reply = payload.get("response", "No Response Received!")

        #placeholder.markdown(assistant_reply)
        with st.chat_message("assistant"):
            st.markdown(assistant_reply, unsafe_allow_html=True)

        st.session_state["testdata_conversation"].append({"role": "assistant", "content": assistant_reply})

        st.rerun()

    # Display chat history with chat bubbles

    chat_history  = ""
    for msg in st.session_state["testdata_conversation"]:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"], unsafe_allow_html=True)
            if msg['role'] == "assistant":
                chat_history = msg["content"]


    format_ = 'txt'  # TEMPORARY 


    with st.sidebar:
        if st.button("Clear Chat"):
            st.session_state["testdata_conversation"] = []
            st.rerun()
        
        # Download output 
        if chat_history:
            chat_history = re.sub(r"^```|```$", "", chat_history.strip())
            if format_ == "csv":
                if chat_history.startswith('csv'):
                    csv_string = chat_history[chat_history.index('\n')+1:]
                    df = pd.DataFrame(io.StringIO(csv_string))
                    csv_buffer = io.StringIO()
                    df.to_csv(csv_buffer, index=False)
                    csv_data = csv_buffer.getvalue()
                    st.download_button(
                        label="Download",
                        data=csv_data,
                        file_name="testdata.csv",
                        mime="text/csv"
                    )
            else:
                chat_history_bytes = io.BytesIO(chat_history.encode('utf-8'))
                st.download_button(
                    label="Download",
                    data=chat_history_bytes,
                    file_name="testdata.txt",
                    mime="text/plain"
                )
        

        # upload Documents 

        uploaded_files = st.file_uploader("Upload documents", accept_multiple_files=True, type=["csv", "pdf", "txt"], label_visibility='hidden')

        if uploaded_files:
            for file in uploaded_files:
                if file.name not in st.session_state["uploaded_docs"]:
                    blob_name = upload_to_blob(file, user_id)

                    # UPLOAD EXCEL
                    if file.name.endswith(".xlsx"):
                        start_time = datetime.now()
                        print(f"Loading & Indexing: {file.name}")
                        upload_index(file, file.name)
                        end_time = datetime.now()
                        
                        elapsed_time = (end_time - start_time)/60
                        print(f"Uploading & Indexing took {elapsed_time:.2f} minutes")

                    if blob_name:
                        st.session_state["uploaded_docs"][file.name] = file
                        st.session_state["blob_names"][file.name] = blob_name
                        st.session_state["selected_docs"].add(file.name)
        

        if st.session_state['uploaded_docs']:
            for doc_name in list(st.session_state["uploaded_docs"].keys()):
                is_selected = doc_name in st.session_state["selected_docs"]
                if st.button(f"{'✅' if is_selected else '+'} {doc_name}", key=doc_name):
                    (st.session_state['selected_docs'].remove if is_selected else st.session_state['selected_docs'].add)(doc_name)
                    st.rerun()
        
        if st.button("Clear All Documents"):
            for key in ["uploaded_docs", "selected_docs", "blob_names"]:
                st.session_state[key].clear()
            st.rerun()




def display_chat_interface_email():

    st.markdown("### Email Draft Assistant")

    # Maintain conversation in session_state
    if "email_conversation" not in st.session_state:
        st.session_state["email_conversation"] = []

    user_query = st.chat_input("I am email drafting assistant! Type your request...")
    st.session_state["sample_template"] = ''


    # display 
    if user_query:
        if st.session_state['sample_template']:
            user_query = user_query + f"\n Template for formatting: {st.session_state['sample_template']}"
            print(user_query)
        st.session_state["email_conversation"].append({"role": "user", "content": user_query})
        with st.chat_message("user"):
                st.markdown(user_query, unsafe_allow_html=True)

        with st.spinner("Generating email draft..."):
            payload = send_email_message(user_query)
            assistant_reply = payload.get("response", "No Response Received!")

        #placeholder.markdown(assistant_reply)
        with st.chat_message("assistant"):
            st.markdown(assistant_reply, unsafe_allow_html=True)

        st.session_state["email_conversation"].append({"role": "assistant", "content": assistant_reply})

        st.rerun()

    chat_history  = ""
    for msg in st.session_state["email_conversation"]:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"], unsafe_allow_html=True)
            if msg['role'] == "assistant":
                chat_history = msg["content"]

    with st.sidebar:
        if st.button("Clear Chat"):
            st.session_state["email_conversation"] = []
            st.rerun()
        if chat_history:
            chat_history_bytes = io.BytesIO(chat_history.encode('utf-8'))
            st.download_button(
                label="Download",
                data=chat_history_bytes,
                file_name="email_draft.txt",
                mime="text/plain"
            )

        uploaded_file = st.file_uploader("Upload documents", accept_multiple_files=False, type=["txt"], label_visibility='hidden')

        if uploaded_file:
            #file_bytes = uploaded_files[0].read()
            #stringio = io.StringIO(uploaded_file.getvalue().decode())
            #st.session_state["sample_template"] = stringio.read()
            pass

def display_chat_interface():

    st.markdown("### Chat Assistant")

    # Maintain conversation in session_state
    if "chat_conversation" not in st.session_state:
        st.session_state["chat_conversation"] = []

    user_query = st.chat_input("How may I assist your today? Type your request...")

    thread_id = st.session_state['thread_id']


     # display 
    if user_query and thread_id:

        print("Thread ID", thread_id)
        st.session_state["chat_conversation"].append({"role": "user", "content": user_query})
        with st.chat_message("user"):
                st.markdown(user_query, unsafe_allow_html=True)

        with st.spinner("..."):
            payload = send_chat_message(user_query, thread_id)
            assistant_reply = payload.get("response", "No Response Received!")

        #placeholder.markdown(assistant_reply)
        with st.chat_message("assistant"):
            st.markdown(assistant_reply, unsafe_allow_html=True)

        st.session_state["chat_conversation"].append({"role": "assistant", "content": assistant_reply})

        st.rerun()

    chat_history  = ""
    for msg in st.session_state["chat_conversation"]:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"], unsafe_allow_html=True)
            if msg['role'] == "assistant":
                chat_history = msg["content"]

    with st.sidebar:
        if st.button("Clear Chat"):
            st.session_state["chat_conversation"] = []
            st.rerun()
        if chat_history:
            chat_history_bytes = io.BytesIO(chat_history.encode('utf-8'))
            st.download_button(
                label="Download",
                data=chat_history_bytes,
                file_name="chat_draft.txt",
                mime="text/plain"
            )

        uploaded_file = st.file_uploader("Upload documents", accept_multiple_files=False, type=["txt"], label_visibility='hidden')

        if uploaded_file:
            #file_bytes = uploaded_files[0].read()
            #stringio = io.StringIO(uploaded_file.getvalue().decode())
            #st.session_state["sample_template"] = stringio.read()
            pass

  


def display_hpdm_interface():

    st.markdown("### Chat Assistant")

    # Maintain conversation in session_state
    if "test_conversation" not in st.session_state:
        st.session_state["test_conversation"] = []

    user_query = st.chat_input("I am test data generator? Type your request...")



     # display 
    if user_query:
        st.session_state["test_conversation"].append({"role": "user", "content": user_query})
        with st.chat_message("user"):
                st.markdown(user_query, unsafe_allow_html=True)

        with st.spinner("..."):
            payload = send_hpdm_message(user_query)
            assistant_reply = payload.get("response", "No Response Received!")

        #placeholder.markdown(assistant_reply)
        with st.chat_message("assistant"):
            st.markdown(assistant_reply, unsafe_allow_html=True)

        st.session_state["test_conversation"].append({"role": "assistant", "content": assistant_reply})

        st.rerun()

    chat_history  = ""
    for msg in st.session_state["test_conversation"]:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"], unsafe_allow_html=True)
            if msg['role'] == "assistant":
                chat_history = msg["content"]

    with st.sidebar:
        if st.button("Clear Chat"):
            st.session_state["test_conversation"] = []
            st.rerun()
        if chat_history:
            chat_history_bytes = io.BytesIO(chat_history.encode('utf-8'))
            st.download_button(
                label="Download",
                data=chat_history_bytes,
                file_name="chat_draft.txt",
                mime="text/plain"
            )

        uploaded_file = st.file_uploader("Upload documents", accept_multiple_files=False, type=["txt"], label_visibility='hidden')

        if uploaded_file:
            #file_bytes = uploaded_files[0].read()
            #stringio = io.StringIO(uploaded_file.getvalue().decode())
            #st.session_state["sample_template"] = stringio.read()
            pass


def multimodal_app():
    pass


def display_chat_interface_productowner():
    st.title("Product Owner Chatbot")

    # Maintain conversation in st.session_state["productowner_conversation"]
    if "productowner_conversation" not in st.session_state:
        st.session_state["productowner_conversation"] = []

    # We'll track a pending query and feedback
    if "productowner_pending_query" not in st.session_state:
        st.session_state["productowner_pending_query"] = None
    if "productowner_feedback" not in st.session_state:
        st.session_state["productowner_feedback"] = ""

    # Display conversation
    for msg in st.session_state["productowner_conversation"]:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    # Logic for 2-step flow
    if st.session_state["productowner_pending_query"] is None:
        # Step 1: user enters new query
        user_query = st.text_input("Enter your query (hit Enter to submit):", key="po_input")
        if user_query:
            # Save query + add to conversation
            st.session_state["productowner_pending_query"] = user_query
            st.session_state["productowner_conversation"].append({
                "role": "user",
                "content": user_query
            })

            # Call backend with empty feedback initially
            payload = send_productowner_message_with_feedback(user_query, "")
            interim_message = payload.get("final_message", "No interim response.")

            st.session_state["productowner_conversation"].append({
                "role": "assistant",
                "content": interim_message
            })

            st.rerun()
    else:
        # Step 2: feedback stage
        feedback = st.text_input("Provide additional feedback (or leave blank):", 
                                 value=st.session_state["productowner_feedback"], 
                                 key="po_feedback")
        st.session_state["productowner_feedback"] = feedback

        if st.button("Submit Feedback"):
            # Add feedback to conversation
            if feedback.strip():
                st.session_state["productowner_conversation"].append({
                    "role": "user",
                    "content": f"(Feedback): {feedback}"
                })
            else:
                st.session_state["productowner_conversation"].append({
                    "role": "user",
                    "content": "(No additional feedback)"
                })

            # Call backend with the pending query and feedback
            pending = st.session_state["productowner_pending_query"]
            payload = send_productowner_message_with_feedback(pending, feedback)
            final_msg = payload.get("final_message", "No final response.")

            st.session_state["productowner_conversation"].append({
                "role": "assistant",
                "content": f"**Final Output:** {final_msg}"
            })

            # Reset so the user can do a new turn
            st.session_state["productowner_pending_query"] = None
            st.session_state["productowner_feedback"] = ""
            st.rerun()

    # Clear chat option
    if st.button("Clear Chat", key="clear_po_chat"):
        st.session_state["productowner_conversation"] = []
        st.session_state["productowner_pending_query"] = None
        st.session_state["productowner_feedback"] = ""
        st.rerun()

def send_productowner_message_with_feedback(query: str, feedback: str):
 
    payload = send_productowner_message({"user_query": query, "human_feedback": feedback})
    return payload if isinstance(payload, dict) else {}
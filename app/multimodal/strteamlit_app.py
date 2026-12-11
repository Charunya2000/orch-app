import streamlit as st
import requests
import base64
import logging
import json
import mimetypes
import os
from PIL import Image
import urllib.request

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# API configuration
API_URL = "http://localhost:5000/chat"

def encode_file(uploaded_file):
    if uploaded_file is not None:
        file_bytes = uploaded_file.getvalue()
        file_type = uploaded_file.type
        file_base64 = base64.b64encode(file_bytes).decode('utf-8')
        return {"content": file_base64, "type": file_type}
    return None

def backend_response(prompt, uploaded_file, history):
    try:
        payload = {
            "message": prompt,
            "history": json.dumps(history)
        }
        
        if uploaded_file:
            files = {
                "uploaded_file": (uploaded_file.name, uploaded_file.getvalue(), uploaded_file.type)
            }
            response = requests.post(API_URL, data=payload, files=files)
        else:
            response = requests.post(API_URL, json=payload)
        
        response.raise_for_status()
        
        api_response = response.json()
        

        st.write(api_response)
        if isinstance(api_response, dict):
            text_response = api_response.get("response", "No text response provided.")
            file_url = api_response.get("file_url", "")
            st.write(file_url)
            # Handle file if available
            if file_url:
                file_type, _ = mimetypes.guess_type(file_url)

                file_name = os.path.basename(file_url)
                if file_type and file_type.startswith('image'):
                    image_url = file_url
                    #st.write(file_url)
                    #image_file= Image.open(file_url)
                   # with urllib.request.urlopen(image_url) as response:
                    #    image_open = Image.open(response)
                    
                    st.image(image_url, caption="Generated Image")
                    # Display download button
                    with open(image_url, "rb") as file:
                        st.download_button(
                            label="Download image",
                            data=file,
                            file_name="imagename.png",
                            mime="image/png"
                        )
                elif file_type and file_type.startswith('audio'):
                    file_name = "generated_audio.wav"
                   # st.write(f"File generated: {file_name}")
                    download_label = "Download Audio"
                # Add download button
                    with open(file_url, "rb") as file:
                        st.download_button(
                            label=download_label,
                            data=file,
                            file_name=file_name,
                            mime="audio/mpeg"
                        )
            
            return text_response
        elif isinstance(api_response, str):
            st.write(api_response)
            return api_response
        else:
            error_msg = f"Unexpected API response format: {api_response}"
            logger.error(error_msg)
            st.error(error_msg)
            return error_msg
    
    except Exception as e:
        error_msg = f"Error: An unexpected error occurred. {str(e)}"
        logger.error(error_msg)
        st.error(error_msg)
        return error_msg

def main():
    st.title("Chatbot App")

    st.sidebar.header("Upload Files")
    uploaded_file = st.sidebar.file_uploader("Upload an image or audio file", type=["png", "jpg", "jpeg", "mp3", "wav"])

    if "messages" not in st.session_state:
        st.session_state.messages = []

    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])

    if prompt := st.chat_input("Type your message here"):
        st.chat_message("user").markdown(prompt)
        
        with st.spinner("Thinking..."):
            result = backend_response(prompt, uploaded_file, st.session_state.messages)
        
        st.chat_message("assistant").markdown(result)
        
        st.session_state.messages.append({"role": "user", "content": prompt})
        st.session_state.messages.append({"role": "assistant", "content": result})

if __name__ == "__main__":
    main()

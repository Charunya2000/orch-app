import os
from .util import open_image_as_base64



import numpy as np
import logging
from openai import AzureOpenAI
import json
import base64
import sys
import tempfile
#from pydub import AudioSegment
#from pydub.playback import play
import subprocess
from PIL import Image
import re
import requests
import datetime
import io
import uuid
import mimetypes

from PIL import Image
import os
import json
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field

from fastapi import FastAPI, WebSocket, APIRouter, WebSocketDisconnect, Header, HTTPException, UploadFile, File, Form

from langchain_core.messages import HumanMessage, SystemMessage, AIMessage
from langchain_core.runnables.config import RunnableConfig
from langchain.prompts import PromptTemplate
from langchain.chains.llm import LLMChain
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings
from langchain.docstore.document import Document
from azure.core.exceptions import ResourceNotFoundError



from app.services.db_service import DBService
from app.config import Config
from azure.storage.blob import BlobServiceClient
from app.auth2.models import AuthService



audio_router = APIRouter()
global_config = Config()
db_service = DBService(global_config.AZURE_COSMOS_STRING, global_config.COSMOS_DB_NAME)
auth_service = AuthService(db_service, global_config.FAST_SECRET_KEY)






# with open("_config/config.properties", 'r') as f:
#     for line in f:
#         line = line.strip()
#         if line and not line.startswith('#'):
#             key, value = line.split('=', 1)
#             os.environ[key.strip()] = value.strip()


# blob_string = os.environ.get('AZURE_BLOB_STRING', "")
# container_name = os.environ.get('CONTAINER_NAME', "")
# search_key = os.environ.get('SEARCH_KEY', "")
# search_endpoint = os.environ.get('SEARCH_ENDPOINT', "")
# openai_key = os.environ.get('AZURE_OPENAI_API_KEY', "")
# openai_endpoint = os.environ.get('AZURE_OPENAI_ENDPOINT', "")
# gen_model_name = os.environ.get("DEPLOYMENT_NAME_GEN", "")


# embed_model_name = os.environ.get("DEPLOYMENT_NAME_EMBED", "")
# api_version = os.environ.get("AZURE_OPENAI_API_VERSION", "")

# endpoint_whisper= os.environ.get("AZURE_WHISPER_ENDPOINT","")
# whisper_key= os.environ.get("AZURE_WHISPER_KEY","")

# from app.config import Config
# global_config = Config()


# blob_string = global_config.AZURE_BLOB_STRING
# container_name = global_config.CONTAINER_NAME
# search_key = global_config.SEARCH_KEY
# search_endpoint = global_config.SEARCH_ENDPOINT
# openai_key = global_config.AZURE_OPENAI_API_KEY
# openai_endpoint = global_config.AZURE_OPENAI_ENDPOINT
# embed_model_name = global_config.DEPLOYMENT_NAME_EMBED
# api_version = global_config.AZURE_OPENAI_API_VERSION

# Initialize Azure OpenAI client
client = AzureOpenAI(
            azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
            api_key=global_config.AZURE_OPENAI_API_KEY,
            api_version=global_config.AZURE_OPENAI_API_VERSION,
        )




# Initialize Azure OpenAI client
client_whisper = AzureOpenAI(
             azure_endpoint=global_config.AZURE_WHISPER_ENDPOINT,
             api_key=global_config.AZURE_WHISPER_KEY,
             api_version="2024-06-01",
         )




def process_audio_whisper(prompt_chat,audio_file):
                
        result = client_whisper.audio.transcriptions.create(
                    file=open(audio_file,'rb'),
                    model="whisper-aisvc",
                    prompt=f"{prompt_chat}\n Transcribe everything"
                )
            
        transcription_text = result.text

        return transcription_text

def process_audio_aispeech(audio_file):
        
    # Guess the MIME type based on the file extension
    content_type, _ = mimetypes.guess_type(audio_file)
    if content_type is None:
        # Default to binary data if type is not recognized
        content_type = "application/octet-stream"
                
    command = [
        "curl", "-X", "POST",
        f"{global_config.AZURE_SPEECHTOTEXT}",
        "--header", f"Ocp-Apim-Subscription-Key: {global_config.AZURE_SPEECH_KEY}",
        "--header", f"Content-Type: {content_type}",
        "--data-binary", f"@{audio_file}"
    ]
    
    result = subprocess.run(command, capture_output=True, text=True)
            
    transcription_text = result.stdout

    return print(audio_file)
        

# Schemas 
class AudioTranscribeRequest(BaseModel):
    query: str
    filter: str

class AudioTranscribeResponse(BaseModel):
    response: Optional[str] = None



@audio_router.post("/transcribe") 
async def audio_transcribe(query: str = Form(...), file: UploadFile = File(...), authorization: str = Header(None)):

    #if not authorization:
        #raise HTTPException(status_code=401, detail="Authorization missing")

    # token = authorization.replace("Bearer ", "")
    # user_info = auth_service.get_current_user(token)
    # if not user_info:
    #     raise HTTPException(status_code=401, detail="Invalid or expired token.")

    # user_id = user_info.get("username", "")
    # if not user_id:
    #     raise HTTPException(status_code=401, detail="Cannot determine user identity")

   # user_query = request.query.strip() 
   # path = request.path.strip()   

   # res = ImageDescribeResponse(response="")
    #res.response = quey
    query_data = json.loads(query)
    
    # file_name = file.filename
    audio_data = await file.read()
    # file_like = io.BytesIO(audio_data)
    allowed_formats = {'flac', 'm4a', 'mp3', 'mp4', 'mpeg', 'mpga', 'oga', 'ogg', 'wav', 'webm'}
    file_extension = os.path.splitext(file.filename)[-1].lower().strip('.')

    if file_extension not in allowed_formats:
        raise HTTPException(status_code=400, detail=f"Unsupported file format: {file_extension}. Supported formats: {', '.join(allowed_formats)}")
    
     # Create a temporary file
    with tempfile.NamedTemporaryFile(delete=False, suffix= '.' +file_extension) as temp_file:
        temp_file.write(audio_data)  # Write the audio data to the temp file
        temp_file_path = temp_file.name  # Get the temp file path
            
    
    transcription_text =process_audio_whisper(query_data['query'],temp_file_path) #--working       
   # transcription_text = process_audio_aispeech(temp_file_path)
    
    

    return  {"audio_response" : transcription_text, "path" : temp_file_path}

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



image_router = APIRouter()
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
# client_dalle = AzureOpenAI(
#              azure_endpoint=endpoint_whisper,
#              api_key=whisper_key,
#              api_version="2024-02-01",
#          )

#         # # Initialize Azure OpenAI client
# client_whisper = AzureOpenAI(
#              azure_endpoint=endpoint_whisper,
#              api_key=whisper_key,
#              api_version="2024-06-01",
#          )




def process_image(prompt_chat, base64_image):
        """
        Process an image file.
        """
        try:
           
            messages = []
             
            messages.append({
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": f"{prompt_chat} : \n\n describe the image"
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"{base64_image}"},
                    },
                ],
            })

            llm_response = client.chat.completions.create(
                 model=global_config.DEPLOYMENT_NAME_GEN,
                 messages=messages,
                 max_tokens=2000,
                 temperature=0.1,
             )
            
            image_content = llm_response.choices[0].message.content

            #prompt_enhace = f"{prompt_chat}: \n\n {image_content}"
            return image_content #self.process_text(prompt_enhace, messages_hist)

        except Exception as e:
            return f"Error processing image: {str(e)}"
        

# Schemas 
class ImageDescribeRequest(BaseModel):
    query: str
    filter: str

class ImageDescribeResponse(BaseModel):
    response: Optional[str] = None



@image_router.post("/extract") 
async def image_description(query: str = Form(...), file: UploadFile = File(...), authorization: str = Header(None)):

    if not authorization:
        raise HTTPException(status_code=401, detail="Authorization missing")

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
    validate_query = ImageDescribeRequest(**query_data)
    
    print(validate_query)

    file_name = file.filename
    image_data = await file.read()
    image_base64 = base64.b64encode(image_data).decode("utf-8")
    imagetype = file_name.split('.')[-1]
    
    base64_image =f"data:image/{imagetype};base64,{image_base64}"

    img_response = process_image("describe the image", base64_image)

    return  {"image_response" : img_response}
import json
import re
import os
import requests
from typing import List, Dict, Optional
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

#from app.services.db_service import DBService
#from app.auth2.models import AuthService
#from app.config import Config

from azure.storage.blob import BlobServiceClient

from langchain.schema import (
    BaseMessage,
    HumanMessage,
    AIMessage,
    SystemMessage
)
from langchain.docstore.document import Document
from langchain.prompts import PromptTemplate
from langchain.chains.llm import LLMChain
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings


'''
# If running outside of the app context 
with open("_config/config.properties", 'r') as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith('#'):
            key, value = line.split('=', 1)
            os.environ[key.strip()] = value.strip()

'''
